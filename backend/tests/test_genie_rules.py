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
    ("nahi abhi nahi", False),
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
