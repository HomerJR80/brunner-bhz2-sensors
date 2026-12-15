# BRUNNER BHZ 2.0 Sensors — read-only Home Assistant add-on

A small Home Assistant add-on that reads eleven user-confirmed read-only telemetry values from the BRUNNER BHZ 2.0 display over GECAN TCP/RPC (port 5434) and publishes sensor-only MQTT Discovery entities.

Fixed allowlist:
- Outdoor temperature S11 (`2.2.0.16`)
- Buffer top S03 (`2.2.0.8`)
- Buffer middle S04 (`2.2.0.9`)
- Buffer bottom S05 (`2.2.0.10`)
- Combustion chamber T1 (`3.3.0.0`)
- Chimney T3 (`3.3.0.2`)
- Warm-water circulation pump output A07 (`2.3.0.6`)
- Warm-water loading pump output A03 (`2.3.0.2`)
- Circulation return temperature S10 (`2.2.0.15`)
- Circulation temperature setpoint (`2.6.0.23`)
- Warm-water volume-flow signal T2 (`2.2.0.1`)

The initial build contains no arbitrary parameter tuples, RPC setters, service-level RPCs, TCP/5433 broadcast client, command topics, or Home Assistant Core API access. A read-only GECAN RPC request can still cause network/CAN/cache activity. Do not use this add-on for safety interlocks or combustion control.

## Status

Experimental prototype. Locally, 17 unit/simulation/mock-broker tests have passed and an AMD64 container image has built. The built image's MQTT client was exercised against an isolated mock broker. It has **not** been run inside a Home Assistant Supervisor and has not been validated through this collector against all eleven live telemetry values.

## Supported platforms

`amd64`. Other architectures are not advertised until they have been built and tested.

## Requirements

- Home Assistant OS or Supervised with Add-on Supervisor.
- Verified target: Home Assistant OS 18.4, Core 2026.12.2, Supervisor 2026.12.2 on amd64.
- BRUNNER BHZ 2.0 display reachable from the add-on container on TCP 5434.
- A Supervisor MQTT provider registered with `mqtt:need` (the Mosquitto broker is present on the verified target).
- The live-tested firmware/library combination. The protocol reference is unofficial reverse engineering; vendor compatibility is not guaranteed.

## Configuration

| Option | Default | Description |
|---|---|---|
| `controller_host` | empty | IP or hostname of the BHZ 2.0 display; required. The empty distributable default prevents accidental startup until configured. |
| `update_interval` | `300` seconds (default) | Poll interval; allowed range 1–3600 seconds. A 1-second interval may cause sustained network/CAN/cache activity; use only after considering the load measured for your own installation. |

The add-on declares `mqtt:need`; a Supervisor MQTT provider is required. Host, port and credentials are retrieved through Supervisor service discovery and are not entered in add-on options.
- MQTT TLS uses the Supervisor-reported `ssl` flag; certificate verification uses the container trust store.

## Install from this repository

The repository layout is one add-on folder beside root `repository.yaml`:

```
repository.yaml
brunner_bhz2_sensors/
  config.yaml
  Dockerfile
  README.md
  options.json
  build.yaml
  app/collector.py
  app/test_collector.py
  rootfs/etc/services.d/brunner-sensors/run
```

After adding the app repository in HA, set `controller_host` to the display IP. The source default is 1 second, but the previous configured 300 seconds may be safer as a starting value: the BHZ test measured a 1-second cadence with four getters per poll, not the current eleven-value poll set, and it does not prove that sustained 1-second polling is harmless. Set the interval deliberately after reviewing load/behavior. Existing installation options and entity IDs are not changed by editing this source; install/update the app separately to apply new defaults.

## Security / data flow

- App requests only version (`0x00`), level-1 read login (`0x05`), and fixed getter (`0x3B`) operations.
- App aborts with a clear error if `controller_host` is blank or whitespace, if the granted security level is not exactly 1, or if the GECAN API version is unexpected.
- The fixed allowlist contains the six original confirmed temperatures plus the five confirmed/read-only warm-water and circulation values listed above. The disconnected DHW temperature probe S09 is intentionally excluded.
- Pump outputs are published as enum sensors (`Aus`/`Ein`), not control switches. Polling only calls the generic getter; no setter or output command is used.
- The warm-water volume-flow T2 value follows the export's factor 10 (`raw / 10` L/min). It is an impulse/flow signal and may be zero when there is no draw.
- No privileged mode, host networking, host devices, custom Linux capabilities, ports, SSH/Telnet, or HA Core/Supervisor admin API access is requested. Network access is limited by implementation to the configured controller TCP/5434 and Supervisor-discovered MQTT broker.
- Configuration and source contain no vendor firmware, the full parameter XML, or private credentials. The level-1 protocol key is publicly documented in an unofficial community reference, not a user secret.
- Reads generate RPC traffic and may lead to CAN/cache reads. Use a conservative interval and do not reduce below the schema minimum without reviewing load/behavior.
- Friendly names omit the repeated BRUNNER prefix. MQTT Discovery sets explicit `default_entity_id` values for all eleven entities (for example `sensor.brunner_bhz_2_0_aussentemperatur_s11`). Home Assistant only uses `default_entity_id` when first registering the stable `unique_id`; it does not rename an already registered entity. Keep `unique_id` unchanged. If deleting old entities in HA, remove their retained MQTT Discovery config messages too; otherwise old entities may be rediscovered. This add-on does not delete or modify retained old discovery topics.
- Failed polling marks all sensors unavailable after the first failed poll. A crash is reported unavailable via the MQTT Last Will; normal shutdown also publishes offline.

## Development checks

Run the complete local tests:

```
python3 -m unittest discover -s app -p 'test_*.py' -v
```

Build locally for AMD64 using Docker:

```
docker build --build-arg BUILD_ARCH=amd64 --build-arg BUILD_VERSION=0.1.6 -t local/brunner-bhz2-sensors:0.1.6 .
```

The MQTT mock test uses host networking only for its local test container to connect to a mock broker bound on loopback; this is not enabled for the add-on runtime. Never point offline tests at the real appliance. No live query through the add-on or HA Supervisor validation has been performed.

## License / attribution

No license has been selected for the newly written collector yet. The GECAN wire protocol and read-only access method are based on public, unofficial reverse-engineering notes. Before public release, select a license for our code and ensure all included material is independently authored and distributable.
