# Agent worker: lets many users chat with Genie at the same time, inside the one server process.
#
#   - One Conversation per chat: its own GenieSession with its own long-lived MCP connection.
#     It starts on the first message and stops only when the chat ends (DELETE), goes idle (reaper),
#     is evicted (pool full / user over their cap), or the server shuts down.
#   - AGENT_WORKERS worker tasks take turns from a bounded queue. That number caps how many turns run
#     the LLM at once (a laptop Ollama: 1-2; a cloud LLM: more). A full queue answers AGENT_BUSY (503).
#   - One turn at a time per conversation: a second message while busy is CONVERSATION_BUSY (409).
#   - Conversations belong to one user; another user's id gets NOT_FOUND, like a missing one.
#   - Fairness: each user can keep at most AGENT_MAX_CONVERSATIONS_PER_USER open.
#   - Every turn's messages are saved (chat_history.py), so a dropped conversation resumes from Postgres.
#
# Everything runs on the server's event loop: no extra threads or loops.

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

from app import chat_history
from app.errors import AppError, not_found
from app.genie_agent import GenieSession
from app.logging_config import clip, short_id

log = logging.getLogger("twiggy.chat")

SessionFactory = Callable[[str], GenieSession]
DONE, ERROR = "done", "error"


# One chat: its Genie session, who owns it, and whether a turn is running.
@dataclass
class Conversation:
    id: str
    user_id: UUID
    session: GenieSession
    mcp_token: str = ""        # the token its MCP client uses (a new login brings a new one)
    last_used: float = field(default_factory=time.monotonic)
    started: bool = False      # the session's MCP client is connected
    busy: bool = False         # a turn is queued or running
    pending: str | None = None  # the message being answered (it is saved only when the turn ends)
    saved_count: int = 0       # how many history messages are already in Postgres


# One queued user message, and where to send its events.
@dataclass
class Job:
    convo: Conversation
    text: str
    events: asyncio.Queue


class AgentPool:
    # Settings for the pool, the job queue, and the conversations kept in memory.
    def __init__(self, workers: int, queue_max: int, idle_seconds: float, max_sessions: int,
                 turn_timeout: float, max_per_user: int = 3, session_factory: SessionFactory | None = None):
        self.workers = workers
        self.idle_seconds = idle_seconds
        self.max_sessions = max_sessions
        self.max_per_user = max_per_user
        self.turn_timeout = turn_timeout
        self.session_factory: SessionFactory = session_factory or (lambda token: GenieSession(token))
        self.queue: asyncio.Queue[Job] = asyncio.Queue(maxsize=queue_max)
        self.conversations: dict[str, Conversation] = {}
        self.tasks: list[asyncio.Task] = []
        self.active_turns = 0
        self.peak_turns = 0
        self.completed_turns = 0

    # ---------- start and stop ----------

    # Start the worker tasks and the idle reaper (called when the server starts).
    async def start(self) -> None:
        self.tasks = [asyncio.create_task(self.worker(n), name=f"agent-worker-{n}") for n in range(self.workers)]
        self.tasks.append(asyncio.create_task(self.reaper(), name="agent-reaper"))

    # Server shutdown: stop the workers, then close every agent's MCP client.
    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self.tasks = []
        for convo in list(self.conversations.values()):
            await self.close(convo)

    # Drop a conversation from memory and disconnect its MCP client. The saved history stays in Postgres.
    async def close(self, convo: Conversation) -> None:
        if self.conversations.get(convo.id) is convo:  # never drop a newer one with the same id
            del self.conversations[convo.id]
        if convo.started:
            convo.started = False
            with contextlib.suppress(Exception):
                await convo.session.stop()

    # ---------- finding or creating a conversation ----------

    # The user's conversation: from memory, or resumed from Postgres, or a brand new one.
    async def conversation(self, user_id: UUID, mcp_token: str, conversation_id: str | None) -> Conversation:
        if conversation_id:
            convo = self.conversations.get(conversation_id)
            if convo is not None:
                if convo.user_id != user_id:
                    raise not_found("Conversation")
                if convo.busy or convo.mcp_token == mcp_token:
                    return convo
                # The user signed in again: the old token may be revoked, so reconnect with the new one.
                await self.close(convo)
            return await self.resume(user_id, mcp_token, conversation_id)

        await self.make_room(user_id)
        convo = Conversation(id="conv_" + secrets.token_urlsafe(12), user_id=user_id,
                             session=self.session_factory(mcp_token), mcp_token=mcp_token)
        convo.session.who = f"user={short_id(user_id)} convo={convo.id}"
        await chat_history.create_conversation(convo.id, user_id)
        self.conversations[convo.id] = convo
        log.info("user=%s convo=%s new conversation (open now: %d)", short_id(user_id), convo.id, len(self.conversations))
        return convo

    # Rebuild a conversation that is no longer in memory, from its saved messages.
    # The order guard starts fresh, so a new preview is always needed after a resume (the safe direction).
    async def resume(self, user_id: UUID, mcp_token: str, conversation_id: str) -> Conversation:
        history = await chat_history.load_conversation(conversation_id, user_id)
        if history is None:
            raise not_found("Conversation")
        await self.make_room(user_id)
        # Another request may have resumed it while we waited for the database: use that one. (No await between this
        # check and storing ours below, so there is only ever one.)
        already = self.conversations.get(conversation_id)
        if already is not None:
            return already
        session = self.session_factory(mcp_token)
        session.history = history
        session.turn_no = sum(1 for m in history if m["role"] == "user")
        session.who = f"user={short_id(user_id)} convo={conversation_id}"
        convo = Conversation(id=conversation_id, user_id=user_id, session=session, mcp_token=mcp_token,
                             saved_count=len(history))
        self.conversations[conversation_id] = convo
        log.info("user=%s convo=%s resumed from Postgres (%d saved messages)", short_id(user_id), conversation_id,
                 len(history))
        return convo

    # Make space before opening another conversation: first under the user's own cap, then the global one.
    async def make_room(self, user_id: UUID) -> None:
        mine = [c for c in self.conversations.values() if c.user_id == user_id]
        if len(mine) >= self.max_per_user:
            await self.evict_oldest_idle(mine, "TOO_MANY_CONVERSATIONS",
                                         "You have too many chats open. Finish one first.", 429)
        if len(self.conversations) >= self.max_sessions:
            await self.evict_oldest_idle(list(self.conversations.values()), "AGENT_BUSY",
                                         "Genie is at capacity. Please try again shortly.", 503)

    # Close the least recently used conversation that isn't busy. If all are busy, refuse.
    async def evict_oldest_idle(self, candidates: list[Conversation], code: str, message: str, status: int) -> None:
        idle = [c for c in candidates if not c.busy]
        if not idle:
            log.warning("pool full: refused a new conversation code=%s", code)
            raise AppError(code, message, status)
        oldest = min(idle, key=lambda c: c.last_used)
        log.info("user=%s convo=%s closed to make room (%s)", short_id(oldest.user_id), oldest.id, code)
        await self.close(oldest)

    # The user ended the chat: it can still be read, not continued.
    async def end(self, user_id: UUID, conversation_id: str) -> None:
        await self.finish(user_id, conversation_id, chat_history.end_conversation, "ended")

    # The user deleted the chat: it's gone for them.
    async def delete(self, user_id: UUID, conversation_id: str) -> None:
        await self.finish(user_id, conversation_id, chat_history.delete_conversation, "deleted")

    # The account was deleted: close all of this user's chats that aren't in the middle of a turn. (A running turn
    # can't do anything more: its token no longer works.)
    async def close_user(self, user_id: UUID) -> None:
        for convo in [c for c in self.conversations.values() if c.user_id == user_id and not c.busy]:
            await self.close(convo)

    # Mark the chat in Postgres (ended or deleted) and close it.
    async def finish(self, user_id: UUID, conversation_id: str, mark, what: str) -> None:
        convo = self.conversations.get(conversation_id)
        if convo is not None and convo.user_id != user_id:
            raise not_found("Conversation")
        if convo is not None and convo.busy:
            raise AppError("CONVERSATION_BUSY", "Wait for the current reply before you do that.", 409)
        if not await mark(conversation_id, user_id):
            raise not_found("Conversation")
        if convo is not None:
            await self.close(convo)
        log.info("user=%s convo=%s %s by the user", short_id(user_id), conversation_id, what)

    # ---------- running turns ----------

    # The message Genie is answering right now in this chat, or None.
    def pending_message(self, conversation_id: str) -> str | None:
        convo = self.conversations.get(conversation_id)
        return convo.pending if convo is not None and convo.busy else None

    # Queue one user message. Returns a queue of events that ends with a 'done' or 'error' event.
    def submit(self, convo: Conversation, text: str) -> asyncio.Queue:
        if convo.busy:
            raise AppError("CONVERSATION_BUSY", "Genie is still answering your last message.", 409)
        events: asyncio.Queue = asyncio.Queue()
        try:
            self.queue.put_nowait(Job(convo, text, events))
        except asyncio.QueueFull:
            log.warning("user=%s convo=%s refused: queue full (%d waiting)", short_id(convo.user_id), convo.id,
                        self.queue.qsize())
            raise AppError("AGENT_BUSY", "Genie is busy with other users. Please try again in a moment.", 503) from None
        convo.busy, convo.pending = True, text
        log.info("user=%s convo=%s message: %s", short_id(convo.user_id), convo.id, clip(text))
        convo.last_used = time.monotonic()
        return events

    # One worker: take a job, run the turn, save it, report the result. Never let one failure kill the worker.
    async def worker(self, n: int) -> None:
        while True:
            job = await self.queue.get()
            convo = job.convo
            try:
                result = await self.run_turn(job)
                await job.events.put({"type": DONE, "conversation_id": convo.id, **result.to_dict()})
            except AppError as e:
                await self.report_error(job, e.code, e.message)
            except asyncio.TimeoutError:
                await self.report_error(job, "AGENT_TIMEOUT", "Genie took too long.")
            except Exception as e:
                log.exception("user=%s convo=%s turn crashed in worker %s", short_id(convo.user_id), convo.id, n)
                await self.report_error(job, "AGENT_ERROR", "Something went wrong on our side. Please try again.")
            finally:
                convo.busy, convo.pending = False, None
                convo.last_used = time.monotonic()
                self.queue.task_done()

    # Run one queued message: start the session if needed, run the turn, save its new messages.
    async def run_turn(self, job: Job):
        convo = job.convo
        if convo.id not in self.conversations:  # ended or evicted while it waited in the queue
            raise AppError("CONVERSATION_ENDED", "This conversation has ended. Start a new one.", 410)
        if not convo.started:
            await convo.session.start()   # the MCP client connects once, here
            convo.started = True

        self.active_turns += 1
        self.peak_turns = max(self.peak_turns, self.active_turns)
        try:
            result = await asyncio.wait_for(convo.session.turn(job.text, emit=job.events.put),
                                            timeout=self.turn_timeout)
        finally:
            self.active_turns -= 1
        self.completed_turns += 1

        # Save only the messages this turn added.
        history = convo.session.history
        await chat_history.save_messages(convo.id, history[convo.saved_count:])
        convo.saved_count = len(history)

        failed = [step.tool for step in result.trace if not step.ok]
        log.info("user=%s convo=%s reply in %.1fs: %d model call(s), tools=[%s]%s | %s",
                 short_id(convo.user_id), convo.id, result.latency_s, result.llm_calls,
                 ", ".join(step.tool for step in result.trace),
                 f" FAILED=[{', '.join(failed)}]" if failed else "", clip(result.reply))
        return result

    # Tell the caller, and keep an honest record in the chat history: the user's message, then the error.
    async def report_error(self, job: Job, code: str, message: str) -> None:
        # If the order went through (or may have), say that instead of "try again": nobody should order twice.
        order_note = job.convo.session.order_note()
        if order_note:
            code, message = "ORDER_SENT_REPLY_FAILED", order_note
        log.warning("user=%s convo=%s turn FAILED code=%s | %s", short_id(job.convo.user_id), job.convo.id, code,
                    clip(message))
        with contextlib.suppress(Exception):
            await self.keep_user_message(job.convo)
            await chat_history.save_error(job.convo.id, code, message)
        await job.events.put({"type": ERROR, "code": code, "message": message})

    # A turn failed part-way: keep what the user said, drop the half-finished tool steps (a tool call without its
    # result would make the model reject the next request), and save the user's message before the error.
    async def keep_user_message(self, convo: Conversation) -> None:
        history = convo.session.history
        said = [m for m in history[convo.saved_count:] if m.get("role") == "user"]
        del history[convo.saved_count:]
        history.extend(said)
        await chat_history.save_messages(convo.id, said)
        convo.saved_count = len(history)

    # Every so often, close conversations nobody has used for AGENT_IDLE_SECONDS (they can still resume).
    async def reaper(self) -> None:
        interval = max(1.0, min(30.0, self.idle_seconds / 4))
        while True:
            await asyncio.sleep(interval)
            cutoff = time.monotonic() - self.idle_seconds
            for convo in [c for c in self.conversations.values() if not c.busy and c.last_used < cutoff]:
                log.info("user=%s convo=%s closed after %ds idle (can resume)", short_id(convo.user_id), convo.id,
                         self.idle_seconds)
                await self.close(convo)

    # Numbers for /api/health: workers, open chats, queue length, turns running and done.
    def stats(self) -> dict:
        return {"workers": self.workers, "conversations": len(self.conversations), "queued": self.queue.qsize(),
                "active_turns": self.active_turns, "peak_turns": self.peak_turns,
                "completed_turns": self.completed_turns}
