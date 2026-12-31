# Allergens: the dataset's 7 allergen names, the words people actually type for them, and what a chat message
# says about them ("no dairy", "I'm allergic to nuts").

import re

from app.errors import AppError

CANONICAL = {"gluten", "tree_nut", "peanut", "soy", "dairy", "egg", "shellfish"}

SYNONYMS: dict[str, set[str]] = {
    "peanuts": {"peanut"}, "groundnut": {"peanut"}, "groundnuts": {"peanut"},
    "nut": {"peanut", "tree_nut"}, "nuts": {"peanut", "tree_nut"},
    "tree nut": {"tree_nut"}, "tree nuts": {"tree_nut"}, "treenut": {"tree_nut"}, "tree-nut": {"tree_nut"},
    "almond": {"tree_nut"}, "cashew": {"tree_nut"}, "walnut": {"tree_nut"}, "pistachio": {"tree_nut"},
    "almonds": {"tree_nut"}, "cashews": {"tree_nut"}, "walnuts": {"tree_nut"}, "pistachios": {"tree_nut"},
    "hazelnut": {"tree_nut"}, "hazelnuts": {"tree_nut"},
    "milk": {"dairy"}, "lactose": {"dairy"}, "dairy products": {"dairy"},
    "wheat": {"gluten"},
    "soya": {"soy"}, "soybean": {"soy"}, "soybeans": {"soy"},
    "eggs": {"egg"},
    "prawn": {"shellfish"}, "prawns": {"shellfish"}, "shrimp": {"shellfish"}, "shrimps": {"shellfish"},
    "crab": {"shellfish"}, "lobster": {"shellfish"}, "seafood": {"shellfish"},
}
# Ingredients that mean an allergen in a profile or after "allergic to", but not after a plain "no"
# ("no paneer" is a taste, "allergic to paneer" is dairy).
INGREDIENTS: dict[str, set[str]] = {
    **{word: {"dairy"} for word in ("cheese", "paneer", "ghee", "butter", "curd", "yogurt", "yoghurt", "cream",
                                    "whey", "casein")},
    **{word: {"gluten"} for word in ("maida", "atta", "flour", "sooji")},
    "tofu": {"soy"},
}
NOTHING = {"none", "nil", "no", "na", "n/a"}  # people type these to say "no allergies"


# "Tree_Nut" -> {"tree_nut"}, "cheese" -> {"dairy"}, "sesame" -> an empty set (we have no data on it).
def lookup(name: str) -> set[str]:
    key = name.strip().lower().replace("_", " ")
    canonical = key.replace(" ", "_").replace("-", "_")
    if canonical in CANONICAL:
        return {canonical}
    return SYNONYMS.get(key) or INGREDIENTS.get(key) or set()


# Turn names into dataset names, without duplicates. A name we have no data for is refused: keeping it would look
# like protection while no dish would ever be blocked.
def normalize(names: list[str] | set[str]) -> list[str]:
    result: set[str] = set()
    unknown: list[str] = []
    for raw in names:
        if not raw or not raw.strip() or raw.strip().lower() in NOTHING:
            continue
        found = lookup(raw)
        result |= found
        if not found:
            unknown.append(raw.strip()[:40])
    if unknown:
        known = ", ".join(sorted(CANONICAL)).replace("_", " ")
        raise AppError("UNKNOWN_ALLERGEN", f"Twiggy has no allergen data for: {', '.join(unknown)}. "
                       f"It can only check: {known}.", 422)
    return sorted(result)


# ---------- allergens in a chat message ----------

# A regex for any of these words, longest first ("tree nuts" before "nuts").
def any_of(words) -> str:
    return "(?:" + "|".join(re.escape(w).replace("\\ ", r"[\s_-]+") for w in sorted(words, key=len, reverse=True)) + ")"


# A list of them: "nuts, dairy and eggs".
def list_of(words) -> str:
    joiner = r"(?:\s*(?:,|&|/|\band\b|\bor\b|\bnor\b|\baur\b|\bno\b|\bany\b))+\s*"
    return rf"{any_of(words)}\b(?:{joiner}{any_of(words)}\b)*"


NAMES = {c.replace("_", " ") for c in CANONICAL} | set(SYNONYMS)
EVERYTHING = NAMES | set(INGREDIENTS)
WORD = re.compile(rf"\b{any_of(EVERYTHING)}\b", re.IGNORECASE)
NOT_ALLERGIC = re.compile(rf"\bnot\s+(?:allergic|intolerant)\s+to\s+({list_of(EVERYTHING)})", re.IGNORECASE)
AVOID = [re.compile(pattern, re.IGNORECASE) for pattern in (
    # "allergic to cheese", "peanut allergy", "nuts se allergy"
    rf"\b(?:allergic|allergy|allergies|intolerant|intolerance)\s*(?:to|:|of)?\s*(?:any\s+)?({list_of(EVERYTHING)})",
    rf"\b({list_of(EVERYTHING)})\s+(?:se\s+)?(?:allergy|allergies|allergic|intolerant|intolerance)\b",
    # "no dairy", "without any nuts", "can't eat eggs", "bina egg"
    r"\b(?:no|without|avoid|skip|exclude|bina|minus|(?:don'?t|do not|can'?t|cannot|never)\s+(?:want|eat|have|add|"
    rf"like|include|use|take|put))\s+(?:any\s+|the\s+)?({list_of(NAMES)})",
    # "dairy-free", "gluten and dairy free", "egg nahi", "dairy mat"
    rf"\b({list_of(NAMES)})[\s-]*(?:free|nahi|nahin|mat)\b",
)]
NOW_FINE = re.compile(rf"\b({list_of(NAMES)})\s+(?:is|are)\s+(?:ok|okay|fine|allowed|alright)\b", re.IGNORECASE)


# "nuts and dairy" -> {"peanut", "tree_nut", "dairy"}
def names_in(text: str) -> set[str]:
    return set().union(*(lookup(re.sub(r"[\s_-]+", " ", word)) for word in WORD.findall(text)))


# What one message says: (allergens to avoid from now on, allergens that are fine again).
def read_message(text: str) -> tuple[set[str], set[str]]:
    text = text.replace("\u2019", "'")  # phones type a curly apostrophe
    fine = set().union(*(names_in(m) for m in NOT_ALLERGIC.findall(text)))
    rest = NOT_ALLERGIC.sub(" ", text)
    avoid = set().union(*(names_in(m) for pattern in AVOID for m in pattern.findall(rest)))
    if "?" not in rest:  # "is dairy fine?" is a question, not permission
        fine |= set().union(*(names_in(m) for m in NOW_FINE.findall(rest)))
    return avoid, fine - avoid


# Everything the user asked to avoid in this chat, from all their messages in order. The saved profile's allergens
# are separate and can't be lifted by a message.
def avoided_in_chat(messages: list[str]) -> list[str]:
    result: set[str] = set()
    for text in messages:
        avoid, fine = read_message(text)
        result = (result | avoid) - fine
    return sorted(result)
