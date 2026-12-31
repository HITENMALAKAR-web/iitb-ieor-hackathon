"""Static world: sites, products, customers and helpers. Everything here is synthetic."""
import datetime
import json
import math
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROAD_FACTOR = 1.3  # road distance vs great-circle distance


def load_world(path=None):
    with open(path or os.path.join(HERE, "data", "world.json"), encoding="utf-8") as f:
        return json.load(f)


def great_circle_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def road_km(a, b):
    """Road distance between two places that have lat/lon."""
    return ROAD_FACTOR * great_circle_km(a["lat"], a["lon"], b["lat"], b["lon"])


def week_date(world, week):
    start = datetime.date.fromisoformat(world["start_date"])
    return start + datetime.timedelta(weeks=week)


def distance_table(world):
    """Road km from every site to every customer and prospect."""
    places = dict(world["customers"])
    places.update(world["prospects"])
    return {s: {c: round(road_km(site, p), 1) for c, p in places.items()}
            for s, site in world["sites"].items()}
