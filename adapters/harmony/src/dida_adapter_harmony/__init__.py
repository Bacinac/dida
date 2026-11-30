"""DIDA Harmony adapter.

Bridges a Harmony Hub running HarmonyNG (`hub_daemon`) onto the DIDA bus over
its local REST API (:8089) — no cloud, no Logitech. The hub is modelled as one
`remote` device: a `source` picker whose value is the running activity (Watch
TV, PowerOff, …) and whose options are the hub's activities, plus a fixed
cluster of momentary `press` buttons (D-pad / transport / volume) routed, per
the running activity's key map, to whichever device owns each key.
"""

from __future__ import annotations

from dida_adapter_harmony.adapter import HarmonyAdapter

__all__ = ["HarmonyAdapter"]
