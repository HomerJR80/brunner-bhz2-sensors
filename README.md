# BRUNNER BHZ2 Home Assistant add-on repository

Contains the experimental read-only GECAN RPC collector for seventeen fixed BHZ 2.0 telemetry and status values. See `brunner_bhz2_sensors/README.md` for configuration, entities and limitations.

The collector only calls fixed read getters and publishes MQTT Discovery sensors. It is not a safety or combustion control interface.

## Installation

1. In Home Assistant: Settings → Add-ons (Apps) → Add-on Store → ⋮ → Repositories.
2. Add `https://github.com/HomerJR80/brunner-bhz2-sensors`.
3. Install the add-on **BHZ 2.0 Sensoren**, set `controller_host` to the display IP, and start it.
