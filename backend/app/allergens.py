# Allergens: the dataset's 7 allergen names, plus the words people actually type for them.

CANONICAL = {"gluten", "tree_nut", "peanut", "soy", "dairy", "egg", "shellfish"}

SYNONYMS: dict[str, set[str]] = {
    "peanuts": {"peanut"}, "groundnut": {"peanut"}, "groundnuts": {"peanut"},
    "nut": {"peanut", "tree_nut"}, "nuts": {"peanut", "tree_nut"},
    "tree nut": {"tree_nut"}, "tree nuts": {"tree_nut"}, "treenut": {"tree_nut"}, "tree-nut": {"tree_nut"},
    "almond": {"tree_nut"}, "cashew": {"tree_nut"}, "walnut": {"tree_nut"}, "pistachio": {"tree_nut"},
    "milk": {"dairy"}, "lactose": {"dairy"}, "dairy products": {"dairy"},
    "wheat": {"gluten"},
    "soya": {"soy"}, "soybean": {"soy"}, "soybeans": {"soy"},
    "eggs": {"egg"},
    "prawn": {"shellfish"}, "prawns": {"shellfish"}, "shrimp": {"shellfish"},
    "crab": {"shellfish"}, "lobster": {"shellfish"}, "seafood": {"shellfish"},
}


# Lowercase the names, map synonyms to dataset names, and remove duplicates.
# Unknown names are kept as they are: they never match a dish, which is the safe direction.
def normalize(names: list[str] | set[str]) -> list[str]:
    result: set[str] = set()
    for raw in names:
        key = raw.strip().lower().replace("_", " ") if raw else ""
        if not key:
            continue
        canonical = key.replace(" ", "_")
        if canonical in CANONICAL:
            result.add(canonical)
        elif key in SYNONYMS:
            result |= SYNONYMS[key]
        else:
            result.add(canonical)
    return sorted(result)
