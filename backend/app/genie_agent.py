# Genie agent: the agent loop. Fully async. It uses the same MCP tools as any outside client, over HTTP.
#
# One GenieSession per conversation. It holds one TwiggyMCPClient (mcp_client.py) that connects when
# the session starts and disconnects only when the session (the agent) stops.
# Each turn:  1. rebuild the system prompt (profile + live cart + an "ask first" note if the request is vague)
#             2. let the model call tools, up to MAX_STEPS rounds
#             3. check every place_order with the order guard
#             4. return the reply plus a trace of every tool call

import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field

from app.allergens import avoided_in_chat
from app.ask_or_act import asks_for_cart_change, clarification_note, is_off_topic
from app.genie_prompt import compact, model_view, system_prompt
from app.language import ENGLISH, reply_language
from app.llm_client import LLM
from app.logging_config import clip
from app.mcp_client import TwiggyMCPClient
from app.order_guard import OrderGate

log = logging.getLogger("twiggy.genie")

# Safety limit: the most model rounds for ONE user message
MAX_STEPS = 8
MAX_HISTORY_MESSAGES = 24
CART_CHANGING_TOOLS = {"add_to_cart", "update_cart_item"}
RESULT_CARD_TOOLS = {"search_restaurants", "get_menu"}   # their results are shown as cards in the web app
SUGGESTIONS_REFRESH_SECONDS = 600  # time-of-day and weather ideas are reloaded at most every 10 minutes

# Words small models wrongly put in name/dish fields, and the real cuisines
GENERIC_WORDS = {"spicy", "very spicy", "hot", "mild", "light", "food", "something", "anything", "veg",
                 "vegetarian", "jain", "lunch", "dinner", "breakfast", "meal", "nice", "good", "tasty", "cheap",
                 "teekha", "tikha", "teekhi", "mirchi", "kuch", "khana", "accha", "halka"}
# "Spicy" in English and Hinglish (teekha / tikha / mirchi)
SPICY_WORDS = ("spicy", "teekha", "tikha", "teekhi", "mirchi")
# "not too spicy", "I don't want spicy food", "kam teekha", "teekha nahi" (only small words may come in between, so
# "no onion, spicy noodles" still means spicy)
_SPICY = "(?:" + "|".join(SPICY_WORDS) + ")"
NOT_SPICY = re.compile(
    r"\b(?:not|no|non|don'?t|without|less|nothing|never|avoid|isn'?t|kam|bina)[\s-]+"
    r"(?:(?:too|very|so|that|want|like|eat|have|make|it|be|any|anything|something|much|overly|a|zyada|bahut)\s+)*"
    rf"{_SPICY}\b|\b{_SPICY}\s+(?:nahi|nahin|mat|na)\b", re.IGNORECASE)
SPICE_PHRASE_WORDS = {*SPICY_WORDS, "something", "anything", "very", "too", "not", "less", "kam", "bahut", "zyada"}
# Tools that take avoid_allergens: what the user asked to avoid in the chat is added in code, not left to the model
AVOID_TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "preview_order"}
SEARCH_FIELDS = {"query", "cuisine", "veg_only", "max_price", "min_rating", "max_eta_minutes", "open_now",
                 "dish_query", "min_spice", "max_spice", "avoid_allergens", "limit"}
CUISINES = {"south indian", "north indian", "chinese", "biryani", "street food", "healthy", "desserts", "seafood"}

# Real words have letters (in any language); a fragment like "]}" or '{"a": 1}' barely has any.
def is_readable(reply: str) -> bool:
    return sum(ch.isalpha() for ch in reply) >= 2

# Phrases that say an order already exists ("your order is confirmed", "I've placed the order").
CLAIMS_ORDER_PLACED = re.compile(
    r"\border\b[^.?!\n]{0,40}\b(is|has been|was)\s+(confirmed|placed)\b|\b(i'?ve|i have)\s+placed\b|"
    r"\border (confirmed|placed)\b", re.IGNORECASE)


# One tool call, for the visible trace.
@dataclass
class TraceStep:
    tool: str
    args: dict
    ok: bool
    summary: str
    latency_ms: int


# Everything one turn produced.
@dataclass
class TurnResult:
    reply: str
    trace: list[TraceStep] = field(default_factory=list)
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_s: float = 0.0
    asked_question: bool = False

    # As a plain dict, for JSON responses.
    def to_dict(self) -> dict:
        return asdict(self)


# Small models misuse search fields ('spicy' as a dish name, invented cuisines, made-up fields).
# Fix the obvious cases in code before calling the tool.
def normalize_search_args(args: dict, user_text: str) -> dict:
    args = {k: v for k, v in args.items() if v not in (None, "")}

    # A made-up field like restaurant_id is treated as the restaurant name to look for.
    for stray in ("restaurant_id", "restaurant_name", "restaurant", "name"):
        if stray in args:
            args.setdefault("query", args.pop(stray))
    args = {k: v for k, v in args.items() if k in SEARCH_FIELDS}
    text = user_text.lower().replace("\u2019", "'")

    # 'spicy' or 'mild' in a text field becomes a spice filter.
    for key in ("dish_query", "query"):
        value = str(args.get(key, "")).strip().lower()
        rest = " ".join(w for w in value.split() if w not in SPICE_PHRASE_WORDS)
        if value and (value in GENERIC_WORDS or rest != value):
            args.pop(key)
            if rest and rest not in GENERIC_WORDS:
                args[key] = rest  # "spicy chicken" still looks for chicken
            if any(w in value for w in SPICY_WORDS) or value == "hot":
                args.setdefault("min_spice", 4)
            if value in ("mild", "light"):
                args.setdefault("max_spice", 2)

    # Only keep a cuisine the user actually said.
    cuisine = str(args.get("cuisine", "")).lower()
    if cuisine and (cuisine not in CUISINES or not any(w in text for w in cuisine.split())):
        args.pop("cuisine")
    if NOT_SPICY.search(text):
        args.pop("min_spice", None)
        args.setdefault("max_spice", 2)
    elif any(w in text for w in SPICY_WORDS):
        args.setdefault("min_spice", 4)

    args["limit"] = min(int(args.get("limit") or 5), 5)  # keep the model's context small
    return args


# " (contains dairy, tree nut)", so the user can see the allergens before saying yes.
def contains(item: dict) -> str:
    names = ", ".join(item.get("allergens") or []).replace("_", " ")
    return f" (contains {names})" if names else ""


# The preview, written by code, so the user always sees exactly what will be ordered.
def format_preview(p: dict) -> str:
    lines = [f"Order preview from {p['restaurant_name']}:"]
    lines += [f"  {i['qty']} x {i['name']}  ₹{i['line_total']}{contains(i)}" for i in p["items"]]
    lines.append(f"  Total ₹{p['total']} · arrives in about {p['eta_minutes']} min · to {p['address']}")
    if p.get("requires_high_value_confirmation"):
        lines.append("  This is above ₹2,000, so I'll ask you to confirm twice.")
    if p.get("over_budget"):
        lines.append("  Note: this is above your usual budget.")
    lines.append("Shall I place the order? (yes / no)")
    return "\n".join(lines)


# Turn an MCP tool into the function-calling format the model expects.
def to_openai_tool(tool) -> dict:
    return {"type": "function", "function": {
        "name": tool.name, "description": tool.description or "",
        "parameters": tool.input_schema or {"type": "object", "properties": {}},
    }}


# A one-line summary of a tool result for the trace.
def summarize_result(name: str, data, ok: bool) -> str:
    if not ok:
        return str(data)[:200]
    if not isinstance(data, dict):
        return str(data)[:120]
    if name == "search_restaurants":
        return f"{len(data.get('restaurants', []))} restaurants"
    if name in ("add_to_cart", "update_cart_item", "view_cart"):
        return f"{len(data.get('items', []))} item(s), total ₹{data.get('total')}"
    if name == "preview_order":
        return f"total ₹{data.get('total')}, ETA {data.get('eta_minutes')} min"
    if name in ("place_order", "cancel_order", "track_order"):
        return f"order {str(data.get('order_id'))[:8]} {data.get('status')}"
    if name == "get_menu":
        return f"{len(data.get('dishes', []))} dishes"
    return "ok"


# The tool arguments the model sent, as a dict (bad JSON becomes {}).
def parse_arguments(tool_call) -> dict:
    try:
        args = json.loads(tool_call.function.arguments or "{}")
    except json.JSONDecodeError:
        return {}
    return args if isinstance(args, dict) else {}


class GenieSession:
    # One conversation's state: its MCP connection, the model, the history and the order guard.
    def __init__(self, mcp_token: str, mcp_url: str | None = None, llm=None):
        self.mcp = TwiggyMCPClient(mcp_token, mcp_url)
        self.llm = llm or LLM()
        self.history: list[dict] = []
        self.gate = OrderGate()
        self.turn_no = 0
        self.tools: list[dict] = []
        self.tool_names: set[str] = set()
        self.tool_params: dict[str, set[str]] = {}
        self.profile: dict = {}
        self.last_preview: dict | None = None
        self.usual: list[dict] = []          # the user's usual dishes (preference memory)
        self.refresh_usual = True            # load them on the first turn and after each new order
        self.moment: dict | None = None      # time-of-day and weather ideas (get_suggestions)
        self.moment_loaded_at = 0.0          # time.monotonic() of the last load
        self.language = ENGLISH              # reply language, decided in code (language.py)
        self.who = "user=- convo=-"  # set by the agent worker, so log lines say whose chat this is
        self.cart: dict = {}
        self.avoid: list[str] = []           # allergens the user asked to avoid in this chat ("no dairy")
        self.order_state: str | dict | None = None  # this turn's place_order: None, "unknown" (sent) or the order

    # Open the MCP connection once for the whole conversation, and load the user's profile.
    async def start(self) -> None:
        await self.mcp.connect()
        self.tools = [to_openai_tool(t) for t in self.mcp.tools]
        self.tool_names = {t.name for t in self.mcp.tools}
        self.tool_params = {t.name: set((t.input_schema or {}).get("properties", {})) for t in self.mcp.tools}
        try:
            await self.load_profile()
        except Exception:
            await self.mcp.close()
            raise

    # Load the profile. Runs every turn, because the user may have changed their diet or allergies since the last one.
    async def load_profile(self) -> None:
        ok, profile = await self.mcp.call("get_profile", {})
        if not ok:
            raise RuntimeError(f"Could not load profile: {profile}")
        if self.profile and profile != self.profile:
            self.refresh_usual, self.moment = True, None  # what's allowed may have changed too
        self.profile = profile

    # The agent is stopping: only now does the MCP client disconnect.
    async def stop(self) -> None:
        await self.mcp.close()

    # async with GenieSession(...) starts the session...
    async def __aenter__(self) -> "GenieSession":
        await self.start()
        return self

    # ...and stops it at the end.
    async def __aexit__(self, *exc) -> None:
        await self.stop()

    # The recent history, cut at a user message so tool calls and their results stay together.
    def recent_history(self) -> list[dict]:
        if len(self.history) <= MAX_HISTORY_MESSAGES:
            return self.history
        tail = self.history[-MAX_HISTORY_MESSAGES:]
        while tail and tail[0]["role"] != "user":
            tail = tail[1:]
        if not tail:  # one long turn filled the window: send that whole turn, never an empty history
            last_user = max(i for i, m in enumerate(self.history) if m["role"] == "user")
            tail = self.history[last_user:]
        return tail

    # Run one tool call the model asked for. place_order goes through the order guard first.
    async def run_tool(self, tool_call, user_text: str) -> tuple[bool, object, dict]:
        name, args = tool_call.function.name, parse_arguments(tool_call)

        if name == "place_order":
            allowed, reason, args = self.gate.check_place(args, self.turn_no, user_text)
            if not allowed:
                log.warning("%s GUARD blocked place_order: %s", self.who, reason)
                return False, f"GATE_BLOCKED: {reason}", args
            return (*await self.place_order(args), args)

        # The cart only changes when the user asked for it in this message (not on "rating above 4").
        if name in CART_CHANGING_TOOLS and not asks_for_cart_change(user_text):
            log.warning("%s GUARD blocked %s: the user didn't ask to change the cart", self.who, name)
            return False, ("GATE_BLOCKED: the user did not ask to add or change anything in this message. Do not "
                           "change the cart. Show the matching options and ask which one they want."), args

        if name not in self.tool_names:
            log.warning("%s model asked for an unknown tool: %s", self.who, name)
            return False, f"UNKNOWN_TOOL: {name}", args

        if name == "search_restaurants":
            cleaned = normalize_search_args(args, user_text)
            if {k: v for k, v in cleaned.items() if k != "limit"} != {k: v for k, v in args.items() if k != "limit"}:
                log.info("%s cleaned search args %s -> %s", self.who, clip(args), clip(cleaned))
            args = cleaned
        if name in AVOID_TOOLS and self.avoid:
            asked = args.get("avoid_allergens")
            args = {**args, "avoid_allergens": sorted({*self.avoid, *(asked if isinstance(asked, list) else [])})}
        args = self.keep_known_arguments(name, args)
        return (*await self.mcp.call(name, args), args)

    # Place the order (the guard already said yes). Until the server answers we can't know if it went through.
    async def place_order(self, args: dict) -> tuple[bool, object]:
        self.order_state = "unknown"
        # The server accepts the second yes only after asking for it. The guard has counted two real yeses by now,
        # so let the server ask, then acknowledge.
        ok, data = await self.mcp.call("place_order", {**args, "acknowledge_high_value": False})
        if not ok and args["acknowledge_high_value"] and "HIGH_VALUE_CONFIRMATION_REQUIRED" in str(data):
            ok, data = await self.mcp.call("place_order", args)
        self.order_state = data if ok else None
        return ok, data

    # If this turn failed after place_order: what really happened, so the user doesn't order twice. Else None.
    def order_note(self) -> str | None:
        if self.order_state is None:
            return None
        if self.order_state == "unknown":
            return ("I sent your order but didn't hear back, so it may have been placed. Please check Your orders "
                    "before trying again.")
        o = self.order_state
        return (f"Your order from {o['restaurant_name']} is placed: ₹{o['total']}, arriving in about "
                f"{o['eta_minutes']} min. You can follow it in Your orders.")

    # Small models invent arguments (e.g. a "cart" list for preview_order, which takes none).
    # Drop anything the tool's schema doesn't declare, instead of failing the call.
    def keep_known_arguments(self, name: str, args: dict) -> dict:
        allowed = set(self.tool_params.get(name, set()))
        dropped = sorted(set(args) - allowed)
        if dropped:
            log.info("%s dropped made-up arguments for %s: %s", self.who, name, dropped)
        return {k: v for k, v in args.items() if k in allowed}

    # Keep the guard and the cart in step with what the tool just did.
    def remember_result(self, name: str, ok: bool, data) -> None:
        if not ok:
            return
        if name == "preview_order":
            self.gate.on_preview(data, self.turn_no)
            self.last_preview = data
        if name in CART_CHANGING_TOOLS:
            self.gate.on_cart_change()
            self.cart = data
        if name == "place_order":
            self.gate.on_cart_change()
            self.refresh_usual = True  # this order may change what "the usual" is

    # Preference memory: fetch the user's usual dishes (first turn, and after every new order).
    async def load_usual(self) -> None:
        if not self.refresh_usual:
            return
        ok, history = await self.mcp.call("get_order_history", {})
        if ok and isinstance(history, dict):
            self.usual = history.get("usual", [])
            self.refresh_usual = False

    # Time and weather: fetch ideas for right now (first turn, then at most every 10 minutes).
    async def load_moment(self) -> None:
        if self.moment is not None and time.monotonic() - self.moment_loaded_at < SUGGESTIONS_REFRESH_SECONDS:
            return
        ok, data = await self.mcp.call("get_suggestions", {})
        if ok and isinstance(data, dict):
            self.moment, self.moment_loaded_at = data, time.monotonic()

    # A reply must be words. Small or busy models sometimes return a fragment like "]}" or nothing useful.
    def ensure_readable_reply(self, reply: str) -> str:
        if is_readable(reply):
            return reply
        log.warning("%s model returned an unreadable reply %r; replaced it", self.who, clip(reply, 40))
        return "Sorry, that came out garbled on my side. Could you say it once more?"

    # Never let the reply claim an order exists when no place_order succeeded in this turn.
    def ensure_honest_reply(self, reply: str, trace: list[TraceStep]) -> str:
        placed = any(step.tool == "place_order" and step.ok for step in trace)
        # Talking about an earlier order ("it was placed at 1:05 pm") is fine when nothing is waiting for a yes.
        looked_up = any(step.tool in ("track_order", "get_order_history") and step.ok for step in trace)
        if looked_up and not self.gate.confirmation_id:
            return reply
        if not placed and CLAIMS_ORDER_PLACED.search(reply):
            log.warning("%s corrected a reply that claimed an order was placed | %s", self.who, clip(reply))
            return reply + "\n\n(To be clear: no order has been placed yet. I'll only place it after you say yes.)"
        return reply

    # The brief says: always show a cart preview before ordering. Guarantee it, whatever the model wrote.
    def ensure_preview_shown(self, reply: str) -> str:
        preview = self.last_preview
        if preview and self.gate.shown_in_turn == self.turn_no and f"₹{preview['total']}" not in reply.replace(",", ""):
            log.info("%s model didn't show the preview; added it in code", self.who)
            return f"{format_preview(preview)}\n{reply}".strip()
        return reply

    # One user message -> one reply. `emit` (optional) gets live events for streaming UIs:
    # tool_call, tool_result, cart, preview.
    async def turn(self, user_text: str, emit: Callable[[dict], Awaitable[None]] | None = None) -> TurnResult:
        # Pass an event on to the caller, if they asked for live events.
        async def send(event: dict) -> None:
            if emit is not None:
                await emit(event)

        started = time.perf_counter()
        self.turn_no += 1
        self.order_state = None
        self.update_avoided(user_text)
        self.gate.on_user_message(user_text, self.turn_no)
        self.language = reply_language(user_text, self.language)
        ok, cart = await self.mcp.call("view_cart", {})
        await self.load_profile()
        await self.load_usual()
        await self.load_moment()
        self.cart = cart if ok and isinstance(cart, dict) else {}
        note = clarification_note(user_text, cart_empty=not self.cart.get("items"), has_history=bool(self.history))
        if is_off_topic(user_text):
            log.info("%s off-topic request: %s", self.who, clip(user_text, 60))
        self.history.append({"role": "user", "content": user_text})
        out = TurnResult(reply="")

        # Chained tool calling: ask the model, run its tools, repeat until it answers in words.
        for _step in range(MAX_STEPS):
            messages = [{"role": "system", "content": system_prompt(self.profile, self.cart, note, self.usual,
                                                                     self.moment, self.language, self.avoid)},
                        *self.recent_history()]
            # Stream the reply text to the UI as it is written.
            try:
                reply = await self.llm.chat(messages, [] if note else self.tools,
                                            on_text=lambda text: send({"type": "token", "text": text}))
            except Exception as e:
                if not isinstance(self.order_state, dict):
                    raise
                # The order went through and only the model's closing words are missing: say so, not "try again".
                log.warning("%s model failed after the order was placed (%s)", self.who, type(e).__name__)
                out.reply = self.order_note()
                break
            out.llm_calls += 1
            out.prompt_tokens += reply.prompt_tokens
            log.debug("%s model call %d: %.1fs, %d+%d tokens, %d tool call(s)", self.who, out.llm_calls,
                      reply.latency_s, reply.prompt_tokens, reply.completion_tokens, len(reply.tool_calls))
            out.completion_tokens += reply.completion_tokens

            if not reply.tool_calls:
                out.reply = reply.content or "Sorry, I couldn't work that out. Could you rephrase?"
                break

            self.history.append({"role": "assistant", "content": reply.content or "",
                                 "tool_calls": [tc.model_dump() for tc in reply.tool_calls]})
            for tool_call in reply.tool_calls:
                await self.handle_tool_call(tool_call, user_text, out, send)
        else:
            # Ran out of steps: the model never gave a final answer.
            log.warning("%s hit the %d-step limit without a final answer", self.who, MAX_STEPS)
            out.reply = "I'm taking too many steps on this. Could you tell me a bit more specifically what you'd like?"

        out.reply = self.ensure_readable_reply(out.reply)
        out.reply = self.ensure_honest_reply(out.reply, out.trace)
        out.reply = self.ensure_preview_shown(out.reply)
        self.history.append({"role": "assistant", "content": out.reply})
        out.asked_question = out.reply.rstrip().endswith("?") and not out.trace
        out.latency_s = time.perf_counter() - started
        return out

    # Work out what to avoid from everything the user said in this chat (so it survives a resume). If it changed, a
    # preview from before no longer counts.
    def update_avoided(self, user_text: str) -> None:
        said = [str(m["content"]) for m in self.history if m["role"] == "user"]
        avoid = avoided_in_chat([*said, user_text])
        if avoid != self.avoid:
            log.info("%s avoiding in this chat: %s", self.who, avoid or "nothing extra")
            self.gate.on_cart_change()
        self.avoid = avoid

    # Run one tool call, record it in the trace and history, and stream the events.
    async def handle_tool_call(self, tool_call, user_text: str, out: TurnResult, send) -> None:
        name = tool_call.function.name
        started = time.perf_counter()
        await send({"type": "tool_call", "tool": name, "args": parse_arguments(tool_call)})

        ok, data, args = await self.run_tool(tool_call, user_text)
        self.remember_result(name, ok, data)

        step = TraceStep(name, args, ok, summarize_result(name, data, ok),
                         int((time.perf_counter() - started) * 1000))
        out.trace.append(step)
        # `args` are the arguments really sent (after the clean-up), which can differ from what the model asked.
        await send({"type": "tool_result", "tool": name, "ok": ok, "summary": step.summary,
                    "latency_ms": step.latency_ms, "args": args})
        if ok and name in RESULT_CARD_TOOLS:
            # The web app shows these as restaurant and menu cards (already filtered for this user by the server).
            await send({"type": "results", "tool": name, "data": data})
        if ok and name in CART_CHANGING_TOOLS:
            await send({"type": "cart", "cart": data})
        if ok and name == "preview_order":
            await send({"type": "preview", "preview": data})
        if ok and name == "place_order":
            await send({"type": "order", "order": data})

        self.history.append({"role": "tool", "tool_call_id": tool_call.id,
                             "content": compact(model_view(name, data)) if ok else str(data)})
