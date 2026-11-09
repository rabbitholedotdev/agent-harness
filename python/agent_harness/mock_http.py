"""Pure fixture router; paths are logical identifiers, never network addresses."""

import time
from pathlib import Path
from .policy import path_reason


def safe_path(root, path):
    """Resolve a fixture path inside its root."""
    if path_reason(path) != "OK":
        raise ValueError("INVALID_PATH")
    root = Path(root).resolve()
    target = (root / path).resolve()
    if not target.is_relative_to(root):
        raise ValueError("INVALID_PATH")
    return target


def lookup(routes, action):
    """Find the fixture route matching an action."""
    return next(
        (
            r
            for r in routes
            if all(r[k] == action[k] for k in ("method", "path", "body"))
        ),
        None,
    )


def call(route, timeout):
    """Return a fixture response subject to its timeout."""
    from .runtime import fault

    fault("after_handler_starts")
    time.sleep(min(route["delay_ms"], timeout) / 1000)
    return {"status": route["status"], "response_body": route["response_body"]}
