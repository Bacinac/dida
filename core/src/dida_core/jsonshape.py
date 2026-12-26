"""What a value decoded from JSON is, told where the code reads into it."""

from __future__ import annotations

import json
from typing import Any, TypeGuard


def is_object(value: object) -> TypeGuard[dict[str, Any]]:
    """Whether `value`, decoded from JSON, is an object; JSON gives it string keys."""
    return isinstance(value, dict)


def is_array(value: object) -> TypeGuard[list[Any]]:
    """Whether `value`, decoded from JSON, is an array."""
    return isinstance(value, list)


def decode(raw: object) -> Any:
    """Decode a payload whose type the transport does not promise.

    What is no text raises `TypeError`, as `json.loads` itself does at run time.
    """
    if not isinstance(raw, (str, bytes, bytearray)):
        raise TypeError(f"the JSON document must be text, not {type(raw).__name__}")
    return json.loads(raw)
