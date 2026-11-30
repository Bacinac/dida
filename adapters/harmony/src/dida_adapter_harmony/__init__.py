"""DIDA Harmony adapter.

Bridges a Harmony Hub running HarmonyNG (`hub_daemon`) onto the DIDA bus over
its local REST API (:8089) — no cloud, no Logitech. The hub is modelled as one
`remote` device: a `source` picker whose value is the running activity (Watch
TV, PowerOff, …) and whose options are the hub's activities, plus a fixed
cluster of momentary `press` buttons (D-pad / transport / volume) routed, per
the running activity's key map, to whichever device owns each key.

On top of the REST poll it consumes the hub's `/ws` event stream: live activity
changes (no poll latency), the paired remote's physical key presses as a
`button` event source per remote slot (automations can bind a remote key to any
DIDA action — Big Screen, the gate, …), and a `hub_config_version` bump that
triggers a catalog re-read without a reconnect.
"""

from __future__ import annotations

from dida_adapter_harmony.adapter import HarmonyAdapter

__all__ = ["HarmonyAdapter"]
