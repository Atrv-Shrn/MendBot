"""GitHub I/O unit tests — in particular the install-token expiry math.

Regression for the off-UTC token-expiry bug: GitHub's ``expires_at`` is a UTC
string and must be parsed as UTC, not local time, or expired tokens get served.
"""

from __future__ import annotations

import calendar
import time

from app.config import get_settings
from app.github_app import GitHubClient


class _FakeResp:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self._data


class _FakeHttpx:
    def __init__(self, data):
        self._data = data
        self.posted = []

    def post(self, url, headers=None):
        self.posted.append((url, headers))
        return _FakeResp(self._data)

    def close(self):
        pass


def test_install_token_expiry_is_parsed_as_utc(monkeypatch):
    expires = "2026-07-09T13:00:00Z"
    fake = _FakeHttpx({"token": "abc", "expires_at": expires})
    client = GitHubClient(installation_id=1, client=fake)
    # Avoid real RS256 signing with the dummy test key.
    monkeypatch.setattr(client, "_app_jwt", lambda: "dummy.jwt")

    token = client._install_token()

    assert token == "abc"
    # Must equal the UTC interpretation, not a local-time mktime interpretation.
    expected = calendar.timegm(time.strptime(expires, "%Y-%m-%dT%H:%M:%SZ"))
    assert client._token_expires_at == expected
    # And it must NOT equal the (buggy) local-time interpretation, which on any
    # non-UTC host would differ — this assertion fails on UTC hosts only by
    # coincidence, so we assert against the explicit UTC value above instead.
    assert client._token_expires_at != time.mktime(
        time.strptime(expires, "%Y-%m-%dT%H:%M:%SZ")
    ) or time.localtime().tm_gmtoff == 0
    client.close()


def test_api_url_preserves_slashes_in_path_args():
    """Regression: _api must NOT percent-encode slashes in path args.

    owner/repo, repo-relative file paths, and refs (heads/<branch>) all contain
    slashes GitHub routes on literally. Encoding them to %2F makes the route not
    match -> 404 on every call (this shipped and hit a live 404).
    """
    base = get_settings().GITHUB_API_BASE

    # owner/repo slash preserved
    url = GitHubClient._api("/repos/%s/pulls/%s/files", "Atrv-Shrn/BotMend", 1)
    assert url == f"{base}/repos/Atrv-Shrn/BotMend/pulls/1/files"
    assert "%2F" not in url

    # repo-relative file path slashes preserved
    url2 = GitHubClient._api("/repos/%s/contents/%s", "o/r", "src/pkg/mod.py")
    assert url2 == f"{base}/repos/o/r/contents/src/pkg/mod.py"

    # ref slash preserved
    url3 = GitHubClient._api("/repos/%s/git/ref/%s", "o/r", "heads/feature-x")
    assert url3 == f"{base}/repos/o/r/git/ref/heads/feature-x"

    # genuinely unsafe chars are still encoded (space -> %20)
    url4 = GitHubClient._api("/repos/%s/contents/%s", "o/r", "my file.py")
    assert "my%20file.py" in url4
    assert " " not in url4


def test_install_token_cached_until_near_expiry(monkeypatch):
    fake = _FakeHttpx({"token": "abc", "expires_at": None})
    client = GitHubClient(installation_id=1, client=fake)
    monkeypatch.setattr(client, "_app_jwt", lambda: "dummy.jwt")

    client._install_token()
    first_posts = len(fake.posted)
    # Second call within the cache window must not hit the network again.
    client._install_token()
    assert len(fake.posted) == first_posts
    client.close()