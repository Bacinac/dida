"""A detector's label (COCO, plus Frigate's aliases) folded into DIDA's
canonical `object_class`: person | vehicle | animal | other.

One table for both directions: an adapter folds a label into its kind, and the
camera archive proxy unfolds a kind into the labels a source filters by.
"""

from __future__ import annotations

KINDS: dict[str, frozenset[str]] = {
    "person": frozenset({"person"}),
    # A bicycle is a vehicle for "something is on the driveway", as BABA folds it.
    "vehicle": frozenset({"bicycle", "car", "motorcycle", "motorbike", "bus", "truck"}),
    # COCO's animals, bird through giraffe — BABA's ANIMAL_GROUP.
    "animal": frozenset(
        {
            "bird",
            "cat",
            "dog",
            "horse",
            "sheep",
            "cow",
            "elephant",
            "bear",
            "zebra",
            "giraffe",
        }
    ),
}


def object_class(label: str | None) -> str:
    c = (label or "").strip().lower()
    for kind, labels in KINDS.items():
        if c in labels:
            return kind
    return "other"
