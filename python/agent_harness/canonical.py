"""Canonical UTF-8 JSON for integer-only key material."""

import hashlib
import json


def _validate(value):
    if value is None or type(value) in (bool, int):
        return
    if type(value) is str:
        value.encode("utf-8")
        return
    if type(value) is list:
        for item in value:
            _validate(item)
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("object keys must be strings")
            _validate(key)
            _validate(item)
        return
    raise ValueError("unsupported canonical JSON value")


def canonical(value):
    """Encode a value as canonical JSON bytes."""
    _validate(value)
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def digest(value):
    """Hash the canonical JSON representation."""
    return hashlib.sha256(canonical(value)).hexdigest()
