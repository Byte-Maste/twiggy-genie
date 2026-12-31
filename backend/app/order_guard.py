# Order guard: Genie's "yes before ordering" rule, enforced in code. The model can't talk its way past it.
# place_order is allowed only when:
#   - a preview was shown to the user in an EARLIER turn, and the model uses that preview's confirmation_id;
#   - the user's latest message is an explicit "yes", sent after the preview;
#   - for totals above ₹2,000, the user said yes twice after the preview.
# The server checks the confirmation id again on its own side (orders.py).

import re
from dataclasses import dataclass

# A message counts as a yes only if ALL of it is a yes: it starts with one of these phrases and nothing is left over
# except harmless filler. So "ok not now", "sure, is it spicy?" and "yes but make it two" are not a yes; the worst that
# can happen is that Genie asks once more.
YES_PHRASE = (
    r"(?:yes+|yeah|yep|yup|ya|y|ok|okay|sure|confirm(?:ed)?|go ahead|place it|place (?:the |my |this )?order|order it|"
    r"do it|haan|ha|han|ji|theek hai|thik hai|bilkul|kar do|place kar do|order kar do|order karo|order kardo|"
    r"chalega|pakka|done|confirm karo|confirm kar do|absolutely|definitely|of course|perfect|correct)")
FILLER = (
    r"(?:please|pls|plz|now|and|then|genie|bhai|yaar|na|thanks|thank you|great|good|cool|fine|i'?m sure|i am sure|"
    r"i confirm|sounds good|looks good|that'?s (?:right|correct|fine|good)|that is (?:right|correct|fine|good)|"
    r"all good|it|the order|my order|this order|to (?:my )?home|ghar par|bhej do|abhi|jaldi|both|again)")
STARTS_WITH_YES = re.compile(rf"^\W*{YES_PHRASE}\b", re.IGNORECASE)
YES_OR_FILLER = re.compile(rf"\b(?:{YES_PHRASE}|{FILLER})(?![\w'])", re.IGNORECASE)


# "yes", "haan ji", "ok go ahead" -> True.  "yes but make it two", "ok not now", "sure, is it spicy?" -> False.
def is_affirmative(text: str) -> bool:
    text = text.replace("\u2019", "'")  # phones type a curly apostrophe
    if "?" in text or not STARTS_WITH_YES.search(text):
        return False
    return not re.search(r"\w", YES_OR_FILLER.sub(" ", text))


@dataclass
class OrderGate:
    confirmation_id: str | None = None
    total: int = 0
    high_value: bool = False
    shown_in_turn: int = -1   # the turn whose reply showed the preview
    yes_count: int = 0        # how many explicit yes messages came after the preview
    signature: str = ""       # what the user saw: items, total, address

    # A short fingerprint of what a preview showed the user.
    @staticmethod
    def make_signature(preview: dict) -> str:
        items = sorted(f"{i['dish_id']}x{i['qty']}" for i in preview.get("items", []))
        return f"{','.join(items)}|{preview.get('total')}|{preview.get('address')}"

    # A new preview. If it's exactly what the user already saw (the model re-previewed), keep their "yes".
    def on_preview(self, preview: dict, turn: int) -> None:
        signature = self.make_signature(preview)
        same_as_shown = (self.confirmation_id is not None and signature == self.signature
                         and self.shown_in_turn < turn)
        self.confirmation_id = preview.get("confirmation_id")
        self.total = preview.get("total", 0)
        self.high_value = bool(preview.get("requires_high_value_confirmation"))
        self.signature = signature
        if not same_as_shown:
            self.shown_in_turn = turn
            self.yes_count = 0

    # Count the yeses after the preview. Anything else resets the count.
    def on_user_message(self, text: str, turn: int) -> None:
        if self.confirmation_id and turn > self.shown_in_turn:
            self.yes_count = self.yes_count + 1 if is_affirmative(text) else 0

    # Any cart change needs a fresh preview.
    def on_cart_change(self) -> None:
        self.confirmation_id = None
        self.signature = ""
        self.yes_count = 0

    # Returns (allowed, reason_if_blocked, arguments_to_send_to_the_server).
    def check_place(self, args: dict, turn: int, last_user_text: str) -> tuple[bool, str, dict]:
        if not self.confirmation_id:
            return False, "No preview has been shown. Call preview_order and show it to the user first.", args
        if turn <= self.shown_in_turn:
            return False, ("The user has not seen the preview yet. Show the items, total and ETA and ask "
                           "them to confirm. Do not call place_order in the same turn as preview_order."), args
        if args.get("confirmation_id") != self.confirmation_id:
            return False, "Use the confirmation_id from the latest preview_order.", args
        if not is_affirmative(last_user_text):
            return False, "The user has not said yes. Ask them to confirm the order.", args
        if self.high_value and self.yes_count < 2:
            return False, (f"The total is ₹{self.total}, above ₹2,000. Ask the user to confirm this amount a "
                           f"second time before placing the order."), args
        return True, "", {"confirmation_id": self.confirmation_id, "acknowledge_high_value": self.high_value}
