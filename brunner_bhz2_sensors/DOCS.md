# BHZ 2.0 Sensoren

This add-on reads twelve fixed values from a BRUNNER BHZ 2.0 display via GECAN RPC on TCP port 5434 and publishes them as read-only MQTT Discovery sensors. It sends no write or control commands. It is experimental and **not a safety device**. It has not yet been validated inside a Home Assistant Supervisor or against all twelve live values.

## Setup

1. Install and start an MQTT broker add-on (for example Mosquitto) and the MQTT integration.
2. Set `controller_host` to the IP address or hostname of the BHZ 2.0 display.
3. Start the add-on. The entities appear under the device **BRUNNER BHZ 2.0**.

## Options

| Option | Default | Description |
|---|---|---|
| `controller_host` | empty | Display address; required. If it is blank, the add-on stops with a configuration error. |
| `update_interval` | `300` | Poll interval in seconds (10–3600). Each poll creates a new TCP connection, performs a read-only login and reads twelve values. Keep the interval conservative. |

The minimum interval is a safety-oriented configuration limit, not a guarantee that every permitted polling frequency is harmless. No full-set live load validation has been done at 10 seconds.

Sensor values expire in Home Assistant after `expire_after` = max(30 s, 3 × `update_interval`) without a fresh value.

## MQTT and TLS

The broker's host, port, credentials and the `ssl` flag come from the Supervisor's MQTT service. You don't enter them here, and the add-on doesn't override them.

- `ssl: false` is the usual case. It means plain MQTT to the Mosquitto add-on on the same Home Assistant host, over the internal Supervisor network.
- `ssl: true` enables TLS. The broker's certificate must then be trusted by the container's CA trust store. Otherwise the connection fails and the add-on keeps retrying in the background.

If the broker is on another host or the network is not trusted, configure it to use TLS.

## Entities

- Temperatures (°C, one decimal place): outdoor S11, buffer top/middle/bottom S03–S05, combustion chamber T1, chimney T3, circulation return S10, circulation setpoint.
- Warm-water volume flow T2 (L/min, raw ÷ 10).
- Pump outputs A07/A03 as enum sensors: raw 0 = `Aus`, raw 1 = `Ein`. Any other raw value is shown as `Unbekannt` and is never interpreted as on.

## Availability

- **Unavailable handling:** one failed controller poll is treated as a transient blip: the last good state and `online` availability remain until recovery or the configured `expire_after`. Two consecutive failed polls publish `offline`. This can delay explicit `unavailable` by one extra interval; a real transport failure still expires state after the configured timeout.
- If the broker connection is lost, the add-on reconnects automatically. It then republishes the discovery configs, the last values and the availability state.
- A configuration error or crash stops the add-on instead of restarting it in a loop. Check the log, fix the cause, then start the add-on again.

## Known limitations / open points

- **Sensor sentinel values:** the firmware may use special raw values (for example for an open or shorted probe). There is no live/test evidence for them, so these values are currently published as normal numbers. No sentinel filtering has been guessed.
- **Phase/status semantics:** `3.5.0.20` is an EOS burn phase. This is distinct from the BHZ node-2 `S12 Kachelofen/Kessel` temperature and from EOS `T3` (named `Schornstein` in the firmware metadata).
- **Error bitfields:** `3.5.0.27–.30` are not included in this version; when an error bit appears, compare it with the display before decoding and adding a human-readable mapping.
- Only `amd64` has been built and tested.
- This add-on has been run under a Home Assistant Supervisor on the user's installation (version 0.1.9). Version 0.1.11, with the burn-phase entity, has not yet been installed or validated there.
