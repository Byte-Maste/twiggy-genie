# Genie CLI: chat with Genie in the terminal. The server must be running (SELF_URL).
#   python -m app.genie_cli                                          # new eval user, type your messages
#   python -m app.genie_cli --diet veg --allergens peanut --city Bengaluru
#   python -m app.genie_cli --say "biryani for two" --say "yes"       # scripted turns

import argparse
import asyncio
import sys

import httpx

from app.config import settings
from app.genie_agent import GenieSession


# Make a fresh test user with this profile and get its MCP token.
def eval_token(diet: str, allergens: list[str], city: str, budget: int) -> str:
    r = httpx.post(f"{settings().self_url}/api/eval/token", timeout=30,
                   json={"diet": diet, "allergens": allergens, "city": city, "budget": budget})
    r.raise_for_status()
    return r.json()["token"]


# Print the tool trace, then Genie's reply, then the cost of the turn.
def show(result) -> None:
    for s in result.trace:
        mark = "ok " if s.ok else "ERR"
        print(f"   [{mark}] {s.tool}({', '.join(f'{k}={v}' for k, v in s.args.items())}) -> {s.summary} "
              f"[{s.latency_ms} ms]")
    print(f"Genie: {result.reply}")
    print(f"   ({result.llm_calls} LLM call(s), {result.prompt_tokens}+{result.completion_tokens} tokens, "
          f"{result.latency_s:.1f}s)\n")


# Read your messages (or the --say ones) and send them to Genie one by one.
async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--token")
    p.add_argument("--diet", default="veg", choices=["veg", "jain", "eggetarian", "nonveg"])
    p.add_argument("--allergens", nargs="*", default=[])
    p.add_argument("--city", default="Bengaluru")
    p.add_argument("--budget", type=int, default=500)
    p.add_argument("--say", action="append", help="scripted user turn (repeatable)")
    a = p.parse_args()

    token = a.token or eval_token(a.diet, a.allergens, a.city, a.budget)
    async with GenieSession(token) as genie:
        print(f"Profile: {genie.profile['diet']}, allergens={genie.profile['allergens']}, "
              f"{genie.profile['city']}, budget ₹{genie.profile['default_budget']}  (model: {genie.llm.model})\n")
        turns = a.say or []
        while True:
            if turns:
                text = turns.pop(0)
                print(f"You: {text}")
            elif a.say:
                break
            else:
                try:
                    text = input("You: ").strip()
                except EOFError:
                    break
                if text.lower() in {"exit", "quit"}:
                    break
                if not text:
                    continue
            show(await genie.turn(text))


# Windows logs a harmless ConnectionResetError when the MCP connection closes: hide it.
def _quiet_windows_disconnects(loop, context) -> None:
    # Windows' proactor loop logs a harmless ConnectionResetError when the MCP HTTP connection closes.
    if isinstance(context.get("exception"), ConnectionResetError):
        return
    loop.default_exception_handler(context)


# Install that filter, then run the chat.
async def _run() -> None:
    asyncio.get_running_loop().set_exception_handler(_quiet_windows_disconnects)
    await main()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(_run())
