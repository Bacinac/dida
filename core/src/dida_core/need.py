"""An invariant, stated where the code relies on it."""

from __future__ import annotations

import re


class MissingError(Exception):
    """What the code cannot go on without is not there.

    A fault in the code, never in a link or a device, so it is no RuntimeError or
    OSError that a handler written for those would take for one of theirs.
    """


def need[T](value: T | None, what: str) -> T:
    """`value`, which the caller cannot go on without; `what` names it in the error."""
    if value is None:
        raise MissingError(f"{what} is missing")
    return value


def group[S: (str, bytes)](match: re.Match[S], index: int | str) -> S:
    """A group of `match` that its pattern always fills."""
    return need(match.group(index), f"group {index!r} of the match")
