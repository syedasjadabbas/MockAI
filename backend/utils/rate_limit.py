"""
Small in-memory request limiter (the backend runs as one process).

Limits are generous per address because a whole campus can share one, and
strict per account.
"""
import os
import time
from collections import defaultdict

from fastapi import HTTPException, Request

_hits: dict = defaultdict(list)
_MAX_KEYS = 10000


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def limit(bucket: str, key: str, max_hits: int, window_seconds: int) -> None:
    """Raises HTTP 429 when `key` was seen `max_hits` times within the window."""
    if os.getenv("TESTING") == "1" and os.getenv("RATE_LIMIT_IN_TESTS") != "1":
        return
    now = time.time()
    if len(_hits) > _MAX_KEYS:
        for old in [k for k, v in list(_hits.items()) if not v or v[-1] < now - 3600]:
            _hits.pop(old, None)
    recent = [t for t in _hits[(bucket, key)] if now - t < window_seconds]
    if len(recent) >= max_hits:
        _hits[(bucket, key)] = recent
        raise HTTPException(status_code=429, detail="Too many attempts. Please wait a while and try again.")
    recent.append(now)
    _hits[(bucket, key)] = recent
