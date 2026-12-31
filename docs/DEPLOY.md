# Running and deploying Twiggy

One Docker image runs everything: the API (`/api`), the MCP server (`/mcp`) and the web app (`/app`).
On every start, `deploy/entrypoint.sh`:
1. applies pending migrations (`python -m app.migrate`);
2. loads the dataset (`python -m app.seed`), skipping rows that already exist;
3. starts uvicorn with **one worker** (the order simulator, live events and chat sessions live in that process).

Both setup steps are safe to repeat, so restarting or updating the container never breaks the database.

## Local: the whole app in Docker

Needs Docker Desktop, and Ollama running on your machine (Genie uses it through `host.docker.internal`).

```sh
cp .env.example .env                          # then fill it in; keep it private
docker compose --profile app up -d --build    # build, migrate, seed, run
docker compose ps                             # app should become "healthy"
```

Open http://127.0.0.1:8000. It redirects to the web app at `/app/`. The MCP endpoint is http://127.0.0.1:8000/mcp.

- Logs: `docker compose logs -f app`
- Stop: `docker compose --profile app down`. The database volume stays.
- Another LLM: set `DOCKER_LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY` in `.env`.
- A faster model just for Docker: `DOCKER_LLM_MODEL=qwen3:1.7b docker compose --profile app up -d`.
- Stop any uvicorn you run on your machine first: both use port 8000.

- Emails: they land in Mailpit, a test inbox at http://127.0.0.1:8025. Nothing is delivered to real addresses.

**Developing instead (API on your machine):**
1. `docker compose up -d postgres mailpit`, and the Mailpit lines from `.env.example` in `.env`
2. `.venv\Scripts\python.exe -m pip install -r requirements-dev.txt`
3. From `backend/`, run:
   - `..\.venv\Scripts\python.exe -m app.migrate`
   - `..\.venv\Scripts\python.exe -m app.seed`
   - `..\.venv\Scripts\python.exe -m uvicorn app.main:create_app --factory --reload --port 8000`
4. From `web/`, run `pnpm dev` (http://localhost:5173/app/).

## Render + Neon (the hosting plan)

1. **Neon:** create a database and copy its connection string. It looks like `postgresql://USER:PASS@HOST/DB?sslmode=require`; asyncpg understands `sslmode`.
2. **Render:**
   - Quickest: **New → Blueprint** and pick this repo. `render.yaml` sets up the Docker web service, the health
     check, `EVAL_TOKEN_ENABLED`, and a generated `JWT_SECRET`. You only paste `DATABASE_URL` and the three `LLM_*` values.
   - Or by hand: New **Web Service** from the repo. Runtime: **Docker** (uses this `Dockerfile`).
   - **Free plan is fine:** a free web service sleeps after ~15 minutes without traffic, so the app keeps itself
     awake: `keep_alive.py` calls its own public `/api/health` every 10 minutes (Render provides the URL in
     `RENDER_EXTERNAL_URL`; nothing to set). One service running all month fits Render's 750 free hours.
     Look for `keep-alive on` and `keep-alive ping -> 200` in the logs. A paid `starter` instance never sleeps.
   - Health check path: `/api/health`.
3. **Environment variables:**

| Variable | Value |
|---|---|
| `DATABASE_URL` | the Neon connection string |
| `JWT_SECRET` | `python -c "import secrets;print(secrets.token_hex(32))"` |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | a cloud OpenAI-compatible LLM (Render can't reach your laptop's Ollama) |
| `EVAL_TOKEN_ENABLED` | `true` while the judges test, then `false`: it lets anyone create accounts |
| `CLIENT_IP_HEADER` | `cf-connecting-ip` on Render, so rate limits see the real caller |
| `CHAT_MESSAGES_PER_MINUTE`, `CHAT_MESSAGES_PER_DAY` | optional, chat limits per user (20 and 300) |
| `SIM_SPEED` | e.g. `10` for quick demos |
| `GOOGLE_CLIENT_ID` | optional, for "Continue with Google" (see below) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `EMAIL_FROM` | optional, for emails (see below) |
| `REQUIRE_EMAIL_VERIFICATION` | `true` to refuse chat, orders and MCP tokens until the email is confirmed (default `false`) |
| `RETENTION_DAYS` | when deleted accounts and chats are erased for good (default 30) |

### Google sign-in (optional)

The web app's "Continue with Google" button needs one value, an OAuth **Client ID**. There's no client secret,
because the app only checks who you are; it never calls Google APIs for you.
1. [Google Cloud Console](https://console.cloud.google.com/) → create a project, e.g. "Twiggy Genie".
2. **APIs & Services → OAuth consent screen**: External, app name "Twiggy Genie", your support email. Scopes:
   only the defaults (`openid`, `email`, `profile`). While it's in *Testing*, add the Google accounts that may sign
   in as test users, or publish it.
3. **APIs & Services → Credentials → Create credentials → OAuth client ID → Web application.**
   **Authorized JavaScript origins:**
   - `http://localhost:5173` (`pnpm dev`)
   - `http://localhost:8000` (the built app served by FastAPI)
   - `https://<your-app>.onrender.com`

   No redirect URI is needed: the button uses a popup.
4. Copy the Client ID (`…apps.googleusercontent.com`) into `GOOGLE_CLIENT_ID` in `.env` and on Render. No rebuild:
   the web app reads it from `GET /api/auth/config`.

A new Google user gets one extra step, their food profile (diet, allergens, city). An existing account with the
same email is linked to Google automatically, because Google has verified that email. Linking removes the account's old
password, sessions and MCP tokens if the address was never confirmed, because someone else may have registered it.

### Email (optional): confirm the address, reset the password

On your laptop, Mailpit catches the emails (see above). It delivers nothing, so the live app needs a real provider.
The steps below use Amazon SES; any other SMTP provider works too. Without one the app still runs, but nobody can
reset a forgotten password.
1. In the [SES console](https://console.aws.amazon.com/ses/), pick a region (e.g. Mumbai, `ap-south-1`) and use it for
   every step:
   - **Identities → Create identity → Domain:** enter a domain you own and add the DNS records SES shows. An
     `onrender.com` address can't be used. For a first test, a single verified email address is enough.
   - **Account dashboard → Request production access**, type *Transactional*. Until AWS approves it, SES only sends to
     addresses you verified, at most 200 a day.
   - **SMTP settings → Create SMTP credentials.** These aren't your AWS access keys, and they're shown only once.
2. Set these on the server:

   | Variable | Value |
   |---|---|
   | `SMTP_HOST` | `email-smtp.<region>.amazonaws.com` |
   | `SMTP_PORT` | `2587`. **Render's free plan blocks 25, 465 and 587** (paid plans block only 25) |
   | `SMTP_USERNAME`, `SMTP_PASSWORD` | the SMTP credentials |
   | `EMAIL_FROM` | e.g. `Twiggy Genie <genie@your-domain.example>`, on the verified domain |
3. Links in emails point to `PUBLIC_URL`. On Render you can leave it out; on your own server set it, e.g.
   `https://twiggy.example.com`.
4. Test it: press **Forgot password?** on the sign-in page. The log says `email sent to …` or `email to … FAILED`.
5. Once it works, `REQUIRE_EMAIL_VERIFICATION=true` makes confirming the address a must. Accounts made by
   `/api/eval/token` always count as confirmed.

### Deleting accounts and chats

A user can delete the account on the Profile page: they're signed out everywhere and their MCP tokens stop working at
once. After `RETENTION_DAYS` the account, orders and chats are erased for good; signing in before then restores the
account. A deleted chat disappears at once and is erased after the same time. An hourly job does the erasing.
**Backups keep erased data until they are deleted too:** `BACKUP_KEEP_DAYS` (14) more days for `compose.prod.yaml`, and
the history window of your plan on Neon. After restoring
an older backup, accounts and chats deleted since it was taken are back: delete them again.

Render sets `PORT` itself, and the image listens on it. `SELF_URL` defaults to `http://127.0.0.1:$PORT`.

Test token for the judges:
```sh
curl -X POST https://<your-app>.onrender.com/api/eval/token -H "content-type: application/json" \
     -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

## Your own server: `compose.prod.yaml`

App, PostgreSQL, Caddy (automatic HTTPS) and nightly backups. Needs a Linux box with Docker, and ports 80 and 443 open.

```sh
cp .env.example .env && chmod 600 .env    # set POSTGRES_PASSWORD, JWT_SECRET, LLM_*, SITE_ADDRESS, PUBLIC_URL
docker compose -f compose.prod.yaml up -d --build
docker compose -f compose.prod.yaml ps    # app should become "healthy"
```

- `SITE_ADDRESS` is your domain (DNS must point at the box), or `:80` for plain HTTP.
- Caddy is set to `flush_interval -1`, so streamed chat replies and live order status are never buffered.
- **Update:** `git pull`, then `docker compose -f compose.prod.yaml up -d --build`. Migrations run on start.
- **Backups:** `./backups/twiggy-<time>.dump`, taken when the app first becomes healthy and every 24h after, keeping `BACKUP_KEEP_DAYS` days. Copy them off the box.
- **Restore** (replaces the current data):
  ```sh
  docker compose -f compose.prod.yaml stop app
  docker compose -f compose.prod.yaml exec -T postgres pg_restore -U twiggy -d twiggy --clean --if-exists < backups/twiggy-YYYYMMDD-HHMMSS.dump
  docker compose -f compose.prod.yaml start app
  ```
- **SQL shell:** `docker compose -f compose.prod.yaml exec postgres psql -U twiggy`. Postgres is not published outside the Docker network.
