# What Genie does when the AI provider says no: a used-up DAILY quota moves to a backup model (or gives a clear
# "try after midnight Pacific" message at once), a per-minute limit is retried briefly, and an unreachable provider
# gives a plain message. The provider is a stand-in (httpx MockTransport) that answers like Gemini does.

import asyncio
import json
from types import SimpleNamespace as NS

import httpx
import pytest
from openai import AsyncOpenAI

from app import llm_client
from app.errors import AppError

DAILY_429 = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "You exceeded your current quota",
                       "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
                           {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "quotaValue": "500"}]},
                                   {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "380s"}]}}
MINUTE_429 = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Too many requests",
                        "details": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"},
                                    {"retryDelay": "7s"}]}}
STREAM = 'data: {"id":"1","object":"chat.completion.chunk","created":0,"model":"m","choices":[{"index":0,' \
         '"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


# An LLM whose provider answers with `answer(model)` -> (status, body). Records which models were asked.
def llm_with(answer, fallbacks=()):
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        asked.append(model)
        status, body = answer(model)
        if status == 200:
            return httpx.Response(200, text=STREAM, headers={"content-type": "text/event-stream"})
        if status == "down":
            raise httpx.ConnectError("no route")
        return httpx.Response(status, json=body)

    llm = object.__new__(llm_client.LLM)
    llm.model, llm.fallbacks, llm.is_ollama = "main", list(fallbacks), False
    llm.client = AsyncOpenAI(base_url="http://provider.test/v1", api_key="x", max_retries=0,
                             http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return llm, asked


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    async def sleep(_seconds):
        return None
    monkeypatch.setattr(llm_client, "asyncio", NS(sleep=sleep))
    llm_client._exhausted_until.clear()
    yield
    llm_client._exhausted_until.clear()


def chat(llm):
    return asyncio.run(llm.chat([{"role": "user", "content": "hi"}], []))


def test_daily_quota_moves_to_the_backup_model():
    llm, asked = llm_with(lambda m: (429, DAILY_429) if m == "main" else (200, None), fallbacks=["backup"])
    assert chat(llm).content == "ok"
    assert asked == ["main", "backup"]          # no waiting or retrying on a daily quota
    asked.clear()
    assert chat(llm).content == "ok" and asked == ["backup"]   # the used-up model is skipped for a while


def test_daily_quota_with_no_backup_says_so_at_once():
    llm, asked = llm_with(lambda m: (429, DAILY_429))
    with pytest.raises(AppError) as e:
        chat(llm)
    assert e.value.code == "LLM_DAILY_LIMIT" and "midnight US Pacific" in e.value.message
    assert asked == ["main"]


def test_per_minute_limit_is_retried_then_succeeds():
    calls = iter([(429, MINUTE_429), (429, MINUTE_429), (200, None)])
    llm, asked = llm_with(lambda m: next(calls))
    assert chat(llm).content == "ok" and asked == ["main"] * 3


def test_per_minute_limit_that_never_clears_says_busy():
    llm, asked = llm_with(lambda m: (429, MINUTE_429))
    with pytest.raises(AppError) as e:
        chat(llm)
    assert e.value.code == "LLM_BUSY" and len(asked) == llm_client.MAX_ATTEMPTS


def test_unreachable_provider_gives_a_plain_message():
    llm, _ = llm_with(lambda m: ("down", None))
    with pytest.raises(AppError) as e:
        chat(llm)
    assert e.value.code == "LLM_UNREACHABLE" and "Error code" not in e.value.message


def test_retry_waits_are_capped():
    error = NS(body=MINUTE_429 | {"error": {"details": [{"retryDelay": "380s"}]}})
    assert llm_client.retry_wait(error, 1) == llm_client.MAX_WAIT_SECONDS
