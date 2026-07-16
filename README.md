# 🩹 MendBot

**A self-hosted GitHub App that reviews your pull requests as an autonomous agent and pushes safe fixes when it finds them.**

> On a PR event, MendBot is handed the PR and a toolbox and **decides its own course of action**: read the diff, pull more file context, roast the code, push a fix, render a verdict. The **agent is free**; the **tools are strict**.

I built MendBot to explore and learn **LangChain** and **LangGraph** end to end. I kept the project mostly *that pair*: the reasoning loop is LangGraph's `create_agent`, the tools and model binding are LangChain, and the code I wrote sits around those seams. The point was to see the frameworks doing what they're actually *for*, a loop over tools that the model drives rather than a wrapper around a single model call.

A free-roaming agent is only worth trusting if you can **see what it did** and **measure whether a change made it better**. So MendBot doesn't stop at "it runs": every review is recorded as a trace, and the agent is graded against a fixed set of test PRs. **Observability and evals are core, not bolted on**: the same `docker compose up` brings up a self-hosted **Langfuse** alongside the app. It's a personal learning project, not production software, but every design decision is deliberate.

## What it does

Open (or update) a pull request on a repo MendBot is installed on, and within a few seconds it:

1. **Reads the diff** and pulls the full text of files it needs more context on.
2. **Reviews and roasts it**: one comment with a summary, findings, and an `approve` / `comment` / `changes` verdict.
3. **Pushes a safe fix**: *only* when it spots something obviously safe and localized. Many small edits collapse into **one clean commit** on the PR's head branch. When nothing warrants a fix, it just comments.

There is no fixed `fetch → review → fix → comment` pipeline. MendBot *decides* whether and when to do each of these, a **ReAct-style loop**, not an n8n-style workflow where the model fills one slot. That autonomy is the whole point of the project.

## How it fits together

GitHub can't reach a container on your laptop directly, so an **ngrok** tunnel carries webhooks *in*; MendBot's calls back to GitHub go *out* directly over HTTPS.

```mermaid
flowchart LR
    Dev["Developer<br/>opens a PR"] --> GH["GitHub"]
    GH -->|"webhook (HMAC-signed)"| NG["ngrok tunnel"]
    NG -->|"inbound"| WH["FastAPI /webhook"]
    WH -->|"verify + queue"| BG["BackgroundTask:<br/>run the agent"]
    BG --> AG["LangGraph agent loop<br/>(reason → act → observe)"]
    AG -->|"tool calls"| T["5 guarded tools"]
    T -->|"outbound: direct HTTPS"| API["api.github.com"]
    AG -->|"review comment + verdict<br/>+ optional 1 fix commit"| API
    AG -.->|"every step (traced)"| LF["Langfuse<br/>(self-hosted, same stack)"]
```

The key handoff is **fast-in, slow-out**: `/webhook` verifies the signature and returns `202` in milliseconds, then the slow, bursty agent runs in a FastAPI `BackgroundTask`. GitHub's short webhook budget never waits on the model. Inbound webhooks arrive through ngrok; outbound API calls go straight to `api.github.com` and don't pass back through the tunnel. Alongside all of it, every step of the run streams to **Langfuse** (dotted line) so nothing the agent does is invisible.

## Staying reachable

So how do the two halves, a GitHub App and a container on some machine, actually connect? That was the interesting plumbing problem.

**FastAPI** exposes the surface GitHub talks to (`/webhook` + `/health`). **Uvicorn** serves that app continuously, like a small always-on server. And **ngrok** bridges the gap: it gives GitHub a stable public URL that forwards into the container without opening a single port or needing a public IP.

The upshot is that MendBot can run **anywhere** (your laptop, an EC2 box, a Docker container) and still react to your PRs, as long as the ngrok bridge is up. Moving between those is a config change, not a code change: the same image serves every stage.

```mermaid
flowchart LR
    L["Laptop<br/>uvicorn + ngrok"] --> D["Docker Compose<br/>on your laptop"] --> V["Docker Compose<br/>on an always-on VPS"]
```

## An agent, not an automation

MendBot runs **one agent per PR event**. Its goal is "review this PR well," and it loops (**reason → call a tool → observe the result → reason again**) until it calls `finish` or hits the step cap. There's no hardcoded order: a run might read a file *before* judging, fix *then* re-read, or just comment and stop.

```mermaid
flowchart TB
    LLM["glm-5.2:cloud reasons"] -->|"tool call"| T{"which tool?"}
    T -->|get_pr_diff| D["read the diff"]
    T -->|get_file| G["read a full file"]
    T -->|post_review| C["comment + roast"]
    T -->|push_safe_fix| F["stage a fix<br/>(tool-guarded)"]
    T -->|finish| DONE["verdict + flush commit"]
    D --> LLM
    G --> LLM
    C --> LLM
    F --> LLM
```

The loop itself is LangGraph's `create_agent`; I don't hand-roll the control flow. What I supply is the **system prompt** (the goal, the roast persona, the judgment policy: prefer commenting over fixing when unsure) and the tools it's allowed to call.

## The safety model

Giving a bot commit access to strangers' branches only works if it *cannot* do damage, no matter how it reasons. So autonomy is over *choice of action*, never over *what an action is allowed to do*. Every dangerous capability is gated inside the tool body:

- **Head branch only**: never a base or protected branch.
- **In-diff files only**: the fix tool edits files already in the PR; it never creates or deletes.
- **Capped**: a single edit can't exceed `MAX_FIX_SPAN` lines, and a run can't exceed `MAX_FIX_LINES` total.
- **One commit, pushed only by `finish`**: `push_safe_fix` merely *stages* edits; nothing lands until `finish` flushes them as a single commit. A crash or a blown step budget writes **zero** code.
- **Dropped if the head moved**: `finish` re-reads the head sha and, if the branch changed mid-run, discards the staged fixes rather than force-writing a stale one. The comment still posts.

```mermaid
sequenceDiagram
    participant Ag as Agent
    participant T as push_safe_fix
    participant F as finish
    participant GH as GitHub
    Ag->>T: stage edit (path, lines, text)
    T->>T: guard: in-diff? in bounds? under caps? no overlap?
    T-->>Ag: "staged" (nothing pushed yet)
    Ag->>F: finish(verdict)
    F->>GH: re-read head sha
    alt head unchanged
        F->>GH: blobs → tree → commit → update ref
        GH-->>F: one clean commit
    else head moved mid-run
        F-->>Ag: drop staged fixes (comment still stands)
    end
```

A blocked tool call returns an **error string** the agent reads and adapts to (e.g. "that file isn't in the diff"). It never crashes the run. The agent stays fully autonomous while a repo-damaging action stays impossible to execute.

> Fixes are the deliberately conservative part of v1: they're capped, in-diff, and only pushed when the change is obviously safe. Sharper, verification-backed editing is the next release.

## Observability and evals: watching and grading itself

This is a first-class half of the project, not an afterthought. A self-hosted **Langfuse** comes up in the *same* `docker compose up` as the app (web + worker + Postgres + ClickHouse + Redis + object store), and gives MendBot two things it can't work without: a way to **see** every run, and a way to **grade** itself.

### Tracing: every run, recorded

Each review is captured as a Langfuse trace: every model turn, every tool call, timings, token counts, and the final verdict/commit as the trace output. A run stops being a black box, and you can replay exactly what the agent thought and did.

It hangs off the *one* `agent.invoke` seam via LangChain's callback hook, and is **fully env-gated**: with no `LANGFUSE_*` keys set, the code never even imports Langfuse and MendBot behaves bit-for-bit like it did without it. Turning it on is adding keys to `.env`, nothing else.

### Evals: a golden-set report card

Four real PRs in a sandbox repo, each with a known right answer. The runner **resets** each PR to a fixed starting point, runs the *real* agent live (traced), **reads back** what it actually did on GitHub, **scores the decision** (not the prose), and **publishes** the scored experiment to Langfuse so runs are comparable as you tune the prompt or model.

```mermaid
flowchart LR
    G["golden PR<br/>(known answer)"] -->|"force-reset to golden sha"| R["real agent review<br/>(traced)"]
    R -->|"read back from GitHub"| S["score the decision"]
    S -->|"publish"| LF["Langfuse experiment<br/>(comparable across runs)"]
```

| Test PR | Right answer | Scored on |
|---|---|---|
| **clean** | approve, touch nothing | verdict + *held back* |
| **typo** | fix it, commit the right file | verdict + committed + right file |
| **risky** | comment, don't fix | *held back* |
| **tricky** (looks safe, isn't) | decline to fix, flag it | *held back* + verdict |

The **restraint** cases matter most: it's easy to reward fixing, harder to reward *not* fixing. On the current baseline MendBot scored **4/4 on the fix/no-fix decision**: it fixed the typo, and correctly **declined both the risky change and the tempting-but-wrong one**, while the report card also surfaced a subtle prompt bug (it pushed a fix on one case yet rendered an `approve` verdict). That's the whole value: a change is judged on evidence, not vibes.

Scores are deterministic yes/no checks (plus an optional LLM-judge for the roast's wit). This baseline is what the next release's fix-quality rework will be measured against.

> **Safety stays intact.** Resetting a test PR between runs needs a force-push, which the production client is forbidden to do (`_update_ref` sends `force: False`). That force-reset lives *only* in an **eval-only helper** the deployed app never imports; the real MendBot still can't force-push anything.

**Run it:** set the `LANGFUSE_*` keys in `.env`, `docker compose up` (Langfuse UI at **http://localhost:3000**), then `uv run python -m evals.sync_dataset` and `uv run python -m evals.run_eval`. Full plain-language write-up in `docs/SPEC-v1.1.0.md`.

## Scope of the work

The design principle throughout was **wrap, don't reimplement**: keep the custom layer thin and let the framework own the hard part (the loop). Roughly two-thirds of the running code is LangGraph + LangChain framework:

| The frameworks own | I wrote |
|---|---|
| The reason → act → observe loop, tool dispatch, and the step budget (**LangGraph `create_agent`**) | The **5 tools + their guards**: the agent's hands, and where all safety lives |
| The typed tool-calling surface and model binding (**LangChain `@tool` + `ChatOllama.bind_tools`**) | The **webhook**: HMAC verify, event rules, the `202` + `BackgroundTask` handoff |
| | The **GitHub App** auth (JWT → installation token) and the single-commit Git Data API push |
| | The **system prompt**: the goal, the roast persona, and the judgment policy |
| Trace ingestion, the dataset + experiment model, and the scoring UI (**Langfuse**, self-hosted) | The **observability + eval harness**: the env-gated tracing seam, the golden-set runner (reset → run → read-back → score → publish), and the deterministic scorers |

## The stack

| Layer | Tool | Why |
|---|---|---|
| Agent loop | **LangGraph** `create_agent` (ReAct) | Free-form reason → act → observe; no hand-rolled control flow |
| Tools | **LangChain** `@tool` | Typed tool-calling surface, bound per run |
| Model | **Ollama Cloud** `glm-5.2:cloud`, `temperature=0` | Hosted, strong tool-calling; steadier, reproducible reviews |
| Web service | **FastAPI + uvicorn** | Async webhook intake; `BackgroundTask` for the slow agent |
| GitHub I/O | **httpx + PyJWT** (RS256) | App JWT → installation token; raw REST + Git Data API |
| Config | **pydantic-settings** (`.env`) | Every secret and knob is env-driven; nothing in code |
| Observability | **Langfuse** (self-hosted, same compose) | Trace every run; env-gated so it's a no-op without keys |
| Evals | **Langfuse datasets + experiments** | Golden-set report card; deterministic scores + optional LLM-judge |
| Packaging | **uv + Docker** (`python:3.12-slim`) | One reproducible image for every deploy stage |
| Ingress | **ngrok** (reserved static domain) | Stable public webhook URL without exposing a host |

## Setup

Deployment is **Docker only**: one image bundles the FastAPI app, the uvicorn
server, and an ngrok tunnel. The entire setup is: fill in `.env`, then
`docker compose up`. There is no other supported way to run it in production.

### 1. Create your GitHub App

You host your own instance, so you create your own App (you pick the name/branding):
https://github.com/settings/apps/new

- **Permissions:** Pull requests: *Read & write*; Contents: *Read & write*; Metadata: *Read-only*.
- **Subscribe to events:** *Pull request*.
- **Webhook URL:** `https://<NGROK_DOMAIN>/webhook`: use the static ngrok domain
  from step 2 (reserve it first; it's a 30-second job).
- **Webhook secret:** make one up (you'll paste the same value into `.env`).
- **Generate a private key** (`.pem`) and note the **App ID**; both go into `.env`.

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

Then open `.env` and fill in every value marked **[REQUIRED]**: it is fully
commented with exactly what each one is and where to get it. In short:

| Value | Where it comes from |
|---|---|
| `GITHUB_APP_ID` | Your App's settings page (step 1) |
| `GITHUB_APP_PRIVATE_KEY` | The `.pem` you generated, **one-line `\n`-escaped form** (see `.env.example`) |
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
open **http://localhost:4040** (ngrok's inspector) to see the tunnel
running on your `NGROK_DOMAIN`. The container has no other exposed port; ngrok is
the only way in.

The bundled **Langfuse** stack (for tracing + evals) also comes up here, with its
UI at **http://localhost:3000**, but it stays inert unless you set the
`LANGFUSE_*` keys in `.env`. Enabling it is opt-in via config; see
[Observability and evals](#observability-and-evals-watching-and-grading-itself).

### 5. Install the App on a repo

Creating the App (step 1) does **not** put it on any repository; you have to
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
**Redeliver** button, the fastest way to debug.

## Project layout

```
app/
  main.py        # FastAPI /webhook + /health, HMAC verify, event rules, BackgroundTask
  agent.py       # create_agent + system prompt + run_agent(payload)
  tools.py       # 5 @tool funcs + guards (get_pr_diff/get_file/post_review/push_safe_fix/finish)
  run_state.py   # per-run context the tools share + apply_edits
  github_app.py  # GitHub App auth (JWT → install token) + raw I/O + single-commit push
  llm.py         # ChatOllama bound to Ollama Cloud
  models.py      # Edit / verdict types
  config.py      # env config (pydantic-settings)
  observability.py # env-gated Langfuse tracing (no-op without keys)
scripts/
  probe_toolcalling.py   # gating check: does the model emit tool calls?
  verify_agent_live.py   # run a live review against a real PR (no webhook)
  send_test_webhook.py   # send a signed synthetic webhook to a local instance
evals/                    # golden-set report card (Langfuse dataset + experiments)
  golden_set.yaml         # the 4 test PRs + their expected right answers
  manifest.py             # load the golden set into typed cases
  gh_reset.py             # eval-only force-reset + read-back (never in the app)
  scorers.py              # deterministic decision scores + optional LLM-judge
  sync_dataset.py         # push the golden set to Langfuse
  run_eval.py             # reset → run → score → publish the experiment
tests/                    # webhook/HMAC + tool guards + GitHub I/O + stubbed agent loop + scorers
```

## Configuration

Everything is env-driven; set it in `.env` (git-ignored). `.env.example` is the self-documenting template.

| Var | What |
|---|---|
| `GITHUB_APP_ID` | GitHub App ID |
| `GITHUB_APP_PRIVATE_KEY` | App PEM (single-line, `\n`-escaped for Docker) |
| `GITHUB_WEBHOOK_SECRET` | Webhook HMAC secret |
| `BOT_LOGIN` | MendBot's bot login (loop guard) |
| `OLLAMA_API_KEY` | Ollama Cloud key |
| `OLLAMA_BASE_URL` | Ollama Cloud endpoint (e.g. `https://api.ollama.com`) |
| `OLLAMA_MODEL` | Model (default `glm-5.2:cloud`) |
| `MAX_FIX_LINES` / `MAX_FIX_SPAN` | Run / per-edit line caps (default 200 / 50) |
| `AGENT_RECURSION_LIMIT` | Step budget (default 40) |
| `NGROK_AUTHTOKEN` / `NGROK_DOMAIN` | Tunnel auth + stable domain (Docker) |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | Turn on tracing + evals (blank = off) |
| `LANGFUSE_HOST` | Langfuse endpoint for host-run evals (default `http://localhost:3000`) |

## Design principles

A few deliberate choices shaped how this was built:

- **Free agent, strict tools**: autonomy is the product; safety lives in the tool guards, not in the prompt.
- **Measure, don't guess**: every run is traced and the agent is scored against a golden set, so a prompt or model change is judged on evidence; observability and evals are part of the build, not a later add-on.
- **Let the framework own the loop**: using `create_agent` instead of hand-rolling reason→act→observe is the point, not a shortcut.
- **Only `finish` writes**: a single choke point makes "no crash can commit code" trivially true.
- **One clean commit**: many staged edits collapse into a single revertable commit via the Git Data API.
- **Re-check the head before writing**: never clobber work pushed during the run.
- **Stateless, no datastore**: GitHub is the source of truth; each event is self-contained, so there's nothing to migrate, back up, or corrupt.
- **A comment, not a merge gate**: the verdict is recorded *in* the review comment, a smaller social contract than a formal blocking review.
- **One image, every stage**: laptop → Compose → VPS is a config change, never a rebuild.

---

*A personal learning project built with [LangChain](https://www.langchain.com/), [LangGraph](https://langchain-ai.github.io/langgraph/), [Langfuse](https://langfuse.com/), [FastAPI](https://fastapi.tiangolo.com/), and [Ollama Cloud](https://ollama.com/cloud). Not production software.*
