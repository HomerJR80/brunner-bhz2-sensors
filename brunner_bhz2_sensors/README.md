# BRUNNER BHZ 2.0 Sensors — read-only Home Assistant add-on

This add-on reads seventeen fixed telemetry/status values, including four raw EOS error bitfields, from the BRUNNER BHZ 2.0 display over GECAN TCP/RPC (port 5434). It publishes sensor-only MQTT Discovery entities. For each error bitfield, the entity state is the raw decimal word; attributes include its hexadecimal form and zero-based set-bit positions. Bit positions are not assigned error meanings.

Fixed allowlist (seventeen entities):
- Outdoor temperature S11 (`2.2.0.16`)
- Buffer top S03 (`2.2.0.8`)
- Buffer middle S04 (`2.2.0.9`)
- Buffer bottom S05 (`2.2.0.10`)
- Kachelofen/Kessel S12 (`2.2.0.17`)
- Combustion chamber T1 (`3.3.0.0`)
- Chimney T3 (`3.3.0.2`)
- Warm-water circulation pump output A07 (`2.3.0.6`)
- Warm-water loading pump output A03 (`2.3.0.2`)
- Circulation return temperature S10 (`2.2.0.15`)
- Circulation temperature setpoint (`2.6.0.23`)
- Warm-water volume-flow signal T2 (`2.2.0.1`)
- Combustion phase enum (`3.5.0.20`)
- EOS error bitfields 1–4 (`3.5.0.27`–`3.5.0.30`): raw value plus attributes containing the hexadecimal word and a list of zero-based bit positions that are set. The position list is informational; no bit-to-error descriptions have been inferred or added.

The initial build contains no arbitrary parameter tuples, RPC setters, service-level RPCs, TCP/5433 broadcast client, command topics, or Home Assistant Core API access. A read-only GECAN RPC request can still cause network/CAN/cache activity. Do not use this add-on for safety interlocks or combustion control.

## Status

`python3 -m unittest discover -s app -p 'test_*.py' -v` has passed (69 tests) and the add-on image built as `local/brunner-bhz2-sensors:0.1.18`. The image's MQTT client was tested against an isolated mock broker. Version 0.1.18, with the Kachelofen/Kessel sensor and the burn-phase fix, has not yet been installed or validated under the live Supervisor.

## Supported platforms

`amd64`. Other architectures are not advertised until they have been built and tested.

## Requirements

- Home Assistant OS or Supervised with Add-on Supervisor.
- Observed on this installation: Home Assistant OS 18.4, Core 2026.12.2 and Supervisor 2026.12.2 on amd64; add-on 0.1.9 was running and publishing sensor states. Version 0.1.18 has not yet been installed or validated on the live Supervisor.
- BRUNNER BHZ 2.0 display reachable from the add-on container on TCP 5434.
- A Supervisor MQTT provider registered with `mqtt:need` (for example, Mosquitto).
- The live-tested firmware/library combination. The protocol reference is unofficial reverse engineering; vendor compatibility is not guaranteed.

## Configuration

| Option | Default | Description |
|---|---|---|
| `controller_host` | empty | IP or hostname of the BHZ 2.0 display; required. The empty distributable default prevents accidental startup until configured. |
| `update_interval` | `300` | Poll interval in seconds; allowed range 10–3600. Each poll creates a fresh TCP connection/login and reads seventeen values, so keep the interval conservative. |
| `display_message` | empty | Optional display-message note copied into the local diagnostic log for correlation. Set it before a poll when recording an observed error. It is not read from the appliance. |

The add-on declares `mqtt:need`; a Supervisor MQTT provider is required. Host, port and credentials are retrieved through Supervisor service discovery and are not entered in add-on options.
MQTT TLS follows the Supervisor-reported `ssl` flag; the add-on does not override it. `ssl: false` is the usual case for the Mosquitto add-on on the same Home Assistant host (internal Supervisor network). With `ssl: true` the broker certificate must be trusted by the container's CA trust store. See `DOCS.md`.

Sensor values expire in Home Assistant after `expire_after` = max(30 s, 3 × `update_interval`) without a fresh value.

## Install from this repository

The repository layout is one add-on folder beside root `repository.yaml`:

```
repository.yaml
brunner_bhz2_sensors/
  config.yaml
  Dockerfile
  .dockerignore
  README.md
  DOCS.md
  CHANGELOG.md
  requirements.txt
  app/collector.py
  app/test_*.py
  rootfs/etc/services.d/brunner-sensors/run
  rootfs/etc/services.d/brunner-sensors/finish
```

There is no `options.json` in the repository: the Supervisor writes the configured options to `/data/options.json` inside the container at runtime.

After adding the app repository in HA, set `controller_host` to the display IP. The default interval is 300 seconds; the minimum is 10 seconds. This is a protective configuration limit, not a guarantee that every permitted interval is harmless; the available 1-second test used four getters per poll, not the current seventeen-value poll set. Review load/behavior before choosing a short interval. Existing installation options and entity IDs are not changed by editing this source; install/update the app separately to apply new defaults. The add-on adds four getter requests per poll, increasing live read traffic; this additional load has not been measured on the controller. It retains a local rolling diagnostic log at `/data/error_bitfields.jsonl` (up to 1 MiB): a row is written only when the raw values change, plus an hourly heartbeat; every change is also printed to the add-on log, so it is visible in the Home Assistant UI without file access. The optional `display_message` note is supplied manually and the add-on does not read display text.

## Security / data flow

- App requests only version (`0x00`), level-1 read login (`0x05`), and fixed getter (`0x3B`) operations.
- App stops with a fatal configuration error if `controller_host` is blank or whitespace. If the granted security level is not exactly 1 or the GECAN API version is unexpected, it logs an error, reads no parameters in that poll, marks the sensors unavailable and retries with backoff.
- The fixed allowlist contains the temperature, warm-water, pump-output, phase and diagnostic values listed in `README.md`. The disconnected DHW temperature probe S09 is intentionally excluded.
- Pump outputs are published as enum sensors, not control switches: raw low 16 bits 0 = `Aus`, 1 = `Ein`, any other value = `Unbekannt` (never guessed as on). Polling only calls the generic getter; no setter or output command is used.
- The warm-water volume-flow T2 value follows the export's factor 10 (`raw / 10` L/min). It is an impulse/flow signal and may be zero when there is no draw.
- No privileged mode, host networking, host devices, custom Linux capabilities, ports, SSH/Telnet, or HA Core/Supervisor admin API access is requested. Network access is limited by implementation to the configured controller TCP/5434 and Supervisor-discovered MQTT broker.
- Configuration and source contain no vendor firmware, the full parameter XML, or private credentials. The level-1 protocol key is publicly documented in an unofficial community reference, not a user secret.
- Reads generate RPC traffic and may lead to CAN/cache reads. Use a conservative interval; review load/behavior before using short intervals.
- Friendly names omit the repeated BRUNNER prefix. MQTT Discovery sets explicit `default_entity_id` values for all seventeen entities (for example `sensor.brunner_bhz_2_0_aussentemperatur_s11`). Home Assistant only uses `default_entity_id` when first registering the stable `unique_id`; it does not rename an already registered entity. Keep `unique_id` unchanged. If deleting old entities in HA, remove their retained MQTT Discovery config messages too; otherwise old entities may be rediscovered. This add-on does not delete or modify retained old discovery topics.
- **Unavailable handling:** one failed poll is treated as transient: the last good state remains published through `expire_after` and `offline` is announced after two consecutive failed polls. This delays explicit unavailability by one interval. A successful recovery immediately republishes the current values and `online`.

## Availability and failure behavior

- **MQTT reconnect:** after every (re)connect to the broker, the collector republishes the discovery configs and then the retained availability. If the last controller poll succeeded, it republishes those values and then `online`, overriding the broker's retained Last Will `offline` without waiting for the next poll; otherwise it publishes `offline`. New publishes are not queued by the collector while disconnected. Paho may still retry an in-flight QoS 1 message if the connection fails before its acknowledgement; the reconnect resync republishes the current discovery/state and availability afterward.
- **Broker unreachable:** the initial connect and later reconnects are retried in the background (1 s doubling up to 120 s). The process does not exit.
- **Controller unreachable or protocol error:** the next poll is delayed 5 s, 10 s, 20 s … up to 300 s after consecutive failures, but never shorter than `update_interval`. The first successful poll restores the configured interval and `online`.
- **Fatal configuration** (blank `controller_host`, invalid `update_interval`, unreadable options, missing MQTT service): the collector exits with code 78. The S6 `finish` script then stops the add-on instead of restarting it; fix the configuration and start the add-on again. If the Supervisor's MQTT service is not yet available at startup, the run script retries for about three minutes (5, 10, 20, 40, 60, 60 s) before giving up the same way.
- **Unexpected crash** (any other non-zero exit): the add-on is likewise stopped rather than restarted in a loop; the reason is in the add-on log. Supervisor/operator restart is then required.

## Development checks

Run the complete local tests:

```
python3 -m unittest discover -s app -p 'test_*.py' -v
```

Build locally for AMD64 using Docker:

```
docker build --build-arg BUILD_ARCH=amd64 --build-arg BUILD_VERSION=0.1.18 -t local/brunner-bhz2-sensors:0.1.18 .
```

Build the image before running the suite: the image tests use that exact tag. `.dockerignore` keeps tests, caches and temporary options out of the image, and the host tests bind-mount `app/` instead. CI (`.github/workflows/ci.yaml`) runs Ruff, ShellCheck, Hadolint, the add-on linter, image build and this suite.

The MQTT mock test uses host networking only for its local test container to connect to a mock broker bound on loopback; this is not enabled for the add-on runtime. Never point offline tests at the real appliance. No live query through the add-on or HA Supervisor validation has been performed.

## License

The original source code authored for this project is licensed under the MIT License; see the repository-root `LICENSE` file. The license covers only those original contributions and does not grant rights to third-party materials, data, names or trademarks.

## Development note

This project was developed with the assistance of AI coding tools. The maintainer defines requirements and is responsible for reviewing, testing and maintaining the project.

## Third-party components and device metadata

The build installs `paho-mqtt` 2.2.0 as a third-party dependency. It is separately licensed under the Eclipse Public License 2.0 or the Eclipse Distribution License 1.0; see the upstream license notices. The dependency is not relicensed under this project's MIT License. The container is also based on the Home Assistant base image and includes its runtime components (including Alpine Linux, Python, S6-overlay and Bashio), each under its own license; consult the upstream image and component notices for their terms.

Sensor parameter addresses, scaling factors and labels are technical interoperability metadata; some were identified from parameter descriptions distributed with BRUNNER firmware. No BRUNNER firmware or original vendor XML files are included or redistributed. This project claims no ownership of third-party data or protocol information and grants no rights in third-party materials.

This is an independent, unofficial interoperability project. It is not affiliated with, endorsed or supported by BRUNNER GmbH, Home Assistant or Nabu Casa. Product and project names are used only to describe compatibility.

The add-on sends read requests but no write or control commands. Read-only access may still cause network, CAN-bus or cache activity. This experimental software is not a safety device and must not be relied on for combustion control, overheating protection, carbon-monoxide detection, fire safety or other safety-critical functions. It is provided without warranty; see `LICENSE`.
