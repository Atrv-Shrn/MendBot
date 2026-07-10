# MendBot

A self-hosted **GitHub App** that acts as an **autonomous PR-reviewing agent**.
When a pull request opens, MendBot is handed the PR and a toolbox and **decides
its own course of action** — read the diff, pull more file context, roast the
code, push a safe fix, render a verdict — reasoning in a loop rather than
following a fixed pipeline.

Built on a **LangGraph `create_agent`** ReAct loop + **LangChain tools**,
powered by **Ollama Cloud** (`glm-5.2:cloud`).

> **Safety model:** the agent is *free* (it chooses what to do and when); the
> tools are *strict* (every write is guarded). MendBot only ever writes to a PR's
> head branch, only edits files already in the diff, refuses oversized edits, and
> collapses all fixes into one clean commit — dropped entirely if the head moved
> mid-run. No reasoning path can damage a repo.

See [`docs/SPEC.md`](docs/SPEC.md) for the full design.

## Layout

```
app/
  main.py        # FastAPI /webhook + /health, HMAC verify, event rules
  agent.py       # create_agent + system prompt + run_agent(payload)
  tools.py       # 5 @tool funcs + guards (get_pr_diff/get_file/post_review/push_safe_fix/finish)
  run_state.py   # per-run context the tools share
  github_app.py  # GitHub App auth (JWT -> install token) + raw I/O + single-commit push
  llm.py         # ChatOllama bound to Ollama Cloud
  models.py      # Edit / verdict types
  config.py      # env config (pydantic-settings)
scripts/
  probe_toolcalling.py   # gating check: does the model emit tool calls?
  verify_agent_live.py   # run a live review against a real PR (no webhook)
  send_test_webhook.py   # send a signed synthetic webhook to a local instance
tests/                    # webhook/HMAC + tool guards + stubbed agent loop
```

## Setup

Deployment is **Docker only** — one image bundles the FastAPI app, the uvicorn
server, and an ngrok tunnel. The entire setup is: fill in `.env`, then
`docker compose up`. There is no other supported way to run it in production.

### 1. Create your GitHub App

You host your own instance, so you create your own App (you pick the name/branding):
https://github.com/settings/apps/new

- **Permissions:** Pull requests — *Read & write*; Contents — *Read & write*; Metadata — *Read-only*.
- **Subscribe to events:** *Pull request*.
- **Webhook URL:** `https://<NGROK_DOMAIN>/webhook` — use the static ngrok domain
  from step 2 (reserve it first; it's a 30-second job).
- **Webhook secret:** make one up (you'll paste the same value into `.env`).
- **Generate a private key** (`.pem`) and note the **App ID** — both go into `.env`.

(You'll *install* the App on a repo in step 5, after the server is up.)

### 2. Create an ngrok tunnel

This is how GitHub reaches your container without opening ports. Sign up (free)
at [ngrok.com](https://ngrok.com), then from the dashboard grab two things:

- **Your Authtoken** → `NGROK_AUTHTOKEN` in `.env`.
- A free **static Domain** (Domains → create one, looks like
  `your-name.ngrok-free.app`) → `NGROK_DOMAIN` in `.env`. A static domain keeps
  the webhook URL stable across restarts, so you set it on GitHub only once.

Use `https://<NGROK_DOMAIN>/webhook` as the Webhook URL above. (ngrok is meant
for testing rather than heavy production, but it's the supported tunnel here.)

### 3. Fill in `.env`

```bash
cp .env.example .env
```

Then open `.env` and fill in every value marked **[REQUIRED]** — it is fully
commented with exactly what each one is and where to get it. In short:

| Value | Where it comes from |
|---|---|
| `GITHUB_APP_ID` | Your App's settings page (step 1) |
| `GITHUB_APP_PRIVATE_KEY` | The `.pem` you generated — **one-line `\n`-escaped form** (see `.env.example`) |
| `GITHUB_WEBHOOK_SECRET` | The secret you set on the App (step 1) |
| `BOT_LOGIN` | Your App's name, lower-cased, `+ [bot]` (e.g. `acmebot[bot]`) |
| `OLLAMA_API_KEY` | https://ollama.com/cloud |
| `NGROK_AUTHTOKEN` | ngrok dashboard → Your Authtoken (step 2) |
| `NGROK_DOMAIN` | ngrok dashboard → Domains → your free static domain (step 2) |

> ⚠️ Fill this in **before** `docker compose up`. MendBot reads `.env` once at
> startup; a missing value means the container boots but silently can't
> authenticate, verify webhooks, or reach the model.

### 4. Start it

```bash
docker compose up --build
```

The app, the server, and the ngrok tunnel come up together. Confirm it's live:
open **http://localhost:4040** (ngrok's inspector) — you should see the tunnel
running on your `NGROK_DOMAIN`. The container has no other exposed port; ngrok is
the only way in.

### 5. Install the App on a repo

Creating the App (step 1) does **not** put it on any repository — you have to
*install* it:

1. Go to your App's page: **https://github.com/settings/apps/<your-app-name>**
   (or GitHub → Settings → Developer settings → GitHub Apps → your App).
2. Click **Install App** in the left sidebar.
3. Choose the account/org, then **All repositories** or **Only select
   repositories** → pick the repo(s) you want MendBot to review → **Install**.

To review a repo you don't own, the repo's owner installs it there the same way
(public Apps show an **Install** button on the App's public page).

### 6. Test it

Open (or reopen) a pull request on an installed repo. Within a few seconds:

- **http://localhost:4040** shows the incoming `POST /webhook` (look for a `202`).
- `docker compose logs -f mendbot` shows the event being handled.
- The PR gets a MendBot review comment (and a safe-fix commit, if warranted).

If nothing happens, check: the App's **Webhook URL** is exactly
`https://<NGROK_DOMAIN>/webhook`, the App is **installed** on that repo, and the
PR isn't a draft (drafts are skipped). GitHub also records every delivery under
your App → **Advanced → Recent Deliveries**, with the response code and a
**Redeliver** button — the fastest way to debug.

---

The sections below are for **local development** on the code itself (not required
to run MendBot).

## The gating check

Before trusting the agent, verify the model reliably emits tool calls (needs deps
installed locally: `uv sync --extra dev`).

```bash
uv run python scripts/probe_toolcalling.py
```

It prints `PASS` only if `glm-5.2:cloud` emits a correct `tool_call` on the first
turn and completes a get→act observation loop.

## Run the server locally (dev only)

For iterating on the code without Docker, you can run the ASGI server directly
and put any tunnel in front of port 8000:

```bash
uv run uvicorn app.main:app --port 8000
ngrok http 8000   # in another terminal
```

This is a development convenience only — production is `docker compose up` (see
[Setup](#setup)).

## Test a PR without a webhook

```bash
uv run python scripts/verify_agent_live.py <owner/repo> <pr_number> <installation_id>
```

Or send a signed synthetic webhook to a running local instance:

```bash
uv run python scripts/send_test_webhook.py <owner/repo> <pr_number> <installation_id> [url]
```

## Tests

```bash
uv run pytest
```

Covers: `/webhook` HMAC + event rules (401 / 400 / 202 / ignored), the
`push_safe_fix` / `get_file` guards (out-of-diff, out-of-range, over-span,
over-cap, overlap, head-moved), and a stubbed-model agent loop (one comment, one
commit, ends on `finish`; recursion-limit and crash fallbacks leave zero writes).

## How it works (one line per piece)

- **Webhook** (`main.py`) verifies HMAC, applies event rules (skip drafts, skip
  bots, act on `opened`/`synchronize`), and launches the agent in a
  `BackgroundTask` so it returns `202` immediately.
- **Agent** (`agent.py`) is a `create_agent` ReAct loop: reason → call a tool →
  observe → reason, until `finish` or the step cap.
- **Tools** (`tools.py`) are the agent's hands. Guards return error strings the
  agent adapts to — they never crash the run.
- **Single commit** — `push_safe_fix` only *stages* edits; `finish` re-checks
  the head sha and, if unchanged, pushes blobs→tree→commit→update-ref as one
  `🤖 MendBot: safe fixes` commit on the head branch. If the head moved, fixes
  are dropped and the review comment still stands.

## Config

| Var | What |
|---|---|
| `GITHUB_APP_ID` | GitHub App ID |
| `GITHUB_APP_PRIVATE_KEY` | App PEM (literal `\n` or real newlines) |
| `GITHUB_WEBHOOK_SECRET` | Webhook HMAC secret |
| `OLLAMA_API_KEY` | Ollama Cloud key |
| `OLLAMA_BASE_URL` | Ollama Cloud endpoint (e.g. `https://api.ollama.com`) |
| `OLLAMA_MODEL` | Model (default `glm-5.2:cloud`) |
| `MAX_FIX_LINES` / `MAX_FIX_SPAN` | Run / per-edit line caps (default 200 / 50) |
| `AGENT_RECURSION_LIMIT` | Step budget (default 40) |
| `BOT_LOGIN` | MendBot's bot login (loop guard) |