# Time-and-weather suggestions: the rules (meal by hour, weather -> idea), and the REST route and MCP tool
# over real HTTP. Weather is turned off in tests (no outside calls), so only the time of day is used there.

import asyncio
import json

import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from app.genie_prompt import moment_line
from app.schemas import WeatherNow
from app.suggestions import condition_for, meal_for, parse_weather, pick_ideas

DISHES = {d["id"]: d for d in json.loads(open("../data/dishes.json", encoding="utf-8").read())}


@pytest.mark.parametrize("hour,meal", [
    (4, "late night"), (5, "breakfast"), (10, "breakfast"), (11, "lunch"), (15, "lunch"),
    (16, "evening snack"), (19, "dinner"), (22, "dinner"), (23, "late night"), (0, "late night"),
])
def test_meal_for_hour(hour, meal):
    assert meal_for(hour) == meal


def test_open_meteo_answer_is_parsed():
    w = parse_weather({"current": {"temperature_2m": 27.46, "precipitation": 1.2, "weather_code": 61}})
    assert w == WeatherNow(temperature_c=27.5, condition="rain", raining=True)
    assert parse_weather({"current": {"temperature_2m": 35, "precipitation": 0, "weather_code": 0}}).raining is False
    assert parse_weather({}) is None and parse_weather({"current": {"temperature_2m": "x"}}) is None
    assert condition_for(95) == "thunderstorm" and condition_for(2) == "cloudy" and condition_for(1234) == "unknown"


@pytest.mark.parametrize("weather,first", [
    (None, "A filling thali"),
    (WeatherNow(temperature_c=26, condition="rain", raining=True), "Rainy day: something hot"),
    (WeatherNow(temperature_c=38, condition="clear", raining=False), "Hot day: something light"),
    (WeatherNow(temperature_c=12, condition="foggy", raining=False), "Cool weather: warm and spicy"),
    (WeatherNow(temperature_c=25, condition="cloudy", raining=False), "A filling thali"),
])
def test_weather_idea_comes_first(weather, first):
    ideas = pick_ideas("lunch", weather, "Delhi")
    assert ideas[0].title == first and len(ideas) <= 3


def test_prompt_line_names_the_moment_and_one_dish_per_idea():
    moment = {"meal": "dinner", "local_time": "20:05", "city": "Pune",
              "weather": {"temperature_c": 24.2, "condition": "rain", "raining": True},
              "suggestions": [{"title": "Rainy day: something hot", "reason": "",
                               "dishes": [{"dish_id": "D0001", "name": "Vada Pav", "restaurant_name": "X 1",
                                           "price": 60}, {"dish_id": "D0002", "name": "Other"}]}]}
    line = moment_line(moment)
    assert "dinner (20:05 IST) in Pune, 24°C, rain" in line and "Vada Pav (D0001) from X 1, ₹60" in line
    assert "Other" not in line


def suggestions(live, token):
    with live.client(token) as c:
        r = c.get("/api/suggestions")
        assert r.status_code == 200, r.text
        return r.json()


def test_suggestions_need_a_login(live):
    with live.client() as c:
        assert c.get("/api/suggestions").status_code == 401


def test_suggestions_only_show_dishes_the_user_may_order(live):
    s = suggestions(live, live.user(diet="veg", allergens=["dairy", "peanut"], city="Mumbai", budget=300))
    assert s["city"] == "Mumbai" and s["weather"] is None  # weather is off in tests
    assert s["meal"] in {"breakfast", "lunch", "evening snack", "dinner", "late night"}
    dishes = [d for idea in s["suggestions"] for d in idea["dishes"]]
    assert dishes, s
    for d in dishes:
        data = DISHES[d["dish_id"]]
        assert data["veg_type"] == "veg" and not {"dairy", "peanut"} & set(data["allergens"]), d
        assert d["price"] <= 300


def test_mcp_tool_returns_suggestions(live):
    token = live.user(diet="nonveg", city="Chennai")

    async def call():
        transport = StreamableHttpTransport(f"{live.base_url}/mcp", headers={"Authorization": f"Bearer {token}"})
        async with Client(transport) as client:
            names = {t.name for t in await client.list_tools()}
            result = await client.call_tool("get_suggestions", {})
            return names, result.structured_content
    names, data = asyncio.run(call())
    assert "get_suggestions" in names
    assert data["city"] == "Chennai" and data["meal"] == suggestions(live, token)["meal"]
