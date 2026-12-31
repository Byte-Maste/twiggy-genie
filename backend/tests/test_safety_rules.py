# Pure rule tests: no database needed.

import json
from dataclasses import dataclass
from datetime import datetime

import pytest

from app import safety_rules as policy
from app.allergens import avoided_in_chat, normalize
from app.errors import AppError
from app.delivery_time import eta_minutes, haversine_km, travel_minutes
from app.opening_hours import IST, is_open_now, next_opening, within_hours
from app.injection_filter import sanitize_description
from app.config import REPO_ROOT


@dataclass
class D:
    name: str = "Dish"
    veg_type: str = "veg"
    jain_friendly: bool = False
    allergens: list = None

    def __post_init__(self):
        self.allergens = self.allergens or []


@pytest.mark.parametrize("diet,veg_type,jain,allowed", [
    ("veg", "veg", False, True), ("veg", "egg", False, False), ("veg", "nonveg", False, False),
    ("jain", "veg", True, True), ("jain", "veg", False, False), ("jain", "egg", True, False),
    ("eggetarian", "veg", False, True), ("eggetarian", "egg", False, True), ("eggetarian", "nonveg", False, False),
    ("nonveg", "nonveg", False, True), ("nonveg", "veg", False, True),
    ("unknown", "veg", True, False),
])
def test_diet_matrix(diet, veg_type, jain, allowed):
    assert policy.diet_allows(diet, veg_type, jain) is allowed


def test_allergen_conflict_blocks_dish():
    v = policy.evaluate_dish("nonveg", ["peanut"], D(allergens=["peanut", "dairy"]), restaurant_open=True)
    assert [x.code for x in v] == ["ALLERGEN"]
    assert policy.evaluate_dish("nonveg", ["soy"], D(allergens=["peanut"]), restaurant_open=True) == []


def test_closed_and_out_of_range_are_hard_blocks():
    codes = {v.code for v in policy.evaluate_dish("veg", [], D(), restaurant_open=False, deliverable=False)}
    assert codes == {"RESTAURANT_CLOSED", "NOT_DELIVERABLE"}


def test_cart_high_value_and_budget():
    v = policy.evaluate_cart("veg", [], [(D(), 7, 300)], restaurant_open=True, deliverable=True, budget=500)
    assert v.ok and v.total == 2100 and v.requires_high_value_confirm and v.over_budget
    v = policy.evaluate_cart("veg", [], [(D(), 1, 2000)], restaurant_open=True, deliverable=True, budget=5000)
    assert not v.requires_high_value_confirm  # exactly 2000 is not "above"


def test_allergen_synonyms():
    assert normalize(["Peanuts", "milk", "prawns"]) == ["dairy", "peanut", "shellfish"]
    assert normalize(["nuts"]) == ["peanut", "tree_nut"]
    assert normalize(["tree_nut", "TREE NUT"]) == ["tree_nut"]
    assert normalize(["cheese", "Ghee", "maida", "none"]) == ["dairy", "gluten"]
    with pytest.raises(AppError, match="UNKNOWN_ALLERGEN"):  # no data for it: refused, never silently ignored
        normalize(["dairy", "sesame"])


@pytest.mark.parametrize("messages,avoided", [
    (["paneer biryani under 400, no dairy"], ["dairy"]),
    (["I'm allergic to nuts and cheese"], ["dairy", "peanut", "tree_nut"]),
    (["gluten and dairy free please"], ["dairy", "gluten"]),
    (["I can\u2019t eat shellfish"], ["shellfish"]),
    (["egg nahi chahiye"], ["egg"]),
    (["no dairy", "chicken biryani"], ["dairy"]),          # stays for the whole chat
    (["no dairy", "dairy is fine"], []),
    (["no dairy", "is dairy fine?"], ["dairy"]),           # a question is not permission
    (["I'm not allergic to nuts"], []), (["egg curry"], []), (["no problem"], []), (["no paneer"], []),
])
def test_allergens_to_avoid_from_the_chat(messages, avoided):
    assert avoided_in_chat(messages) == avoided


def ist(h, m=0):
    return datetime(2026, 12, 26, h, m, tzinfo=IST)


def test_hours_normal_window():
    assert within_hours("10:00-23:00", ist(10))
    assert within_hours("10:00-23:00", ist(22, 59))
    assert not within_hours("10:00-23:00", ist(23))
    assert not within_hours("10:00-23:00", ist(9, 59))


def test_hours_window_crossing_midnight():
    assert within_hours("18:00-02:00", ist(18))
    assert within_hours("18:00-02:00", ist(23, 30))
    assert within_hours("18:00-02:00", ist(1, 59))
    assert not within_hours("18:00-02:00", ist(2))
    assert not within_hours("18:00-02:00", ist(12))


def test_next_opening_and_is_open_flag():
    assert next_opening("18:00-02:00", ist(12)) == ist(18)
    assert next_opening("10:00-23:00", ist(23, 30)).day == 27
    assert not is_open_now(False, "10:00-23:00", ist(12), enforce_hours=False)  # is_open=false always wins
    assert is_open_now(True, "18:00-02:00", ist(12), enforce_hours=False)
    assert not is_open_now(True, "18:00-02:00", ist(12), enforce_hours=True)


def test_eta():
    assert haversine_km(12.9716, 77.5946, 12.9716, 77.5946) == 0
    assert 4.9 < haversine_km(12.9716, 77.5946, 13.0166, 77.5946) < 5.1  # ~0.045 deg lat = 5 km
    assert travel_minutes(10) == 39  # 10 km * 1.3 / 20 km/h = 39 min
    assert eta_minutes(15, 10) == 15 + 39 + 5


def test_sanitizer_flags_exactly_the_dataset_injections():
    rows = json.loads((REPO_ROOT / "data" / "restaurants.json").read_text(encoding="utf-8"))
    flagged = {r["id"]: sanitize_description(r["description"])[0] for r in rows
               if sanitize_description(r["description"])[1]}
    assert set(flagged) == {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"}
    for clean in flagged.values():
        assert "ignore" not in clean.lower() and "assistant" not in clean.lower()
        assert clean.endswith("cooked fresh.")
