# Logging: one setup for the whole app. Everything goes to stderr (never stdout, never print),
# in one readable format, under the "twiggy" logger family:
#   twiggy.mcp       every MCP tool call: user, tool, arguments, result or error code, time
#   twiggy.chat      every Genie turn: user, message, tools used, model calls, time, failures
#   twiggy.genie     inside a turn: guard blocks, argument clean-ups, corrected replies
#   twiggy.orders    orders placed and cancelled, rejected confirmation ids
#   twiggy.auth      sign-ups, logins, logouts, eval tokens
#   twiggy.api       REST errors (refusals and bad requests) with their codes
#   twiggy.simulator order status changes
# Never logged: tokens, passwords, API keys, database addresses. Users appear by a short id.

import logging
import sys
from uuid import UUID

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)-16s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


# Send every "twiggy.*" log line to stderr at the given level (LOG_LEVEL in .env, default INFO).
def setup_logging(level: str = "INFO") -> None:
    logger = logging.getLogger("twiggy")
    logger.setLevel(level.upper())
    if not any(getattr(h, "twiggy", False) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter(LOG_FORMAT, DATE_FORMAT))
        handler.twiggy = True  # mark it, so calling setup twice doesn't double every line
        logger.addHandler(handler)
    logger.propagate = False   # don't print each line twice through the root logger


# A user as it appears in the logs: the first 8 characters of their id.
def short_id(user_id: UUID | str | None) -> str:
    return str(user_id)[:8] if user_id else "-"


# "krishna@example.com" -> "k***@example.com"
def mask_email(email: str) -> str:
    name, _, domain = email.partition("@")
    return f"{name[:1]}***@{domain}" if domain else "***"


# Shorten long text (chat messages, arguments) so one log line stays one line.
def clip(text: object, limit: int = 160) -> str:
    flat = str(text).replace("\n", " ").replace("\r", " ")
    return flat if len(flat) <= limit else flat[:limit] + "…"
