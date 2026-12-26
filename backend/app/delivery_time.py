# Delivery time: ETA = preparation time + travel time (from the distance) + a pickup buffer.

import math

ROAD_FACTOR = 1.3        # roads are longer than a straight line
CITY_SPEED_KMH = 20.0
PICKUP_BUFFER_MIN = 5


# Straight-line distance between two points on Earth, in km.
def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    earth_radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * earth_radius * math.asin(math.sqrt(h))


# Minutes to ride that distance in city traffic.
def travel_minutes(distance_km: float) -> int:
    return math.ceil(distance_km * ROAD_FACTOR / CITY_SPEED_KMH * 60)


# The full ETA for a dish at this distance.
def eta_minutes(prep_minutes: int, distance_km: float) -> int:
    return prep_minutes + travel_minutes(distance_km) + PICKUP_BUFFER_MIN
