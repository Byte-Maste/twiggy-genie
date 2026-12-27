# Ask or act: decide in code when a request is too vague, so Genie asks exactly ONE question.
# Act:  the message has an anchor - a dish/cuisine/restaurant word from the dataset, a meal, a diet word,
#       a price, a time, a spice word.
# Ask:  no anchor at all ("something nice"), or a reference to something that doesn't exist yet
#       ("make it two" with an empty cart and nothing discussed).

import json
import re
from functools import lru_cache

from app.config import settings

EXTRA_ANCHORS = {
    "breakfast", "lunch", "dinner", "snack", "snacks", "dessert", "desserts", "sweet", "spicy", "mild",
    "veg", "vegetarian", "nonveg", "jain", "egg", "chicken", "mutton", "fish", "prawn", "paneer", "biryani",
    "pizza", "burger", "noodles", "rice", "curry", "dosa", "idli", "chaat", "thali", "roll", "healthy",
    "salad", "soup", "coffee", "tea", "chai", "light", "heavy", "seafood", "chinese", "north", "south",
    "street", "usual", "again", "repeat", "track", "cancel", "status", "order", "cart",
    # Hinglish food words (Hindi in Roman script)
    "teekha", "tikha", "teekhi", "mirchi", "meetha", "mithai", "khana", "nashta", "chawal", "dal", "roti",
    "halka", "bhook", "sabzi", "khichdi", "lassi",
}
NOT_ANCHORS = {"regular", "special", "house", "point", "corner", "junction", "express", "royal", "hub",
               "large", "small", "half", "full", "plate"}
REFERENCE = re.compile(r"\b(make it|same|another|one more|swap|replace|that one|it two|it three|"
                       r"less spicy|more spicy|instead|ek aur|wahi|do kar do|badal do)\b", re.IGNORECASE)
PRICE_OR_TIME = re.compile(r"(₹|rs\.?|rupees|\b\d+\b|minutes?|mins?|under|below|budget|cheap)", re.IGNORECASE)


# Every food word in the dataset (dish names, restaurant names, cuisines), loaded once.
@lru_cache
def food_words() -> frozenset[str]:
    data_dir = settings().data_dir
    words = set(EXTRA_ANCHORS)
    for file_name, keys in (("dishes.json", ("name",)), ("restaurants.json", ("name", "cuisine"))):
        for row in json.loads((data_dir / file_name).read_text(encoding="utf-8")):
            for key in keys:
                words |= {w for w in re.findall(r"[a-z]+", row[key].lower()) if len(w) >= 4}
    return frozenset(words - NOT_ANCHORS)


# A note for the system prompt telling the model to ask one question, or None to go ahead and act.
def clarification_note(text: str, cart_empty: bool, has_history: bool) -> str | None:
    if REFERENCE.search(text) and cart_empty and not has_history:
        return ("The user refers to something ('make it two', 'swap it'...) but the cart is empty and nothing "
                "was discussed. Do not call any cart tool. Ask exactly one short question about what they want.")

    words = set(re.findall(r"[a-z]+", text.lower()))
    if not (words & food_words()) and not PRICE_OR_TIME.search(text) and not has_history:
        return ("The request has no dish, cuisine, restaurant, meal, price or time to act on. Do not search or "
                "add anything yet. Ask exactly one short question (for example cuisine or budget).")
    return None
