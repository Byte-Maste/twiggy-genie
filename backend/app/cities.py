# Cities: the 6 Twiggy cities, their common spellings, and a centre point used as the default address.

from app.errors import AppError

CITY_CENTERS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}

CITY_ALIASES = {
    "bangalore": "Bengaluru", "bengaluru": "Bengaluru", "blr": "Bengaluru",
    "mumbai": "Mumbai", "bombay": "Mumbai",
    "delhi": "Delhi", "new delhi": "Delhi",
    "hyderabad": "Hyderabad",
    "chennai": "Chennai", "madras": "Chennai",
    "pune": "Pune", "poona": "Pune",
}


# "bangalore" -> "Bengaluru". Unknown cities are refused with the list of supported ones.
def normalize_city(name: str) -> str:
    city = CITY_ALIASES.get(name.strip().lower())
    if city is None:
        raise AppError("INVALID_CITY", f"Twiggy delivers in {', '.join(CITY_CENTERS)}; got {name!r}", 422)
    return city
