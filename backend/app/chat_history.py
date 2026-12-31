# Chat history: Genie conversations saved in Postgres, so they survive a restart.
# Only the conversation's owner can load it. Failed turns are saved as 'error' rows (honest state).

from uuid import UUID

from app import database

MODEL_ROLES = ("user", "assistant", "tool")  # the rows the model sees again when a chat resumes


# Remember a new conversation and who owns it.
async def create_conversation(conversation_id: str, user_id: UUID) -> None:
    await database.pool().execute(
        "INSERT INTO conversations (id, user_id) VALUES ($1, $2)", conversation_id, user_id)


# The saved messages, oldest first, or None if the chat doesn't exist, belongs to someone else, or has ended.
async def load_conversation(conversation_id: str, user_id: UUID) -> list[dict] | None:
    pool = database.pool()
    found = await pool.fetchval(
        "SELECT 1 FROM conversations WHERE id = $1 AND user_id = $2 AND ended_at IS NULL AND deleted_at IS NULL",
        conversation_id, user_id,
    )
    if not found:
        return None
    rows = await pool.fetch(
        "SELECT content FROM chat_messages WHERE conversation_id = $1 AND role = ANY($2::text[]) ORDER BY id",
        conversation_id, list(MODEL_ROLES),
    )
    return [row["content"] for row in rows]


# Save the messages one turn added, in order, in one transaction.
async def save_messages(conversation_id: str, messages: list[dict]) -> None:
    if not messages:
        return
    async with database.transaction() as conn:
        await conn.executemany(
            "INSERT INTO chat_messages (conversation_id, role, content) VALUES ($1, $2, $3)",
            [(conversation_id, m["role"], m) for m in messages],
        )
        await conn.execute("UPDATE conversations SET updated_at = now() WHERE id = $1", conversation_id)


# Record a failed turn, so the history shows what really happened.
async def save_error(conversation_id: str, code: str, message: str) -> None:
    await database.pool().execute(
        "INSERT INTO chat_messages (conversation_id, role, content) VALUES ($1, 'error', $2)",
        conversation_id, {"code": code, "message": message},
    )


# The user ended the chat. It can't be resumed after this.
async def end_conversation(conversation_id: str, user_id: UUID) -> bool:
    done = await database.pool().fetchval(
        """UPDATE conversations SET ended_at = now()
           WHERE id = $1 AND user_id = $2 AND ended_at IS NULL RETURNING 1""",
        conversation_id, user_id,
    )
    return bool(done)


# The user deleted the chat: hide it now; retention.py erases it later.
async def delete_conversation(conversation_id: str, user_id: UUID) -> bool:
    done = await database.pool().fetchval(
        """UPDATE conversations SET deleted_at = now(), ended_at = COALESCE(ended_at, now())
           WHERE id = $1 AND user_id = $2 AND deleted_at IS NULL RETURNING 1""", conversation_id, user_id)
    return bool(done)


# ---------- reading chats back for the web app ----------

TITLE_LENGTH = 60


# This user's chats, newest first: the first message as a title, how many messages they sent, ended or not.
async def list_conversations(user_id: UUID, limit: int = 30) -> list[dict]:
    rows = await database.pool().fetch(
        """SELECT c.id, c.created_at, c.updated_at, c.ended_at IS NOT NULL AS ended,
                  first.content ->> 'content' AS first_message,
                  (SELECT count(*) FROM chat_messages m
                    WHERE m.conversation_id = c.id AND m.role = 'user') AS messages
           FROM conversations c
           LEFT JOIN LATERAL (
               SELECT content FROM chat_messages m
               WHERE m.conversation_id = c.id AND m.role = 'user' ORDER BY m.id LIMIT 1
           ) first ON true
           WHERE c.user_id = $1 AND c.deleted_at IS NULL
           ORDER BY c.updated_at DESC
           LIMIT $2""",
        user_id, limit,
    )
    return [{"id": r["id"], "title": clip_title(r["first_message"]), "created_at": r["created_at"],
             "updated_at": r["updated_at"], "ended": r["ended"], "messages": r["messages"]} for r in rows]


# "a very long first message ..." -> at most 60 characters on one line.
def clip_title(text: str | None) -> str:
    one_line = " ".join((text or "").split())
    if not one_line:
        return "New chat"
    return one_line if len(one_line) <= TITLE_LENGTH else one_line[: TITLE_LENGTH - 1].rstrip() + "…"


# One saved message as the web app shows it, or None for rows people don't see (tool calls and results).
def display_message(role: str, content: dict, at) -> dict | None:
    if role == "user":
        return {"role": "user", "text": str(content.get("content") or ""), "at": at}
    if role == "assistant" and content.get("content"):
        return {"role": "genie", "text": str(content["content"]), "at": at}
    if role == "error":
        return {"role": "error", "text": str(content.get("message") or "This turn failed."), "at": at}
    return None


# A chat's messages for display, oldest first. None if it doesn't exist or belongs to someone else.
async def conversation_messages(conversation_id: str, user_id: UUID) -> dict | None:
    pool = database.pool()
    convo = await pool.fetchrow(
        "SELECT ended_at IS NOT NULL AS ended FROM conversations "
        "WHERE id = $1 AND user_id = $2 AND deleted_at IS NULL",
        conversation_id, user_id,
    )
    if convo is None:
        return None
    rows = await pool.fetch(
        "SELECT role, content, created_at FROM chat_messages WHERE conversation_id = $1 ORDER BY id",
        conversation_id,
    )
    messages = [m for r in rows if (m := display_message(r["role"], r["content"], r["created_at"])) is not None]
    return {"id": conversation_id, "ended": convo["ended"], "messages": messages}
