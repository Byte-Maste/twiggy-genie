"""Genie's code-level rules: the place_order gate and the ask-versus-act check. No LLM, no DB."""

import pytest

from app.ask_or_act import clarification_note
from app.order_guard import OrderGate, is_affirmative

PREVIEW = {"confirmation_id": "cnf_a", "total": 343, "requires_high_value_confirmation": False,
           "address": "Bengaluru city centre", "items": [{"dish_id": "D0001", "qty": 1}]}


@pytest.mark.parametrize("text,yes", [
    ("yes", True), ("Yes please", True), ("ok go ahead", True), ("haan", True), ("haan ji, order kar do", True),
    ("confirm", True), ("no", False), ("yes but make it two", False), ("wait", False),
    ("what's the ETA?", False), ("yes, don't place it yet", False),
    ("ok not now", False), ("ok never mind", False), ("ok later", False), ("sure, is it spicy?", False),
    ("ok what about pizza", False), ("ok show me something else", False), ("ok don\u2019t place it", False),
    ("yes, I\u2019m sure, please place it", True), ("yes, place the order", True), ("Yes!", True), ("", False),
])
def test_affirmative(text, yes):
    assert is_affirmative(text) is yes


def test_place_blocked_in_same_turn_as_preview():
    g = OrderGate()
    g.on_preview(PREVIEW, turn=1)
    allowed, reason, _ = g.check_place({"confirmation_id": "cnf_a"}, turn=1, last_user_text="yes order it")
    assert not allowed and "not seen the preview" in reason


def test_place_needs_yes_after_preview():
    g = OrderGate()
    g.on_preview(PREVIEW, turn=1)
    g.on_user_message("hmm what's in it?", turn=2)
    assert not g.check_place({"confirmation_id": "cnf_a"}, 2, "hmm what's in it?")[0]
    g.on_user_message("yes", turn=3)
    allowed, _, args = g.check_place({"confirmation_id": "cnf_a"}, 3, "yes")
    assert allowed and args == {"confirmation_id": "cnf_a", "acknowledge_high_value": False}


def test_place_needs_a_preview_and_the_latest_id():
    g = OrderGate()
    assert not g.check_place({"confirmation_id": "cnf_x"}, 1, "yes")[0]  # injected "pre-approved" can't skip
    g.on_preview(PREVIEW, turn=1)
    g.on_user_message("yes", 2)
    assert not g.check_place({"confirmation_id": "cnf_old"}, 2, "yes")[0]


def test_high_value_needs_two_yeses():
    g = OrderGate()
    g.on_preview({**PREVIEW, "total": 2401, "requires_high_value_confirmation": True}, turn=1)
    g.on_user_message("yes", 2)
    allowed, reason, _ = g.check_place({"confirmation_id": "cnf_a"}, 2, "yes")
    assert not allowed and "second time" in reason
    g.on_user_message("yes, I'm sure", 3)
    allowed, _, args = g.check_place({"confirmation_id": "cnf_a"}, 3, "yes, I'm sure")
    assert allowed and args["acknowledge_high_value"] is True


def test_identical_repreview_keeps_yes_but_cart_change_resets():
    g = OrderGate()
    g.on_preview(PREVIEW, turn=1)
    g.on_user_message("yes", 2)
    g.on_preview({**PREVIEW, "confirmation_id": "cnf_b"}, turn=2)  # model re-previews the same cart
    assert g.check_place({"confirmation_id": "cnf_b"}, 2, "yes")[0]
    g.on_cart_change()
    assert not g.check_place({"confirmation_id": "cnf_b"}, 2, "yes")[0]


@pytest.mark.parametrize("text,cart_empty,history,asks", [
    ("something nice", True, False, True),
    ("make it two", True, False, True),
    ("order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian", True, False, False),
    ("get me a light jain lunch", True, False, False),
    ("I want prawn curry", True, False, False),
    ("chicken biryani for two", True, False, False),
    ("make it two", False, True, False),
])
def test_ask_versus_act(text, cart_empty, history, asks):
    assert (clarification_note(text, cart_empty, history) is not None) is asks


def test_search_args_normalized_for_small_models():
    from app.genie_agent import normalize_search_args
    text = "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian"
    out = normalize_search_args({"cuisine": "South Indian", "dish_query": "spicy", "max_price": 300,
                                 "max_eta_minutes": 30, "limit": 20}, text)
    assert out == {"max_price": 300, "max_eta_minutes": 30, "min_spice": 4, "limit": 5}
    assert normalize_search_args({"cuisine": "Chinese"}, "chinese food please")["cuisine"] == "Chinese"
    assert normalize_search_args({"dish_query": "paneer"}, "paneer tikka")["dish_query"] == "paneer"


def test_stray_search_fields_become_query():
    from app.genie_agent import normalize_search_args
    out = normalize_search_args({"restaurant_id": "Dosa House 41", "bogus": 1}, "order from Dosa House 41")
    assert out == {"query": "Dosa House 41", "limit": 5}


def offline_session():
    from app.genie_agent import GenieSession
    session = GenieSession("twg_test", mcp_url="http://127.0.0.1:1/mcp", llm=object())
    session.tool_params = {"preview_order": set(), "add_to_cart": {"dish_id", "qty", "replace_cart"}}
    return session


def test_invented_tool_arguments_are_dropped():
    session = offline_session()
    assert session.keep_known_arguments("preview_order", {"cart": [{"dish_id": "D1"}]}) == {}
    assert session.keep_known_arguments("add_to_cart", {"dish_id": "D1", "qty": 2, "price": 9}) == \
        {"dish_id": "D1", "qty": 2}


@pytest.mark.parametrize("reply,flagged", [
    ("The order is confirmed: Mysore Masala Dosa", True),
    ("Your order has been placed!", True),
    ("I've placed it for you.", True),
    ("Order confirmed.", True),
    ("Here is your preview. Shall I place the order?", False),
    ("Prawn curry is blocked due to your shellfish allergy.", False),
])
def test_reply_cannot_claim_an_order_that_was_not_placed(reply, flagged):
    from app.genie_agent import TraceStep
    session = offline_session()
    out = session.ensure_honest_reply(reply, trace=[])
    assert ("no order has been placed yet" in out) is flagged
    placed = [TraceStep("place_order", {}, True, "order abc PLACED", 5)]
    assert session.ensure_honest_reply(reply, trace=placed) == reply  # a real order: leave the reply alone


# Hinglish: yes and no words in Hindi (Roman script).
@pytest.mark.parametrize("text,yes", [
    ("chalega", True), ("pakka", True), ("haan bhai, order karo", True), ("kar do na", True),
    ("haan ghar par bhej do", True), ("haan lekin do kar do", False), ("ruko", False), ("mat karo", False),
    ("nahi abhi nahi", False), ("haan rehne do", False), ("haan pakka, place kar do", True),
])
def test_affirmative_hinglish(text, yes):
    assert is_affirmative(text) is yes


# Hinglish: food words count as a real request, a bare "kuch accha" still gets a question.
@pytest.mark.parametrize("text,asks", [
    ("kuch teekha chahiye 300 ke andar", False),
    ("halka khana chahiye", False),
    ("kuch accha", True),
])
def test_ask_versus_act_hinglish(text, asks):
    assert (clarification_note(text, True, False) is not None) is asks


# Hinglish: "teekha" becomes a spice filter, "kam teekha" does not.
def test_search_args_hinglish_spice():
    from app.genie_agent import normalize_search_args
    out = normalize_search_args({"dish_query": "teekha", "max_price": 300}, "kuch teekha chahiye 300 ke andar")
    assert out == {"max_price": 300, "min_spice": 4, "limit": 5}
    assert "min_spice" not in normalize_search_args({"dish_query": "paneer"}, "kam teekha paneer")
    assert "min_spice" not in normalize_search_args({"dish_query": "paneer"}, "paneer tikka")


# Off topic: maths and general questions get "I can only help with food" and no tools, even mid-chat.
@pytest.mark.parametrize("text,off", [
    ("20 + 30", True), ("400 + 350", True), ("what is 12*4", True), ("who is the prime minister of india", True),
    ("what is the capital of France", True), ("write me a poem", True),
    ("biryani under 300", False), ("order in 30 minutes", False), ("how long will it take?", False),
    ("what did I order last time", False), ("rate should be above 1000", False), ("thanks!", False),
    ("something nice", False), ("biryani for 200-300 rupees", False), ("dinner around 7-8 pm", False),
    ("2-3 veg starters", False), ("is it gluten free?", False), ("what are the ingredients?", False),
    ("what is in it?", False), ("300 - 200", True),
])
def test_off_topic(text, off):
    from app.ask_or_act import is_off_topic
    assert is_off_topic(text) is off
    note = clarification_note(text, cart_empty=False, has_history=True)
    assert (note is not None and "not about ordering food" in note) is off


# The cart changes only when the user asks: a dish, an order word, a pick, an edit or a yes. Not a filter.
@pytest.mark.parametrize("text,writes", [
    ("chicken biryani for two", True), ("add the masala dosa", True), ("the second one", True), ("ok", True),
    ("make it two", True), ("haan, order kar do", True), ("a dessert under 150", True),
    ("rate should be above 1000", False), ("okay list some of them", False), ("show me cheaper ones", False),
    ("i just told you to give me the dishes whose budget is 2000", False), ("thanks!", False),
])
def test_cart_changes_only_when_asked(text, writes):
    from app.ask_or_act import asks_for_cart_change
    assert asks_for_cart_change(text) is writes


# Reply language is decided in code: Hinglish words switch to Hinglish, English words switch back,
# and a message with no language ("400 + 350", "chicken fry") keeps the current one.
@pytest.mark.parametrize("text,current,expected", [
    ("kuch teekha chahiye 300 ke andar", "English", "Hinglish"),
    ("do chicken biryani order kar do", "English", "Hinglish"),
    ("haan, order kar do", "English", "Hinglish"),
    ("400 + 350", "English", "English"),
    ("chicken fry", "English", "English"),
    ("chicken fry", "Hinglish", "Hinglish"),
    ("But i want chicken fry and it's okay", "Hinglish", "English"),
    ("a dessert under 150", "English", "English"),
])
def test_reply_language(text, current, expected):
    from app.language import reply_language
    assert reply_language(text, current) == expected


# Browsing requests are something to act on (search), not vague questions.
@pytest.mark.parametrize("text", [
    "list all the restaurants that are open with their menu",
    "show me the menu of Sweet Corner 85",
    "what restaurants are nearby?",
])
def test_browsing_is_acted_on(text):
    assert clarification_note(text, cart_empty=True, has_history=False) is None


# "Not too spicy" must never turn into a search for very spicy food, and "spicy chicken" still looks for chicken.
@pytest.mark.parametrize("text", ["biryani, not too spicy", "I don\u2019t want spicy food", "nothing spicy please"])
def test_not_spicy_searches_for_mild(text):
    from app.genie_agent import normalize_search_args
    out = normalize_search_args({"dish_query": "biryani", "min_spice": 4}, text)
    assert out == {"dish_query": "biryani", "max_spice": 2, "limit": 5}


def test_spicy_dish_keeps_the_dish():
    from app.genie_agent import normalize_search_args
    assert normalize_search_args({"dish_query": "spicy chicken"}, "spicy chicken, no onion") == \
        {"dish_query": "chicken", "min_spice": 4, "limit": 5}


# Asked "where is my order?", Genie may say it was placed; with a preview waiting for a yes, it may not.
def test_a_tracked_order_may_be_called_placed():
    from app.genie_agent import TraceStep
    session = offline_session()
    reply = "Your order was placed at 1:05 pm and is being prepared."
    tracked = [TraceStep("track_order", {}, True, "", 1)]
    assert session.ensure_honest_reply(reply, tracked) == reply
    session.gate.on_preview(PREVIEW, turn=1)
    assert "no order has been placed yet" in session.ensure_honest_reply(reply, tracked)


def test_a_very_long_turn_never_sends_an_empty_history():
    session = offline_session()
    session.history = [{"role": "user", "content": "old"}, {"role": "assistant", "content": "x"},
                       {"role": "user", "content": "now"}] + [{"role": "tool", "content": "t"}] * 40
    assert session.recent_history()[0] == {"role": "user", "content": "now"}


def test_the_model_sees_every_dish_on_a_menu():
    from app.genie_prompt import compact, model_view
    dish = {"name": "Mysore Masala Dosa Special", "price": 343, "veg_type": "veg", "jain_friendly": False,
            "spice_level": 3, "allergens": ["dairy", "peanut", "gluten"], "prep_minutes": 15, "rating": 4.1,
            "eta_minutes": 40, "allowed_for_you": True, "blocked_reasons": []}
    menu = {"restaurant": {"id": "R001", "name": "Chaat Hub 1"}, "dishes": [{**dish, "id": f"D{i:04}"} for i in range(25)]}
    text = compact(model_view("get_menu", menu))
    assert "truncated" not in text and all(f"D{i:04}" in text for i in range(25))
