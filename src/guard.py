"""Small local request guardrails for the demonstration endpoint."""
from collections import defaultdict, deque
import hashlib
import os
import threading
import time


LIMIT_PER_MINUTE = 20
WINDOW_SECONDS = 60.0
REQUIRED_SECRETS = ("GOOGLE_API_KEY",)
SEEN = defaultdict(deque)
_LOCK = threading.Lock()


def allow(user_id: str | None, *, now: float | None = None) -> bool:
    """Allow at most LIMIT_PER_MINUTE requests per trusted launcher identity."""
    identity = hashlib.sha256((user_id or "local").encode("utf-8")).hexdigest()
    moment = time.monotonic() if now is None else now
    with _LOCK:
        for key, requests in list(SEEN.items()):
            while requests and moment - requests[0] >= WINDOW_SECONDS:
                requests.popleft()
            if not requests:
                del SEEN[key]
        requests = SEEN[identity]
        if len(requests) >= LIMIT_PER_MINUTE:
            return False
        requests.append(moment)
        return True


def check_secrets(required: tuple[str, ...] = REQUIRED_SECRETS) -> None:
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise RuntimeError("Missing required environment variable(s): " + ", ".join(missing))


def fence(text: str) -> str:
    """Mark serialized source/tool output as data, and prevent it closing its fence."""
    escaped = text.replace("<<<END_UNTRUSTED_DATA>>>", "<<<END_UNTRUSTED-DATA>>>")
    return "<<<UNTRUSTED_DATA>>>\n" + escaped + "\n<<<END_UNTRUSTED_DATA>>>"
