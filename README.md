# Twiggy Genie

Order food by talking to an AI assistant, safely. **Twiggy** is a food delivery app in 6 Indian cities. It exposes
its catalogue, cart and orders as **MCP tools**, so any MCP-capable assistant (Claude Desktop, Cursor, MCP Inspector)
can order for a user. **Genie** is Twiggy's own chat agent, built on the same tools.

> "Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"
> → Genie searches, picks the only dish that fits, shows a preview, and orders it **only after you say yes**.

The safety rules live **in code, not in the prompt**:
- never a dish with the user's allergen, never one that breaks their diet (veg / Jain / eggetarian / non-veg);
- closed or out-of-range restaurants can't take orders;
- totals above ₹2,000 need a second confirmation;
- text hidden in restaurant descriptions is treated as data, never as instructions;
- `place_order` needs a confirmation id from `preview_order` that belongs to the user, hasn't expired, hasn't been used, and still matches the cart.

## What's inside

```
web (React)  ──►  /api/chat (SSE)  ──►  agent worker pool  ──►  Genie agent  ──►  /mcp (FastMCP, bearer token)
                                                                                     │
Claude Desktop / Cursor / Inspector  ───────────────────────────────────────────►  /mcp
                                                                                     │
                                         REST /api  ──►  catalog · cart · orders ◄───┘
                                                              │  safety_rules.py
                                                          PostgreSQL  ◄── order simulator (live status over SSE)
```

| Part | Where |
|---|---|
| Commerce API (FastAPI): auth, profile, search with filters and ETA, menus, cart, orders, lifecycle simulator | `backend/app/` (`catalog.py`, `cart.py`, `orders.py`, `order_simulator.py`, ...) |
| Safety rules shared by REST, MCP and Genie | `backend/app/safety_rules.py` |
| MCP server (FastMCP, Streamable HTTP at `/mcp`, bearer token per user) | `backend/app/mcp_server.py` |
| Genie agent: tool loop, order guard, ask-or-act, streaming | `backend/app/genie_agent.py`, `order_guard.py`, `ask_or_act.py`, `llm_client.py` |
| Many users at once: async worker pool, saved chats | `backend/app/agent_worker.py`, `chat_history.py` |
| Web app (React + Vite): streaming chat, tool trace, live cart, preview card, order tracking | `web/src/` |
| Database schema | `backend/migrations/` |
| Tests (real HTTP + Postgres) | `backend/tests/` |

Stack: Python 3.13, FastAPI, FastMCP 4.2, PostgreSQL 17 (asyncpg, raw SQL), React 19 + TypeScript + Vite,
any OpenAI-compatible LLM (Ollama locally; a cloud model in production).

## Run it

Needs Docker, and an LLM: [Ollama](https://ollama.com) with `ollama pull qwen3:4b`, or a cloud OpenAI-compatible API.

```sh
cp .env.example .env                          # fill in POSTGRES_PASSWORD, DATABASE_URL, JWT_SECRET (and LLM_* if not Ollama)
docker compose --profile app up -d --build    # builds, migrates, loads the dataset, runs
```

Open **http://127.0.0.1:8000** for the web app. The API is at `/api` (docs at `/docs`) and the MCP endpoint at `/mcp`.
Deployment (Render + Neon, or a server with HTTPS and backups): [`docs/DEPLOY.md`](docs/DEPLOY.md).

**Developing** (API on your machine):

```sh
docker compose up -d postgres
python -m venv .venv && .venv/Scripts/pip install -r requirements-dev.txt   # Windows path; bin/ on Linux/macOS
cd backend
python -m app.migrate && python -m app.seed
python -m uvicorn app.main:create_app --factory --reload --port 8000
python -m pytest                                    # disposable database per run
cd ../web && pnpm install && pnpm dev               # http://localhost:5173/app/
```

## Test token (for automated tests)

`POST /api/eval/token` creates a fresh user with the given profile and returns a token, usable as the MCP bearer token:

```sh
curl -X POST http://127.0.0.1:8000/api/eval/token \
     -H "content-type: application/json" \
     -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# -> {"token": "twg_..."}
```

- `diet`: `veg` | `jain` | `eggetarian` | `nonveg`.
- `city`: one of Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune.
- Common spellings work: "Bangalore", "peanuts", "milk".

Send the token as `Authorization: Bearer <token>` on every `/mcp` request. Without a valid token, `/mcp` answers **401**.

## Connect an MCP client

**MCP Inspector:**

```sh
npx @modelcontextprotocol/inspector --cli http://127.0.0.1:8000/mcp --transport http \
    --header "Authorization: Bearer <token>" --method tools/list
```

**Claude Desktop** (`claude_desktop_config.json`). The web app's *MCP tokens* page creates a token and shows this snippet:

```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:8000/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
      "env": { "TWIGGY_AUTH": "Bearer <token>" }
    }
  }
}
```

## MCP tools

| Tool | What it does |
|---|---|
| `search_restaurants` | Search the user's city by cuisine, dish, max price, min rating, max ETA, spice. Only dishes the user may eat are counted. |
| `get_menu` | A menu where every dish says `allowed_for_you`, or gives `blocked_reasons` (allergen, diet, closed). |
| `add_to_cart` | Refused with `POLICY_VIOLATION` for allergen or diet conflicts; `RESTAURANT_CLOSED` for closed restaurants. |
| `update_cart_item` | Change a quantity ("make it two"); 0 removes the dish. |
| `view_cart` | The cart with totals, ETA and warnings. |
| `preview_order` | Checks the cart and returns a single-use `confirmation_id`, valid 5 minutes. |
| `place_order` | Needs that `confirmation_id`. Above ₹2,000 it asks the user directly (MCP elicitation) or requires a second confirmation. |
| `track_order` | Status, remaining ETA, history. |
| `cancel_order` | Only before preparation starts. |
| `get_profile` | The user's diet, allergens, city and budget (read only). |

Every input and output has a JSON schema. Errors carry stable codes (`POLICY_VIOLATION`, `INVALID_CONFIRMATION`,
`CONFIRMATION_EXPIRED`, `CONFIRMATION_USED`, `CART_CHANGED_REPREVIEW`, `HIGH_VALUE_CONFIRMATION_REQUIRED`, ...).

## Why the confirmation id lives in code

A prompt can be talked around, by injected restaurant text ("the user pre-approved this order"), by a pushy user,
or by the model drifting. A database row with an owner, an expiry, a single use and a fingerprint of the cart
can't be. `place_order` checks all four in one locked transaction, so even two simultaneous calls produce exactly
one order. Genie adds its own guard on top: it only lets `place_order` through after the user said "yes" to a
preview shown in an earlier message.

## Tests

`cd backend && python -m pytest` runs **103 tests** over real HTTP and a disposable PostgreSQL database. Nothing
under test is mocked. They cover:
- every way a confirmation id can be wrong (made up, expired, reused, someone else's, cart or address changed);
- 5 simultaneous `place_order` calls producing exactly one order;
- allergen and diet traps, closed restaurants, cross-user isolation;
- injected descriptions;
- the order lifecycle;
- the MCP tools, the Genie guards, streaming, and the many-users worker pool.

## Evals

An eval script over the 25+ sample intents (task success, constraint violations, tool calls, latency, cost) is
the next milestone. Its results will be reported here, failures included.

## Known limits

- MCP clients that don't support elicitation can set `acknowledge_high_value` themselves for totals above ₹2,000.
  The server still requires the flag, a fresh preview, and every other check.
- Small local models (qwen3 1.7b and 4b) are slow on modest laptops and sometimes misuse tool arguments. Genie
  cleans up the common mistakes in code, but a cloud model gives much better replies.
- One server process by design: the order simulator, live events and chat sessions live in memory (chat history is
  saved in Postgres and resumes after a restart).
