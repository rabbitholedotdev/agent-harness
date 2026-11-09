"""Deterministic path and pre-dispatch decisions for the shared contract."""


def path_reason(path):
    """Classify whether a request path is allowed."""
    if (
        not isinstance(path, str)
        or not path
        or path.startswith("/")
        or any(c in path for c in ("\\", "\0", ":"))
    ):
        return "INVALID_PATH"
    if any(part in ("", ".", "..") for part in path.split("/")):
        return "INVALID_PATH"
    return "OK"


def pre_dispatch(state):
    """Decide whether an action may be dispatched."""
    reason = path_reason(state["path"])
    if reason == "OK" and not state["allowlisted"]:
        reason = "NOT_ALLOWLISTED"
    if reason == "OK" and not state.get("fixture_found", True):
        reason = "FIXTURE_NOT_FOUND"
    if reason == "OK" and state["steps_remaining"] < 1:
        reason = "STEP_BUDGET_EXCEEDED"
    if reason == "OK" and state["bytes_remaining"] < state["reservation"]:
        reason = "BYTE_BUDGET_EXCEEDED"
    if reason == "OK" and state["elapsed_remaining_ms"] < state["timeout_ms"]:
        reason = "TIME_BUDGET_EXCEEDED"
    return ("ALLOW" if reason == "OK" else "DENY", reason)
