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

1. **Create a GitHub App** with:
   - **Webhook** URL set to your tunnelled `/webhook` (e.g. `https://<tunnel>/webhook`) and a webhook secret.
   - **Permissions:** PRs — *Read & write* (comments + commits); Contents — *Read & write*; Metadata — *Read*.
   - **Events:** *Pull request*.
   - Note the **App ID**, generate a **private key (PEM)**, and install the app on your sandbox repo.
2. **Configure Ollama Cloud** — get an API key at https://ollama.com/cloud.
3. **Copy and fill in env:**
   ```bash
   cp .env.example .env
   # fill in GITHUB_APP_ID, GITHUB_APP_PRIVATE_KEY, GITHUB_WEBHOOK_SECRET,
   #       OLLAMA_API_KEY, OLLAMA_BASE_URL, OLLAMA_MODEL
   ```
4. **Install deps:**
   ```bash
   uv sync --extra dev
   ```

## The gating check (run this first)

The whole design assumes the model reliably emits tool calls. Verify it before
trusting the agent:

```bash
uv run python scripts/probe_toolcalling.py
```

It prints `PASS` only if `glm-5.2:cloud` emits a correct `tool_call` on the first
turn and completes a get→act observation loop.

## Run it

**Laptop + tunnel (dev/demo):**
```bash
uv run uvicorn app.main:app --port 8000          # in one terminal
cloudflared tunnel --url http://localhost:8000   # in another (or ngrok)
# point the GitHub App's webhook at the tunnelled URL
```

**Docker (same image, all stages):**
```bash
docker compose up --build
# tunnel in front of port 8000
```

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