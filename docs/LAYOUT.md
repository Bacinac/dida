# Repository layout

`tests/test_layering.py` checks this tree against the directories on disk: every
adapter and service is named here, none that was deleted, and the counts match.

```
/mnt/docker/dida/
├── core/                 # dida_core: capabilities, events, bus, adapter(_runner/_config),
│                         #   automations, crypto, db, discovery, tasks, health, ids
│                         # home_core (submodule Bacinac/home-core, shared with BABA): spawn,
│                         #   HealthMarker, rate limit, passwords + session token
├── services/             # 8 services
│   ├── engine/           # state engine: validate → project → persist (durable JS consumer)
│   ├── journal/          # dida.journal → device_events + dida.logs → app_logs (durable)
│   ├── automation/       # automation engine (Layer 1 typed + Layer 2 Starlark)
│   ├── api/              # FastAPI + WS + auth (argon2 + JWT cookie)
│   ├── netmgr/           # IoT-VLAN ingress (macvlan+DHCP) + lanprobe LAN self-discovery
│   ├── planvision/       # floor-plan image → border/room polygons (classical CV, OpenCV, CPU)
│   ├── runner/           # compose control plane: enable/disable/restart a service from the UI
│   └── matter-bridge/    # Matter aggregator (TS/matter.js) exposing DIDA entities
├── adapters/             # 38 adapters, one process per protocol
│   ├── mqtt/ esphome/ shelly/ tuya/ homekit/ govee/ iammeter/ cloudflare/  # bridges and devices
│   ├── cast/ dlna/ denon/ heos/ harmony/ broadlink/ androidtv/ samsung/ samsungtv/ opus/ volumio/  # AV and media
│   ├── presence/ unifi/ ecowitt/ astro/ solar/ frigate/ baba/ smartthings/  # sensors, presence, vision
│   └── landroid/ roidmi/ dreame/ midea/ panasonic/ peer/ virtual/ notify/ announce/ calendar/ contacts/  # cloud, helpers, notify
├── ui/                   # SvelteKit 3 / Svelte 5 / Tailwind 4
├── android/              # native companion app (Kotlin): WebView shell + background
│                         #   GPS (FLP + geofence) over the OwnTracks protocol; sideloaded APK
├── db/migrations/        # Postgres schema
├── ch/                   # ClickHouse schema
├── docker/               # base.Dockerfile, nats.conf, mosquitto.conf
├── deploy/               # prod.sh, upgrade.sh, pg-major.sh, release.sh, demo.sh
├── docker-compose.yml
└── .env.example
```
