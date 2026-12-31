# Twiggy Genie: architecture

This file explains how the system is put together and why. For running it, see [README.md](README.md); for
deploying, see [docs/DEPLOY.md](docs/DEPLOY.md).

## 1. The big picture

Three parts, one server process:

1. **Commerce API** (FastAPI + PostgreSQL): restaurants, menus, carts, orders, and a simulator that moves orders
   through their lifecycle.
2. **MCP server** (FastMCP, Streamable HTTP at `/mcp`): the same catalogue, cart and orders as 12 typed tools, with
   a bearer token per user. Any MCP client can order with them.
3. **Genie** (our agent): a chat assistant that uses **the same MCP tools, over HTTP**, like any outside client.

```mermaid
flowchart LR
    subgraph Clients
        W["Web app<br/>React + Vite"]
        C["Claude Desktop / Cursor /<br/>MCP Inspector / judges tests"]
    end
    subgraph Server["One FastAPI process (backend/app)"]
        CHAT["/api/chat<br/>chat.py"] --> POOL["Agent worker pool<br/>agent_worker.py"]
        POOL --> GENIE["Genie agent<br/>genie_agent.py + order_guard.py"]
        GENIE -->|tool calls over HTTP| MCPC["MCP client<br/>mcp_client.py"]
        MCPC --> MCP["/mcp<br/>mcp_server.py"]
        REST["/api/* REST<br/>cart.py, orders.py, catalog.py ..."]
        MCP --> SVC["Services + safety rules<br/>safety_rules.py"]
        REST --> SVC
        SIM["Order simulator<br/>order_simulator.py"]
        EVT["Live order events (SSE)<br/>order_events.py"]
    end
    LLM[("LLM: Gemini / Ollama<br/>OpenAI-compatible")]
    DB[("PostgreSQL<br/>Neon in production")]
    WX[("Open-Meteo weather<br/>no key, cached")]
    W --> CHAT
    W --> REST
    C --> MCP
    GENIE --> LLM
    SVC --> DB
    SVC -->|suggestions.py| WX
    SIM --> DB
    SIM --> EVT
    EVT --> W
```

The key design choice: **Genie is just another MCP client.** It has no back door into the database. Whatever Genie
can do, Claude Desktop can do, and every rule that protects one protects the other.

## 2. Where the safety lives

Every rule is enforced **in code, on the server**, so no prompt, model mistake or injected text can switch it off.
The layers, from strongest to weakest:

| Layer | Where | What it guarantees |
|---|---|---|
| 1. Safety rules | `safety_rules.py`, used by `cart.py` and `orders.py` | Never a dish with the user's allergen or outside their diet (veg / Jain / eggetarian / non-veg); never from a closed or out-of-range restaurant. Checked when adding to the cart, at preview, and again at order time. |
| 2. Confirmation id | `orders.py` + the `order_previews` table | `place_order` needs a single-use id from `preview_order` that belongs to this user, hasn't expired (database clock), hasn't been used, and matches the cart and address. All checked in **one locked transaction**. |
| 3. Structure | the tool set itself | No tool can change the delivery address; open/closed is computed, not text; identity comes only from the token. Injected text has nothing it can act on. |
| 4. Injection filter | `injection_filter.py` | Instruction-like sentences are removed from restaurant descriptions before anyone sees them, and the rest is labelled "untrusted data". |
| 5. Genie's order guard | `order_guard.py` | Genie may only call `place_order` after a preview was shown in an *earlier* turn and the user's latest message is a clear "yes" (twice above ₹2,000). |
| 6. Honesty checks | `genie_agent.py` | The preview is always shown, unreadable replies are replaced, and a reply claiming "order placed" when none was is corrected. |
| 7. The prompt | `genie_prompt.py` | Explains the rules to the model. This is the **last** layer, not the one we rely on. |

### The confirmation id lifecycle

```mermaid
stateDiagram-v2
    [*] --> Issued: preview_order (cart passes every rule)
    Issued --> Used: place_order with this id, same user, same cart, before expiry
    Issued --> Rejected_changed: cart or address changed
    Issued --> Rejected_expired: older than 5 min (database clock)
    Used --> Rejected_used: same id again (also blocked by UNIQUE in the schema)
    Rejected_changed --> [*]: call preview_order again
    Rejected_expired --> [*]: call preview_order again
    Rejected_used --> [*]
    Used --> [*]: order PLACED
```

Two `place_order` calls at the same moment with the same id produce exactly one order. The preview row is locked
`FOR UPDATE`, and `orders.preview_id` is `UNIQUE` as a backstop. A test fires 5 at once.

## 3. One request, end to end

"Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian":

```mermaid
sequenceDiagram
    participant U as User (web)
    participant A as /api/chat + worker pool
    participant G as Genie
    participant L as LLM
    participant M as /mcp tools
    participant D as PostgreSQL
    U->>A: message (SSE stream opens)
    A->>G: run the turn (one turn per chat at a time)
    G->>G: ask-or-act check (has a dish/price/time? -> act)
    G->>L: prompt (rules + profile + cart) + 10 tool schemas
    L-->>G: search_restaurants(min_spice=4, max_price=300, max_eta=30)
    G->>M: tool call (bearer token)
    M->>D: search, only dishes this user may eat
    M-->>G: 1 restaurant, Mysore Masala Dosa ₹272, 27 min
    G->>M: add_to_cart -> preview_order
    M-->>G: confirmation_id (5 min, single use)
    G-->>U: preview card (items, total, ETA) + "Shall I place the order?"
    U->>A: "yes"
    A->>G: next turn
    G->>G: order guard: preview shown earlier? clear "yes"? -> allowed
    G->>M: place_order(confirmation_id)
    M->>D: one transaction: lock, check owner/expiry/use/cart hash, re-check rules, create order
    M-->>G: PLACED
    D-->>U: simulator moves the order; status pushed live over SSE
```

Every event in that flow (tool call, tool result, cart change, preview, text tokens, done) streams to the browser
as it happens, so the user watches the trace and the reply build up.

## 4. Deciding when to ask and when to act

- **Act** when the request has something concrete to work with: a dish, cuisine, restaurant, diet, meal, budget or
  time. `ask_or_act.py` checks this in code against every food word in the dataset. When the search finds dishes
  that fit, Genie picks the best one and shows a preview; the user can still change it there.
- **Ask exactly one question** when there's nothing to act on ("something nice"), or when the request refers to
  something that doesn't exist yet ("make it two" with an empty cart). In that case the model is called with no
  tools at all.
- **Refuse and offer alternatives** when the request is blocked (prawn curry with a shellfish allergy), or say
  plainly that nothing fits when the data has nothing.

## 5. Many users at once

```mermaid
flowchart LR
    R1["user A: /api/chat"] --> Q[("bounded queue")]
    R2["user B: /api/chat"] --> Q
    R3["user C: /api/chat"] --> Q
    Q --> W1[worker 1]
    Q --> W2[worker 2]
    Q --> Wn["worker N = AGENT_WORKERS"]
    W1 --> S1["GenieSession A<br/>own MCP connection"]
    W2 --> S2["GenieSession B<br/>own MCP connection"]
    S1 --> H[("chat_history<br/>Postgres")]
    S2 --> H
```

- **One conversation = one `GenieSession`**, with its own long-lived MCP connection, owned by one user. Another
  user's conversation id gets the same `NOT_FOUND` as a missing one.
- **`AGENT_WORKERS` async workers** take turns from a bounded queue: that caps how many LLM calls run at once. A
  full queue answers `503 AGENT_BUSY`; a second message while a chat is busy answers `409`.
- **Fairness:** each user may keep at most `AGENT_MAX_CONVERSATIONS_PER_USER` chats open; opening another closes
  their oldest idle one.
- **Nothing is lost:** every turn is saved to Postgres. A chat closed for being idle, or lost in a restart, resumes
  from its history. The order guard starts fresh, so a new preview is needed (the safe direction).
- **One server process, on purpose.** The simulator, live events and chat sessions live in memory, so the app
  runs one uvicorn worker. Everything runs on that process's single event loop: no extra threads or loops holding
  connections.

## 6. Background work

| Job | Pattern |
|---|---|
| Order simulator (`order_simulator.py`) | Each tick claims due orders with `FOR UPDATE SKIP LOCKED` (two processes never move the same order), ticks never overlap, shutdown waits for the current tick. Each status change is saved with the time it was *due*, so a server that slept catches up correctly. |
| Agent workers (`agent_worker.py`) | As above, plus an idle reaper that closes quiet chats. |
| Eraser (`retention.py`) | Every hour, claims accounts and chats deleted more than `RETENTION_DAYS` ago with `FOR UPDATE SKIP LOCKED` and erases them, orders included. |
| Emails (`email_sender.py`) | Sent over SMTP in a thread after the request is answered; shutdown waits for the ones being sent. |
| Keep-alive (`keep_alive.py`) | On free hosting plans that sleep when idle, the app calls its own public `/api/health` every 10 minutes. |
| Preference memory (`orders.usual_dishes`) | Not a background job: the usual dishes are computed from past orders when asked, and re-checked against today's rules every time. Genie loads them on a chat's first turn and after each new order. |
| LLM retries (`llm_client.py`) | Rate-limited or overloaded calls wait for as long as the provider asks, then retry (up to 5 tries). |

**Time:** every time-based safety check (confirmation expiry, the simulator clock) uses the **database clock**
(`now()`). An expired confirmation was once accepted in testing because a container's clock drifted from the
database's; using one clock fixed it.

## 7. Data model

```mermaid
erDiagram
    users ||--|| profiles : has
    users ||--o{ sessions : "web logins"
    users ||--o{ api_tokens : "MCP tokens (hashed)"
    users ||--o{ email_links : "one-time links (hashed)"
    users ||--|| carts : owns
    carts ||--o{ cart_items : holds
    users ||--o{ order_previews : "confirmation ids"
    order_previews ||--o| orders : "used by at most one"
    users ||--o{ orders : places
    orders ||--o{ order_events : "status history"
    restaurants ||--o{ dishes : serves
    users ||--o{ conversations : chats
    conversations ||--o{ chat_messages : contains
```

- Raw SQL with asyncpg and ordered migrations (`backend/migrations/`). Money is integer rupees.
- Dataset ids (R001…, D0001…) are kept exactly as given.
- Restaurant descriptions are stored twice: the raw text (for audit) and the cleaned text (what clients see).

## 8. Logging

Everything goes to **stderr** through `logging`, under `twiggy.*` loggers (`logging_config.py`), never `print`.
Each line names the user by a short id:

```
twiggy.mcp     | user=3f2a91c0 tool=add_to_cart FAILED code=POLICY_VIOLATION args={'dish_id': 'D0010'} ms=14
twiggy.chat    | user=3f2a91c0 convo=conv_… reply in 4.7s: 3 model call(s), tools=[search_restaurants, add_to_cart, preview_order]
twiggy.orders  | user=3f2a91c0 ORDER PLACED order=a1b2c3d4 restaurant=R085 total=₹272 items=1
twiggy.genie   | user=3f2a91c0 convo=conv_… GUARD blocked place_order: The user has not said yes…
```

Tokens, passwords, API keys and database addresses are never logged; a test checks this.

## 9. Deployment

- **One Docker image:** Node builds the web app, Python runs everything; the API serves the web app at `/app`.
  On every start the entrypoint migrates and seeds (both safe to repeat), then starts one uvicorn worker.
- **Production:** Render (Docker, free plan with the keep-alive) + Neon PostgreSQL + Gemini
  (`gemini-3.5-flash-lite` through its OpenAI-compatible API). Only `.env` settings differ from local: no code
  changes between Ollama on a laptop and Gemini in production.
- **Self-hosted option:** `compose.prod.yaml` runs app + PostgreSQL + Caddy (HTTPS) + nightly backups.

## 10. Testing and evals

- **273 tests** over real HTTP and a throwaway PostgreSQL database per run; nothing under test is mocked (only
  the LLM is scripted in the agent tests). They cover the safety rules, every way a confirmation id can be wrong,
  concurrent `place_order`, cross-user isolation, the MCP tools, the Genie guards, streaming, the worker pool,
  logging, and the background workers.
- **Evals** (`evals/run_evals.py`) run the 40 sample intents end to end through `/api/chat` and score what really
  happened on the server against the dataset. Latest: 40/40, 0 constraint violations (see the README for the
  audit and caveats).

## 11. Decisions and trade-offs

| Decision | Why | Cost |
|---|---|---|
| Genie talks to its own `/mcp` over HTTP | One set of tools and rules for every client; Genie can't bypass anything | A few milliseconds per tool call |
| Safety in code, prompt last | Models can be talked out of instructions; database rows can't | More code than a prompt |
| One process, in-memory pool | Simple, fast, easy to reason about | Scaling out needs Postgres `LISTEN/NOTIFY` or Redis for events and sessions |
| Raw SQL, no ORM | Locks and transactions (`FOR UPDATE`, `SKIP LOCKED`) are explicit and easy to read | Queries written by hand |
| OpenAI-compatible LLM client | Ollama locally, Gemini in production, others later, with no code change | Provider quirks handled in one place (e.g. Gemini's `thought_signature`) |
| `ENFORCE_HOURS=false` in production | Results don't depend on the time of day; `is_open: false` is still always enforced | Daily opening hours aren't applied (one setting turns them on) |
