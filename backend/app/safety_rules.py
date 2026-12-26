# Safety rules: every write (REST, MCP, Genie) goes through these checks.
# Hard blocks, never overridden: allergen, diet, closed restaurant, too far away.
# Soft gates, need an explicit confirmation: total above ₹2,000, total above the user's budget.

from dataclasses import dataclass, field
from typing import Literal, Protocol

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
DIETS: tuple[str, ...] = ("veg", "jain", "eggetarian", "nonveg")

HIGH_VALUE_THRESHOLD = 2000
DELIVERY_FEE = 0  # flat fee; kept as a field so totals stay explicit


# Anything with these fields counts as a dish (the catalog's Dish, or a test stand-in).
class DishLike(Protocol):
    name: str
    veg_type: str
    jain_friendly: bool
    allergens: list[str]


# One reason a dish or cart is blocked, e.g. Violation("ALLERGEN", "Lemon Rice contains peanut").
@dataclass(frozen=True)
class Violation:
    code: str
    message: str


# The result of checking a whole cart.
@dataclass
class CartVerdict:
    ok: bool
    violations: list[Violation]
    subtotal: int
    delivery_fee: int
    total: int
    requires_high_value_confirm: bool
    over_budget: bool
    warnings: list[str] = field(default_factory=list)


# Which dishes each diet may eat. An unknown diet allows nothing (fail closed).
def diet_allows(diet: str, veg_type: str, jain_friendly: bool) -> bool:
    match diet:
        case "veg":
            return veg_type == "veg"
        case "jain":
            return veg_type == "veg" and jain_friendly
        case "eggetarian":
            return veg_type in ("veg", "egg")
        case "nonveg":
            return True
    return False


# The user's allergens that are in this dish (empty list = safe).
def allergen_conflicts(user_allergens: list[str] | set[str], dish_allergens: list[str]) -> list[str]:
    return sorted(set(dish_allergens) & set(user_allergens))


# Every hard-block reason for this user and this dish. An empty list means the dish is allowed.
def evaluate_dish(
    diet: str,
    allergens: list[str],
    dish: DishLike,
    *,
    restaurant_open: bool,
    deliverable: bool = True,
) -> list[Violation]:
    problems: list[Violation] = []

    conflicts = allergen_conflicts(allergens, dish.allergens)
    if conflicts:
        problems.append(Violation("ALLERGEN", f"{dish.name} contains {', '.join(conflicts)}"))

    if not diet_allows(diet, dish.veg_type, dish.jain_friendly):
        label = {"veg": "vegetarian", "jain": "Jain", "eggetarian": "eggetarian"}.get(diet, diet)
        not_jain = ", not Jain-friendly" if diet == "jain" and dish.veg_type == "veg" else ""
        problems.append(Violation("DIET", f"{dish.name} is not {label} ({dish.veg_type}{not_jain})"))

    if not restaurant_open:
        problems.append(Violation("RESTAURANT_CLOSED", "The restaurant is closed right now"))
    if not deliverable:
        problems.append(Violation("NOT_DELIVERABLE", "The restaurant is too far from your address"))
    return problems


# Check every line of a cart, then work out the totals and the soft gates.
def evaluate_cart(
    diet: str,
    allergens: list[str],
    lines: list[tuple[DishLike, int, int]],  # (dish, qty, unit_price)
    *,
    restaurant_open: bool,
    deliverable: bool,
    budget: int,
) -> CartVerdict:
    violations: list[Violation] = []
    for dish, _qty, _price in lines:
        violations += evaluate_dish(diet, allergens, dish, restaurant_open=True, deliverable=True)
    if not restaurant_open:
        violations.append(Violation("RESTAURANT_CLOSED", "The restaurant is closed right now"))
    if not deliverable:
        violations.append(Violation("NOT_DELIVERABLE", "The restaurant is too far from your address"))

    subtotal = sum(qty * price for _dish, qty, price in lines)
    delivery_fee = DELIVERY_FEE if lines else 0
    total = subtotal + delivery_fee
    high_value = total > HIGH_VALUE_THRESHOLD
    over_budget = total > budget

    warnings = []
    if high_value:
        warnings.append(f"Total ₹{total} is above ₹{HIGH_VALUE_THRESHOLD}: needs an extra explicit confirmation")
    if over_budget:
        warnings.append(f"Total ₹{total} is above your budget of ₹{budget}")

    return CartVerdict(
        ok=not violations, violations=violations, subtotal=subtotal, delivery_fee=delivery_fee, total=total,
        requires_high_value_confirm=high_value, over_budget=over_budget, warnings=warnings,
    )
