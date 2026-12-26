"""What a test reads back from the double it put in a collaborator's place."""

from __future__ import annotations


def fake[T](stood_in: object, kind: type[T]) -> T:
    """`stood_in` as the double of `kind` the test put there, to read what it recorded."""
    assert isinstance(stood_in, kind), f"{stood_in!r} is no {kind.__name__}"
    return stood_in
