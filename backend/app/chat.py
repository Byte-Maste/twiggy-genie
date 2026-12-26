# Chat: POST /api/chat talks to Genie through the agent worker pool.
# It streams events (tool calls, cart, preview, reply) over SSE by default; ?stream=false returns plain JSON.

import json

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from app.agent_worker import DONE, ERROR, AgentPool
from app.auth import CurrentUser, bearer_token, current_user
from app.errors import AppError

router = APIRouter(prefix="/chat", tags=["agent"])


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=40)


# The worker pool that main.py created.
def get_pool(request: Request) -> AgentPool:
    return request.app.state.agent_pool


# POST /api/chat
@router.post("")
async def chat_route(body: ChatIn, request: Request, stream: bool = True,
                     user: CurrentUser = Depends(current_user)):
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


# DELETE /api/chat/{conversation_id}: end the chat for good.
@router.delete("/{conversation_id}", status_code=204)
async def end_chat_route(conversation_id: str, request: Request, user: CurrentUser = Depends(current_user)) -> None:
    await get_pool(request).end(user.id, conversation_id)
