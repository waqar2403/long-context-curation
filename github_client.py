"""
Thin GitHub REST API client with rate-limit handling.
Every other module imports this instead of talking to the API directly.
"""

import os
import sys
import time
import requests

GITHUB_API = "https://api.github.com"
TOKEN = os.environ.get("GITHUB_TOKEN", "")

_session: requests.Session | None = None


def _get_session() -> requests.Session:
    global _session
    if _session is not None:
        return _session
    if not TOKEN:
        sys.exit(
            "GITHUB_TOKEN environment variable is required. "
            "Set it and retry."
        )
    _session = requests.Session()
    _session.headers.update({
        "Authorization": f"token {TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    return _session


def _wait_for_rate_limit(response: requests.Response) -> None:
    remaining = int(response.headers.get("X-RateLimit-Remaining", 1))
    if remaining > 0:
        return
    reset_ts = int(response.headers.get("X-RateLimit-Reset", 0))
    wait = max(reset_ts - int(time.time()), 1) + 2
    print(f"  [rate-limit] sleeping {wait}s until reset …")
    time.sleep(wait)


def get(path: str, params: dict | None = None) -> dict | list:
    session = _get_session()
    url = path if path.startswith("http") else f"{GITHUB_API}{path}"
    resp = session.get(url, params=params, timeout=30)
    _wait_for_rate_limit(resp)
    if resp.status_code == 403 and "rate limit" in resp.text.lower():
        _wait_for_rate_limit(resp)
        resp = session.get(url, params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def get_paginated(
    path: str,
    params: dict | None = None,
    max_pages: int = 5,
) -> list:
    params = dict(params or {})
    params.setdefault("per_page", 100)
    results: list = []
    for page in range(1, max_pages + 1):
        params["page"] = page
        data = get(path, params)
        if isinstance(data, dict):
            data = data.get("items", [])
        if not data:
            break
        results.extend(data)
    return results
