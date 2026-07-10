"""MendBot — an autonomous GitHub-App PR-reviewing agent.

Modules
- config:       env-based settings (pydantic-settings)
- models:       Fix / verdict types
- run_state:    per-run context the tools share
- github_app:   GitHub App auth + raw I/O
- llm:          ChatOllama bound to Ollama Cloud
- tools:        the agent's @tool functions + guards
- agent:        create_agent + system prompt + run_agent
- main:         FastAPI webhook + HMAC + event rules
"""

__version__ = "0.1.0"