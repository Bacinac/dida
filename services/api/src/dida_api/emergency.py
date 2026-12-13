"""Whether this api runs on an emergency install holding the house (deploy/emergency/).

The answer comes from the environment and not from the database, because the
database here is the house's copy, overwritten every few minutes while the install
stands by, and cannot tell the two installs apart. An emergency install runs its
api only while it holds the house, so being one is holding it.
"""

from __future__ import annotations

import os


def holding() -> bool:
    return os.environ.get("DIDA_EMERGENCY") == "1"
