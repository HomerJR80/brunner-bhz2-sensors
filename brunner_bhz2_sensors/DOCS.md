# BHZ 2.0 Sensoren

This add-on reads eleven fixed telemetry values from a BRUNNER BHZ 2.0 display (GECAN RPC, TCP 5434) and publishes them as read-only MQTT Discovery sensors. It sends no write or control commands. It is experimental and **not a safety device**.

## Setup

1. Install and start an MQTT broker add-on (for example Mosquitto) and the MQTT integration.
2. Set `controller_host` to the IP address or hostname of the BHZ 2.0 display.
3. Start the add-on. The entities appear under the device **BRUNNER BHZ 2.0**.

## Options

| Option | Default | Description |
|---|---|---|
| `controller_host` | empty | Display address; required. If it is blank, the add-on stops with a configuration error. |
| `update_interval` | `300` | Poll interval in seconds (10–3600). Each poll creates a new TCP connection, performs a read-only login and reads eleven parameters. Keep the interval conservative. |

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

- If the controller is unreachable, all sensors become unavailable after the first failed poll. Retries back off from 5 s up to 300 s.
- If the broker connection is lost, the add-on reconnects automatically. It then republishes the discovery configs, the last values and the availability state.
- A configuration error or crash stops the add-on instead of restarting it in a loop. Check the log, fix the cause, then start the add-on again.

## Known limitations / open points

- **Sensor sentinel values:** the firmware may use special raw values (for example for an open or shorted probe). There is no live/test evidence for them, so these values are currently published as normal numbers. No sentinel filtering has been guessed.
- **Login at the hour boundary:** the level-1 key is derived from the current UTC hour. A clock offset or a poll right at the hour change could cause a refused login. There is no live/test evidence for this, so no extra retry with the neighbouring hour was added. Such a poll simply fails and the normal backoff applies.
- Only `amd64` has been built and tested. The add-on has not yet been validated inside a Home Assistant Supervisor or against all eleven live values.
