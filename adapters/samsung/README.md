# Samsung appliances

For Samsung washers, dryers and other appliances that answer on the LAN. The
adapter talks to each appliance over its own OCF interface (CoAP over DTLS) and
needs no SmartThings account, no cloud and no internet. The appliance stays in
the SmartThings app as before.

## Which appliances

Most Samsung appliances from about 2022 on, and earlier ones on the same
controllers. Verified here on a washer with the `DA_WM_TP2_20_COMMON` controller.

Two kinds do not work:

- appliances whose only local interface is TCP 8888 (about 2016–2021);
- 2026 firmware that refuses the certificate (Bespoke AI laundry on Tizen 7). The
  adapter reports this as "the appliance refused DIDA's certificate".

## Setup

Settings → Adapters → Samsung appliances: switch the adapter on and enter each
appliance's IP address, one per line. Give the appliance a fixed address on the
router first. The appliance appears within a few seconds, named after its type.

## What DIDA shows and controls

| Capability | Meaning |
|---|---|
| `on_off` | Power, as the appliance reports it |
| `enum` | Cycle: `run`, `pause`, `stop` |
| `text` | Phase of the running cycle |
| `remaining` | Seconds until the cycle ends |
| `energy` | Cumulative energy, kWh |
| `power` | Live power, where the board measures it |

Starting, pausing and stopping a cycle needs Smart Control switched on at the
appliance; without it DIDA refuses the command rather than send one the
appliance would ignore. Power on and off is sent only to models that take it
over the network. Laundry boards report no live power, so those have no `power`.

## How it connects

The adapter reads the secure port from the appliance's public directory (UDP
5683), opens a DTLS session with a certificate it mints itself on first start and
keeps encrypted in the database, reads the `/device/0` collection every poll and
receives the appliance's own pushes in between. The container runs on the host
network because the appliance answers the directory read from another port.

Protocol layer: [smartthings-local](https://github.com/QuiteYellow/SmartThings-Local).
