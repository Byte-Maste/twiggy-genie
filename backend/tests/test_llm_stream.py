# Reading a streamed model reply: text pieces, <think> filtering, and tool calls rebuilt from fragments.
# The stream here is a list of fake chunks shaped like the OpenAI client's; no model is called.

import asyncio
from types import SimpleNamespace as NS

from app.llm_client import collect_stream, visible_text


def text_chunk(text):
    return NS(usage=None, choices=[NS(delta=NS(content=text, tool_calls=None))])


def tool_chunk(index, id=None, name=None, arguments=None):
    piece = NS(index=index, id=id, function=NS(name=name, arguments=arguments))
    return NS(usage=None, choices=[NS(delta=NS(content=None, tool_calls=[piece]))])


def usage_chunk(prompt, completion):
    return NS(usage=NS(prompt_tokens=prompt, completion_tokens=completion), choices=[])


async def fake_stream(chunks):
    for chunk in chunks:
        yield chunk


def collect(chunks):
    seen = []

    async def on_text(text):
        seen.append(text)

    reply = asyncio.run(collect_stream(fake_stream(chunks), on_text))
    return reply, seen


def test_text_is_passed_on_piece_by_piece():
    reply, seen = collect([text_chunk("Here is "), text_chunk("your preview."), usage_chunk(120, 7)])
    assert seen == ["Here is ", "your preview."]
    assert reply.content == "Here is your preview." and reply.tool_calls == []
    assert (reply.prompt_tokens, reply.completion_tokens) == (120, 7)


def test_think_blocks_never_reach_the_user():
    reply, seen = collect([text_chunk("<think>user wants"), text_chunk(" dosa</think>"), text_chunk("Sure!")])
    assert "".join(seen) == "Sure!" and reply.content == "Sure!"
    assert visible_text("Hi <think>half") == "Hi "  # an unfinished block is held back


def test_tool_calls_are_rebuilt_from_fragments():
    reply, seen = collect([
        tool_chunk(0, id="call_a", name="search_", arguments='{"max_'),
        tool_chunk(0, name="restaurants", arguments='price": 300}'),
        tool_chunk(1, name="view_cart", arguments="{}"),       # no id from the server
    ])
    assert seen == []
    first, second = reply.tool_calls
    assert (first.id, first.function.name, first.function.arguments) == \
        ("call_a", "search_restaurants", '{"max_price": 300}')
    assert second.function.name == "view_cart" and second.id == "call_1"
    assert first.model_dump()["function"]["name"] == "search_restaurants"


def test_provider_extras_on_tool_calls_are_kept():
    # Gemini 3 sends a thought_signature with each tool call and requires it back in the next request.
    signature = {"google": {"thought_signature": "abc123"}}
    piece = NS(index=0, id="call_g", function=NS(name="view_cart", arguments="{}"), extra_content=signature)
    chunk = NS(usage=None, choices=[NS(delta=NS(content=None, tool_calls=[piece]))])
    reply, _ = collect([chunk])
    assert reply.tool_calls[0].model_dump()["extra_content"] == signature
    plain, _ = collect([tool_chunk(0, id="call_o", name="view_cart", arguments="{}")])
    assert "extra_content" not in plain.tool_calls[0].model_dump()  # other providers: unchanged shape
