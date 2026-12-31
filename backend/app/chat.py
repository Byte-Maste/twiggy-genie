# Chat: POST /api/chat talks to Genie through the agent worker pool.
# It streams events (tool calls, cart, preview, reply) over SSE by default; ?stream=false returns plain JSON.
# GET /api/chat lists the user's saved chats and GET /api/chat/{id}/messages reads one back (chat_history.py).

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from app import chat_history, rate_limit
from app.agent_worker import DONE, ERROR, AgentPool
from app.auth import CurrentUser, bearer_token, current_user, require_verified_email
from app.config import settings
from app.errors import AppError, not_found
from app.schemas import ConversationOut, ConversationSummary

router = APIRouter(prefix="/chat", tags=["agent"])


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=40)


# The worker pool that main.py created.
def get_pool(request: Request) -> AgentPool:
    return request.app.state.agent_pool


# Each message costs AI quota that everybody shares, so every user has a limit per minute and per day.
def check_chat_limits(user: CurrentUser) -> None:
    rate_limit.check(f"chat:{user.id}", settings().chat_messages_per_minute)
    rate_limit.check(f"chat-day:{user.id}", settings().chat_messages_per_day, window_seconds=24 * 3600)


# POST /api/chat
@router.post("")
async def chat_route(body: ChatIn, request: Request, stream: bool = True,
                     user: CurrentUser = Depends(current_user)):
    await require_verified_email(user.id)
    check_chat_limits(user)
    pool = get_pool(request)
    # Genie calls /mcp as this same user, with the token this request came with.
    convo = await pool.conversation(user.id, bearer_token(request), body.conversation_id)
    events = pool.submit(convo, body.message)

    # JSON mode (used by evals and tests): wait for the final event.
    if not stream:
        while True:
            event = await events.get()
            if event["type"] == DONE:
                return {k: v for k, v in event.items() if k != "type"}
            if event["type"] == ERROR:
                raise AppError(event["code"], event["message"], 503 if event["code"] == "AGENT_BUSY" else 502)

    # Streaming mode (used by the web UI): send every event as it happens.
    async def stream_events():
        yield {"event": "conversation", "data": json.dumps({"conversation_id": convo.id})}
        while True:
            event = await events.get()
            yield {"event": event["type"], "data": json.dumps(event, default=str)}
            if event["type"] in (DONE, ERROR):
                return

    return EventSourceResponse(stream_events())


# GET /api/chat: this user's saved chats, newest first.
@router.get("", response_model=list[ConversationSummary])
async def list_chats_route(user: CurrentUser = Depends(current_user)) -> list[ConversationSummary]:
    return [ConversationSummary(**c) for c in await chat_history.list_conversations(user.id)]


# GET /api/chat/{conversation_id}/messages: one saved chat, to show it again. Someone else's chat = not found.
@router.get("/{conversation_id}/messages", response_model=ConversationOut)
async def chat_messages_route(conversation_id: str, request: Request,
                              user: CurrentUser = Depends(current_user)) -> ConversationOut:
    # Read this first: if the turn ends in between, the message shows twice for a moment instead of not at all.
    pending = get_pool(request).pending_message(conversation_id)
    convo = await chat_history.conversation_messages(conversation_id[:40], user.id)
    if convo is None:
        raise not_found("Conversation")
    if pending is not None:  # not saved yet, but the user did send it
        convo["messages"].append({"role": "user", "text": pending, "at": datetime.now(timezone.utc)})
    return ConversationOut(**convo, busy=pending is not None)


# DELETE /api/chat/{conversation_id}/messages: delete the chat. It disappears now and is erased after RETENTION_DAYS.
@router.delete("/{conversation_id}/messages", status_code=204)
async def delete_chat_route(conversation_id: str, request: Request,
                            user: CurrentUser = Depends(current_user)) -> None:
    await get_pool(request).delete(user.id, conversation_id)


# DELETE /api/chat/{conversation_id}: end the chat for good.
@router.delete("/{conversation_id}", status_code=204)
async def end_chat_route(conversation_id: str, request: Request, user: CurrentUser = Depends(current_user)) -> None:
    await get_pool(request).end(user.id, conversation_id)
