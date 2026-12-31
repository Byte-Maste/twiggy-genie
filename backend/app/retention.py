# Retention: erases deleted accounts and chats for good, RETENTION_DAYS after the user deleted them.
# main.py runs purge() every hour with the same background loop as the order simulator.

import logging

from app import database
from app.config import settings

log = logging.getLogger("twiggy.retention")
PURGE_INTERVAL_SECONDS = 3600.0
BATCH = 100


# One pass: a batch of accounts, a batch of chats, and dead email links. Returns how many accounts and chats went.
# The database clock decides, and SKIP LOCKED leaves a row alone if the user is signing back in right now.
async def purge() -> int:
    days = settings().retention_days
    async with database.transaction() as conn:
        users = [r["id"] for r in await conn.fetch(
            """SELECT id FROM users WHERE deletion_requested_at < now() - make_interval(days => $1)
               ORDER BY deletion_requested_at LIMIT $2 FOR UPDATE SKIP LOCKED""", days, BATCH)]
        # Orders first: they point to the previews, which go together with the user.
        await conn.execute("DELETE FROM orders WHERE user_id = ANY($1::uuid[])", users)
        await conn.execute("DELETE FROM users WHERE id = ANY($1::uuid[])", users)  # everything else cascades
        chats = await conn.fetch(
            """DELETE FROM conversations WHERE id IN (
                   SELECT id FROM conversations WHERE deleted_at < now() - make_interval(days => $1)
                   LIMIT $2 FOR UPDATE SKIP LOCKED) RETURNING id""", days, BATCH)
        await conn.execute("DELETE FROM email_links WHERE expires_at < now() - interval '1 day'")
    if users or chats:
        log.info("erased for good: %d account(s), %d chat(s)", len(users), len(chats))
    return len(users) + len(chats)
