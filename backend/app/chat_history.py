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
        "SELECT 1 FROM conversations WHERE id = $1 AND user_id = $2 AND ended_at IS NULL",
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
