# Ask or act: decide in code when a request is too vague, so Genie asks exactly ONE question.
# Act:  the message has an anchor - a dish/cuisine/restaurant word from the dataset, a meal, a diet word,
#       a price, a time, a spice word.
# Ask:  no anchor at all ("something nice"), or a reference to something that doesn't exist yet
#       ("make it two" with an empty cart and nothing discussed).
# Off topic: maths ("20 + 30") or a general question ("who is the prime minister?") gets no tools and a
#       polite "I can only help with food", at any point in the chat.
# Cart writes: add_to_cart / update_cart_item only when the message asks for it (a dish, "order", "add",
#       "the second one", "make it two", "yes"...). A filter like "rating above 4" only searches.

import json
import re
from functools import lru_cache

from app.config import settings
from app.order_guard import is_affirmative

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
# Browsing words: "list the open restaurants with their menu" is something to act on (a search), not vague.
# They make Genie search, but never count as asking to ADD something to the cart.
BROWSE_ANCHORS = {"restaurant", "restaurants", "menu", "menus", "nearby", "open", "dishes", "food", "eat"}
NOT_ANCHORS = {"regular", "special", "house", "point", "corner", "junction", "express", "royal", "hub",
               "large", "small", "half", "full", "plate"}
REFERENCE = re.compile(r"\b(make it|same|another|one more|swap|replace|that one|it two|it three|"
                       r"less spicy|more spicy|instead|ek aur|wahi|do kar do|badal do)\b", re.IGNORECASE)
# A price or a time. A bare number is not enough ("20 + 30" is maths, not a budget).
PRICE_OR_TIME = re.compile(r"₹|\b(rs\.?|rupees|minutes?|mins?|under|below|budget|cheap|ke andar)\b", re.IGNORECASE)

# Off topic: a sum like "400 + 350" or "what is 12*4", or a general question / task with nothing about food.
# "200-300" or "7 - 8" is a range (a budget, a time, a count), not a subtraction.
RANGE = re.compile(r"(?<![\d.])(\d+)\s*[-\u2013]\s*(\d+)(?![\d.])")
MATH = re.compile(r"\d+(\.\d+)?\s*([-+*/x×÷^%]|plus|minus|times|into|divided by)\s*\d", re.IGNORECASE)
GENERAL_QUESTION = re.compile(
    r"^\s*(who|what|when|where|why|how|which|is|are|can you|could you|tell me|explain|define|write|calculate|"
    r"solve|translate|code|compose)\b", re.IGNORECASE)
ON_TOPIC = re.compile(
    r"\b(order\w*|cart|track\w*|cancel\w*|status|deliver\w*|eta|arriv\w*|reach|restaurants?|menu|dish\w*|food|"
    r"eat\w*|hungry|meal|price\w*|cost\w*|cheap\w*|budget|rat(e|ed|ing)|options?|recommend\w*|suggest\w*|best|"
    r"popular|first|second|third|last|one|two|three|more|else|others?|address|pay\w*|bill|total|preview|"
    r"confirm\w*|allerg\w*|diet|spic\w*|usual|same|again|long|take|time|wait\w*|late|kitna|kab|kahan|der|"
    r"kya khana|ingredients?|contain\w*|gluten|dairy|nuts?|peanuts?|soy|shellfish|vegan|discounts?|offers?|"
    r"coupons?|it|them|remove|health\w*)\b", re.IGNORECASE)
COURTESY = re.compile(r"^\s*(hi|hello|hey|thanks?|thank you|thx|bye|ok|okay|cool|great|namaste|shukriya|"
                      r"dhanyavad|how are you)\b", re.IGNORECASE)

# Words that ask to put something in the cart or change it: an order verb, a pick from a list, or a cart edit.
BUY_WORDS = re.compile(
    r"\b(order|add|buy|book|get me|i'?ll (have|take)|i'?d like|i want|want|place|checkout|usual|same|again|"
    r"repeat|first|second|third|last one|that one|this one|\d+(st|nd|rd|th)|number \d|remove|delete|drop|"
    r"increase|decrease|fewer|change|swap|replace|yes|yeah|yep|sure|haan|ha|ji|chahiye|de do|la do|"
    r"mangwa\w*|mangao|le lo|lelo|kar do|chalega|pakka)\b", re.IGNORECASE)
# Words that only browse: show me, list, compare, which is best... (no cart change unless a buy word is there).
BROWSE_WORDS = re.compile(r"\b(list|show|options?|which|what|suggest\w*|recommend\w*|compare|rat(e|ed|ing)|"
                          r"menu|cheaper|costlier|expensive|above|more than)\b", re.IGNORECASE)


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


# "20 + 30" -> True. "200-300 rupees" and "2-3 veg starters" -> False.
def is_maths(text: str) -> bool:
    without_ranges = RANGE.sub(lambda m: " " if int(m[1]) < int(m[2]) else m[0], text)
    return bool(MATH.search(without_ranges))


# Maths or a general question with nothing about food in it.
def is_off_topic(text: str) -> bool:
    words = set(re.findall(r"[a-z]+", text.lower()))
    if is_maths(text) and not words & food_words():
        return True
    if words & food_words() or ON_TOPIC.search(text) or REFERENCE.search(text) or COURTESY.search(text):
        return False
    return bool(GENERAL_QUESTION.search(text))


# Did this message ask to put something in the cart (or change it)? Browsing alone ("rating above 4",
# "list some options") doesn't. A message that just names food ("chicken biryani for two") does.
def asks_for_cart_change(text: str) -> bool:
    if BUY_WORDS.search(text) or REFERENCE.search(text):
        return True
    if BROWSE_WORDS.search(text):
        return False
    if is_affirmative(text):  # "ok" / "sure" to a dish Genie offered
        return True
    return bool(set(re.findall(r"[a-z]+", text.lower())) & food_words())


# A note for the system prompt telling the model to ask one question, or None to go ahead and act.
def clarification_note(text: str, cart_empty: bool, has_history: bool) -> str | None:
    if is_off_topic(text):
        return ("This message is not about ordering food (maths, general knowledge, coding...). Do not answer it "
                "and do not call any tool. Say in one short sentence that you can only help with ordering food on "
                "Twiggy, then ask what they'd like to eat.")
    if REFERENCE.search(text) and cart_empty and not has_history:
        return ("The user refers to something ('make it two', 'swap it'...) but the cart is empty and nothing "
                "was discussed. Do not call any cart tool. Ask exactly one short question about what they want.")

    words = set(re.findall(r"[a-z]+", text.lower()))
    if not (words & (food_words() | BROWSE_ANCHORS)) and not PRICE_OR_TIME.search(text) and not has_history:
        return ("The request has no dish, cuisine, restaurant, meal, price or time to act on. Do not search or "
                "add anything yet. Ask exactly one short question (for example cuisine or budget).")
    return None
