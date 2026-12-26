# LLM client: talks to any OpenAI-compatible chat API. Ollama locally; a cloud model later
# by changing LLM_BASE_URL, LLM_MODEL and LLM_API_KEY in .env (no code change).
# Replies are STREAMED: text is passed on piece by piece as it arrives (on_text), and tool calls,
# which also arrive in pieces, are put back together before they are returned.

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import dataclass, field

from openai import NOT_GIVEN, APIStatusError, AsyncOpenAI, RateLimitError

from app.config import settings

THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)
# Busy or rate-limited: wait and try again. Gemini says how long in its 429 reply ("retryDelay": "17s").
RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 5
MAX_WAIT_SECONDS = 60
RETRY_DELAY = re.compile(r"retryDelay['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s")
log = logging.getLogger("twiggy.llm")
TextCallback = Callable[[str], Awaitable[None]]


# One tool call the model asked for (same fields Genie reads from the OpenAI objects).
@dataclass
class ToolCallFunction:
    name: str = ""
    arguments: str = ""


@dataclass
class ToolCall:
    id: str = ""
    function: ToolCallFunction = field(default_factory=ToolCallFunction)
    # Provider extras that must go back unchanged. Gemini 3 puts a "thought_signature" here and
    # rejects the next request (400) if the tool call comes back without it.
    extra_content: dict | None = None

    # The shape the model expects to see again in the chat history.
    def model_dump(self) -> dict:
        dumped = {"id": self.id, "type": "function",
                  "function": {"name": self.function.name, "arguments": self.function.arguments}}
        if self.extra_content:
            dumped["extra_content"] = self.extra_content
        return dumped


# One answer from the model: text and/or tool calls, plus token counts and time taken.
@dataclass
class LLMReply:
    content: str
    tool_calls: list
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_s: float = 0.0


# The text people may see: <think> blocks removed, and an unfinished "<think>..." held back.
def visible_text(raw: str) -> str:
    text = THINK_BLOCK.sub("", raw)
    open_think = text.find("<think>")
    return text if open_think < 0 else text[:open_think]


# Read a streamed reply: pass new visible text to on_text, and rebuild tool calls from their pieces.
async def collect_stream(stream: AsyncIterable, on_text: TextCallback | None = None) -> LLMReply:
    raw_text = ""
    sent = ""                         # visible text already passed to on_text
    calls: dict[int, ToolCall] = {}   # tool calls by position, filled in piece by piece
    reply = LLMReply(content="", tool_calls=[])

    async for chunk in stream:
        if getattr(chunk, "usage", None):
            reply.prompt_tokens = chunk.usage.prompt_tokens or 0
            reply.completion_tokens = chunk.usage.completion_tokens or 0
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta

        # 1. Text: pass on only the part that is new and visible.
        if getattr(delta, "content", None):
            raw_text += delta.content
            visible = visible_text(raw_text)
            if on_text and visible.startswith(sent) and len(visible) > len(sent):
                await on_text(visible[len(sent):])
                sent = visible

        # 2. Tool calls: the id, name and arguments can each arrive in several pieces.
        for piece in getattr(delta, "tool_calls", None) or []:
            call = calls.setdefault(piece.index or 0, ToolCall())
            if piece.id:
                call.id = piece.id
            if piece.function and piece.function.name:
                call.function.name += piece.function.name
            if piece.function and piece.function.arguments:
                call.function.arguments += piece.function.arguments
            extra = getattr(piece, "extra_content", None) or (getattr(piece, "model_extra", None) or {}).get("extra_content")
            if extra:
                call.extra_content = extra

    reply.content = visible_text(raw_text).strip()
    reply.tool_calls = [calls[i] for i in sorted(calls)]
    for n, call in enumerate(reply.tool_calls):
        call.id = call.id or f"call_{n}"   # some servers leave the id out
    return reply


class LLM:
    # Read the model settings and create one OpenAI-compatible client.
    def __init__(self) -> None:
        s = settings()
        self.model = s.llm_model
        self.is_ollama = "11434" in s.llm_base_url or "ollama" in s.llm_base_url
        # Our own retry loop below waits as long as the provider asks; the SDK's quick retries would only
        # burn the per-minute quota faster, so they are turned off.
        self.client = AsyncOpenAI(base_url=s.llm_base_url, api_key=s.llm_api_key, timeout=180, max_retries=0)

    # Send the conversation and the tools; stream the text to on_text; return the full reply.
    async def chat(self, messages: list[dict], tools: list[dict], on_text: TextCallback | None = None) -> LLMReply:
        # Ollama only: turn off qwen3's "thinking" (too slow for tool loops) and ask for an 8k context.
        extra = {"think": False, "options": {"num_ctx": 8192}} if self.is_ollama else None

        started = time.perf_counter()
        stream = await self.start_stream(messages, tools, extra)
        reply = await collect_stream(stream, on_text)
        reply.latency_s = time.perf_counter() - started
        return reply

    # Open the streamed reply. If the provider is rate-limited or busy (429/5xx), wait and try again:
    # as long as it asks (retryDelay), otherwise 5s, 10s, 20s, 40s. Nothing has been streamed yet, so a retry is safe.
    async def start_stream(self, messages: list[dict], tools: list[dict], extra: dict | None):
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                return await self.client.chat.completions.create(
                    model=self.model, messages=messages,
                    tools=tools or NOT_GIVEN, tool_choice="auto" if tools else NOT_GIVEN,  # no tools = plain answer
                    temperature=0.2, stream=True, stream_options={"include_usage": True}, extra_body=extra,
                )
            except APIStatusError as e:
                if e.status_code not in RETRY_STATUSES or attempt == MAX_ATTEMPTS:
                    raise
                wait = retry_wait(e, attempt)
                log.warning("model %s answered %d (%s); waiting %.0fs before try %d of %d", self.model,
                            e.status_code, "rate limit" if isinstance(e, RateLimitError) else "busy", wait,
                            attempt + 1, MAX_ATTEMPTS)
                await asyncio.sleep(wait)


# How long to wait before the next try: the provider's own retryDelay if it gave one, else doubling from 5s.
def retry_wait(error: Exception, attempt: int) -> float:
    match = RETRY_DELAY.search(str(getattr(error, "body", "")) + str(error))
    asked = float(match.group(1)) + 1 if match else 5 * 2 ** (attempt - 1)
    return min(asked, MAX_WAIT_SECONDS)
