"""Shared test fixtures and environment bootstrap.

Real secrets are never needed for the test suite: we set dummy env vars before
any app module calls ``get_settings()``, and all network I/O is replaced by
in-memory fakes.
"""

from __future__ import annotations

import os

# Set dummy config BEFORE app modules call get_settings(). Values don't matter
# for unit tests; only GITHUB_WEBHOOK_SECRET is asserted against.
os.environ.setdefault("GITHUB_APP_ID", "123456")
os.environ.setdefault("GITHUB_APP_PRIVATE_KEY", "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----")
os.environ.setdefault("GITHUB_WEBHOOK_SECRET", "testsecret")
os.environ.setdefault("OLLAMA_API_KEY", "dummy-key")
os.environ.setdefault("OLLAMA_MODEL", "glm-5.2:cloud")
os.environ.setdefault("OLLAMA_BASE_URL", "https://api.ollama.com")
os.environ.setdefault("BOT_LOGIN", "mendbot[bot]")

from app.config import get_settings  # noqa: E402

get_settings.cache_clear()