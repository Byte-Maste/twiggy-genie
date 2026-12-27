# Suggestions: what to eat right now, from the time of day (IST) and the weather in the user's city.
# The weather comes from Open-Meteo (free, no API key), cached per city. If it's turned off or doesn't answer,
# only the time of day is used. Every dish shown comes from catalog.search, so the user's diet, allergens,
# opening hours and delivery range apply exactly as everywhere else. Suggestions never change any state.

import logging
import time
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends

from app import catalog, database
from app.auth import CurrentUser, current_user
from app.cities import CITY_CENTERS
from app.config import settings
from app.logging_config import short_id
from app.opening_hours import IST
from app.profile import get_profile
from app.schemas import SuggestedDish, Suggestion, Suggestions, WeatherNow

log = logging.getLogger("twiggy.suggestions")

WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
WEATHER_TIMEOUT_SECONDS = 5.0
WEATHER_RETRY_SECONDS = 120  # after a failed fetch, try again this soon (a good answer is kept longer)
HOT_C = 33.0          # at or above: suggest something light
COOL_C = 18.0         # at or below: suggest something warm and spicy
MAX_IDEAS = 3
DISHES_PER_IDEA = 3

# Meals by hour of the day in IST: (from hour, to hour, meal). Anything else is "late night".
MEALS = [(5, 11, "breakfast"), (11, 16, "lunch"), (16, 19, "evening snack"), (19, 23, "dinner")]

# WMO weather codes (what Open-Meteo returns) -> a plain word.
RAIN_CODES = set(range(51, 68)) | set(range(80, 83)) | set(range(95, 100))


# One idea: a title, why it fits now, and the search that finds dishes for it.
@dataclass
class Idea:
    title: str
    reason: str
    filters: catalog.SearchFilters


# Ideas for each meal of the day.
MEAL_IDEAS = {
    "breakfast": [Idea("South Indian breakfast", "It's breakfast time", catalog.SearchFilters(cuisine="South Indian"))],
    "lunch": [Idea("A filling thali", "It's lunch time", catalog.SearchFilters(dish_query="thali")),
              Idea("Biryani for lunch", "It's lunch time", catalog.SearchFilters(cuisine="Biryani"))],
    "evening snack": [Idea("An evening snack", "It's snack time", catalog.SearchFilters(cuisine="Street Food"))],
    "dinner": [Idea("North Indian dinner", "It's dinner time", catalog.SearchFilters(cuisine="North Indian")),
               Idea("Biryani for dinner", "It's dinner time", catalog.SearchFilters(cuisine="Biryani"))],
    "late night": [Idea("Something sweet", "It's late", catalog.SearchFilters(cuisine="Desserts")),
                   Idea("Late-night Chinese", "It's late", catalog.SearchFilters(cuisine="Chinese"))],
}

# Used when fewer than two ideas found anything the user may order.
FALLBACK_IDEA = Idea("Top rated near you", "Well rated and open now", catalog.SearchFilters(min_rating=4.0))

# city -> (when it was fetched, by time.monotonic(), the weather or None if the fetch failed)
_weather_cache: dict[str, tuple[float, WeatherNow | None]] = {}


# The meal for an hour of the day (0-23).
def meal_for(hour: int) -> str:
    for start, end, meal in MEALS:
        if start <= hour < end:
            return meal
    return "late night"


# A WMO weather code as a word.
def condition_for(code: int) -> str:
    if code == 0:
        return "clear"
    if code in (1, 2, 3):
        return "cloudy"
    if code in (45, 48):
        return "foggy"
    if code in range(95, 100):
        return "thunderstorm"
    if code in RAIN_CODES:
        return "rain"
    if code in range(71, 78) or code in (85, 86):
        return "snow"
    return "unknown"


# Open-Meteo's answer -> WeatherNow. Returns None if the answer doesn't have what we need.
def parse_weather(data: dict) -> WeatherNow | None:
    current = data.get("current") or {}
    try:
        temperature = float(current["temperature_2m"])
        code = int(current.get("weather_code", -1))
        rain_mm = float(current.get("precipitation") or 0)
    except (KeyError, TypeError, ValueError):
        return None
    condition = condition_for(code)
    raining = rain_mm >= 0.2 or condition in ("rain", "thunderstorm")
    return WeatherNow(temperature_c=round(temperature, 1), condition=condition, raining=raining)


# The weather right now in a city, cached for a while. None when it's turned off or unavailable.
async def weather_in(city: str) -> WeatherNow | None:
    if not settings().weather_enabled or city not in CITY_CENTERS:
        return None
    cached = _weather_cache.get(city)
    if cached:
        keep_for = settings().weather_cache_minutes * 60 if cached[1] else WEATHER_RETRY_SECONDS
        if time.monotonic() - cached[0] < keep_for:
            return cached[1]
    lat, lng = CITY_CENTERS[city]
    params = {"latitude": lat, "longitude": lng, "current": "temperature_2m,precipitation,weather_code"}
    weather = None
    try:
        async with httpx.AsyncClient(timeout=WEATHER_TIMEOUT_SECONDS) as client:
            response = await client.get(WEATHER_URL, params=params)
            response.raise_for_status()
            weather = parse_weather(response.json())
    except (httpx.HTTPError, ValueError) as e:
        log.warning("weather for %s unavailable (%s); using the time of day only", city, type(e).__name__)
    _weather_cache[city] = (time.monotonic(), weather)  # a failure is kept briefly, so we don't retry every call
    return weather


# The ideas that fit this moment: the weather idea first (if any), then the meal's ideas.
def pick_ideas(meal: str, weather: WeatherNow | None, city: str) -> list[Idea]:
    ideas: list[Idea] = []
    if weather and weather.raining:
        ideas.append(Idea("Rainy day: something hot", f"It's raining in {city}",
                          catalog.SearchFilters(cuisine="Street Food", min_spice=2)))
    elif weather and weather.temperature_c >= HOT_C:
        ideas.append(Idea("Hot day: something light", f"It's {weather.temperature_c:.0f}°C in {city}",
                          catalog.SearchFilters(cuisine="Healthy", max_spice=2)))
    elif weather and weather.temperature_c <= COOL_C:
        ideas.append(Idea("Cool weather: warm and spicy", f"It's {weather.temperature_c:.0f}°C in {city}",
                          catalog.SearchFilters(min_spice=4)))
    ideas += MEAL_IDEAS[meal]
    return ideas[:MAX_IDEAS]


# The current time in IST, from the database clock (the app's clock can drift).
async def now_in_india() -> datetime:
    return (await database.pool().fetchval("SELECT now()")).astimezone(IST)


# Dishes for one idea: the best dish from each of the top restaurants, so the choices are varied.
async def dishes_for(user_id: UUID, idea: Idea, budget: int) -> list[SuggestedDish]:
    filters = replace(idea.filters, max_price=idea.filters.max_price or budget, limit=DISHES_PER_IDEA)
    result = await catalog.search(user_id, filters)
    return [SuggestedDish(dish_id=d.id, name=d.name, price=d.price, veg_type=d.veg_type, spice_level=d.spice_level,
                          eta_minutes=d.eta_minutes, restaurant_id=r.id, restaurant_name=r.name)
            for r in result.restaurants for d in r.top_matches[:1]]


# Suggestions for this user right now. Ideas with nothing the user may order are left out.
async def suggest(user_id: UUID) -> Suggestions:
    profile = await get_profile(user_id)
    now = await now_in_india()
    meal = meal_for(now.hour)
    weather = await weather_in(profile.city)
    suggestions = []
    for idea in pick_ideas(meal, weather, profile.city):
        dishes = await dishes_for(user_id, idea, profile.default_budget)
        if dishes:
            suggestions.append(Suggestion(title=idea.title, reason=idea.reason, dishes=dishes))
    if len(suggestions) < 2:
        dishes = await dishes_for(user_id, FALLBACK_IDEA, profile.default_budget)
        if dishes:
            suggestions.append(Suggestion(title=FALLBACK_IDEA.title, reason=FALLBACK_IDEA.reason, dishes=dishes))
    log.info("user %s suggestions: %s, %s, %d ideas", short_id(user_id), meal,
             weather.condition if weather else "no weather", len(suggestions))
    return Suggestions(
        local_time=now.strftime("%H:%M"), meal=meal, city=profile.city, weather=weather, suggestions=suggestions,
        note="Only dishes this user may order right now (diet, allergens, open, in range, within budget).",
    )


# ---------- HTTP routes ----------

router = APIRouter(prefix="/suggestions", tags=["suggestions"])


# GET /api/suggestions: ideas for right now, from the time of day and the weather.
@router.get("", response_model=Suggestions)
async def suggestions_route(user: CurrentUser = Depends(current_user)) -> Suggestions:
    return await suggest(user.id)
