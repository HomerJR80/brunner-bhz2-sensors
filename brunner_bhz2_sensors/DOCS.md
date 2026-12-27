# BHZ 2.0 Sensoren

This add-on reads seventeen fixed telemetry/status values. It includes four read-only EOS error fields at `3.5.0.27`–`3.5.0.30`. Each error entity exposes the raw word plus its hexadecimal representation and the zero-based bit positions set. These positions are not error descriptions. The add-on performs no write/control calls; a read-only RPC may still cause network, CAN or cache activity. The add-on is experimental and **not a safety device**.

## Setup

1. Install and start an MQTT broker add-on (for example Mosquitto) and the MQTT integration.
2. Set `controller_host` to the IP address or hostname of the BHZ 2.0 display.
3. Start the add-on. The entities appear under the device **BRUNNER BHZ 2.0**.

## Options

| Option | Default | Description |
|---|---|---|
| `controller_host` | empty | Display address; required. If it is blank, the add-on stops with a configuration error. |
| `update_interval` | `300` | Poll interval in seconds (10–3600). Each poll opens a new TCP connection, performs a read-only login, and reads seventeen fixed values. Keep the interval conservative. |
| `display_message` | empty | Optional manually entered display message, stored as context in each local bitfield history record. It is not obtained from the controller and is read at add-on startup. |

The minimum interval is a safety-oriented configuration limit, not a guarantee that every permitted polling frequency is harmless. No full-set live load validation has been done at 10 seconds.

Sensor values expire in Home Assistant after `expire_after` = max(30 s, 3 × `update_interval`) without a fresh value.

## MQTT and TLS

The broker's host, port, credentials and the `ssl` flag come from the Supervisor's MQTT service. You don't enter them here, and the add-on doesn't override them.

- `ssl: false` is the usual case. It means plain MQTT to the Mosquitto add-on on the same Home Assistant host, over the internal Supervisor network.
- `ssl: true` enables TLS. The broker's certificate must then be trusted by the container's CA trust store. Otherwise the connection fails and the add-on keeps retrying in the background.

If the broker is on another host or the network is not trusted, configure it to use TLS.

## Entities

- EOS error bitfields 1–4 (`3.5.0.27`–`.30`): raw numeric state, hexadecimal word and set-bit-position list (zero-based) in entity attributes. No message meanings are assigned.
- Existing telemetry sensors: temperatures (°C), warm-water volume flow T2 (L/min, raw ÷ 10), and pump outputs A07/A03 as enum sensors (raw 0 = `Aus`, raw 1 = `Ein`, other values = `Unbekannt`).

## Availability

- **Unavailable handling:** one failed controller poll is treated as a transient blip: the last good state and `online` availability remain until recovery or the configured `expire_after`. Two consecutive failed polls publish `offline`. This can delay explicit `unavailable` by one extra interval; a real transport failure still expires state after the configured timeout.
- If the broker connection is lost, the add-on reconnects automatically. It then republishes the discovery configs, the last values and the availability state.
- A configuration error or crash stops the add-on instead of restarting it in a loop. Check the log, fix the cause, then start the add-on again.

## Known limitations / open points

- **Sensor sentinel values:** the firmware may use special raw values (for example for an open or shorted probe). There is no live/test evidence for them, so these values are currently published as normal numbers. No sentinel filtering has been guessed.
- **Phase/status semantics:** `3.5.0.20` is an EOS burn phase. This is distinct from the BHZ node-2 `S12 Kachelofen/Kessel` temperature and from EOS `T3` (named `Schornstein` in the firmware metadata).
- **Error-bitfield collection:** a snapshot of the four raw values, hexadecimal words and set-bit positions is written to `/data/error_bitfields.jsonl` when the values change, plus an hourly heartbeat. Every change is also printed to the add-on log (visible in the Home Assistant UI). The optional `display_message` option is user-entered context, not read from the appliance; it is read at startup, so a new note applies from the next add-on start. The log cap is enforced on the complete candidate file: new records are staged with retained newest history in a temporary file and atomically replace the current JSONL only when complete. A single row whose encoded size exceeds the 1 MiB cap is discarded. A failed staging or atomic replacement preserves the previous complete file, and write failures warn at most once every five minutes. Values are validated against the 15-bit range; unknown error meanings are not inferred.
- **Error-bitfield availability:** a bitfield value outside the 15-bit range only affects that one entity: the collector logs the raw word (hex), skips its state publish, and the entity expires via `expire_after`. The other sixteen sensors stay online.
- Only `amd64` has been built and tested.
- The add-on has been run under a Home Assistant Supervisor on the user's installation (version 0.1.9). Version 0.1.20 is installed and publishing under the live Supervisor since 2026-12-27 (17 sensors, live burn phase and Kachelofen/Kessel values confirmed); the failure path for invalid bitfield raw values has not been observed live.
