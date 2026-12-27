# Changelog

## 0.1.20 - 2026-12-27

- Fixed the burn-phase entity staying unavailable: the discovery payload no longer sends `suggested_display_precision` for text sensors, which made Home Assistant treat the phase text as an invalid numeric value.

## 0.1.19 - 2026-12-27

- Buffer entity friendly names reordered to `Pufferspeicher S03 oben`, `Pufferspeicher S04 Mitte`, `Pufferspeicher S05 unten` so they sort by sensor number in the overview (entity IDs unchanged).

## 0.1.18 - 2026-12-27

- Added the Kachelofen/Kesselfühler S12 (`2.2.0.17`) as the seventeenth fixed allowlist entry.
- Fixed the burn-phase discovery: it is now published as a plain text sensor instead of a restricted enum with pump options, which made Home Assistant reject valid phases (displayed as "Unbekannt").

## 0.1.17 - 2026-12-27

- Base image bumped to `ghcr.io/home-assistant/base-python:3.15-alpine3.24` and CI host Python aligned to 3.15 (supersedes Dependabot PR #3); Ruff target raised accordingly.

## 0.1.16 - 2026-12-27

- Error-bitfield history is now written on change plus an hourly heartbeat instead of on every poll; unchanged values no longer rewrite the file (reduces SD-card wear and keeps the history relevant).
- Every change of the raw values is additionally printed to the add-on log (visible in the Home Assistant UI) with raw, hex and set-bit positions.
- Documented the startup semantics of the `display_message` note and the write strategy in README/DOCS.
- Burn-phase default entity id dropped the misleading `_t3` suffix; SIGKILL exits are now logged by the finish script.

## 0.1.15 - 2026-12-27

- Out-of-range EOS error-bitfield values now affect only that one entity: the raw word is logged (hex), its state publish is skipped and the entity expires; the other fifteen sensors stay online instead of a whole-poll failure.
- Sanitized the optional `display_message` note (invalid Unicode replaced, non-strings ignored) and moved record encoding into the logger's guarded write path so diagnostics can never fail a poll.
- Fixed mock-broker test assertions to be resilient to reconnect/resync timing, aligned README/DOCS version strings to 0.1.15 and removed the dead `error_log_dir` test option.
- Isolated test log writes in temporary directories so host test runs never write `/data`.

## 0.1.14 - 2026-12-27

- Improved the mock-broker test so it verifies actual outbound Discovery publishes; the mock broker itself does not model MQTT subscriptions.
- Added transactional, size-capped JSONL logging of valid bitfield snapshots at `/data/error_bitfields.jsonl`; each poll records the user-entered display note and UTC timestamp. A record exceeding the cap is discarded; failed replace retains the prior file.

## 0.1.13 - 2026-12-27

- Added the optional manual `display_message` context field to add-on options. The collector stores a UTC-timestamped snapshot of valid bitfield raw/hex/set-bit data to `/data/error_bitfields.jsonl` each successful poll; persistent history is capped at 1 MiB with atomic pruning. The note is not read from the device and no error meanings are decoded.
- Tightened all four bitfield validations: check the complete 32-bit RPC result against firmware metadata range 0–32767; reject out-of-range values, booleans and non-integer helper input instead of masking.

## 0.1.12 - 2026-12-27

- Added the read-only EOS burn-phase enum sensor at `3.5.0.20`, decoded using the firmware phase labels; unknown codes remain explicit.
- Added four fixed read-only EOS diagnostic bitfield sensors (`3.5.0.27`–`.30`) with raw value and set-bit attributes. Values outside firmware metadata range 0–32767 are rejected rather than masked.
- Added a bounded JSONL history in `/data/error_bitfields.jsonl` and an optional `display_message` note, to correlate the sampled raw fields with user-observed display messages.

## 0.1.10

- Removed the redundant `startup: application` setting flagged by the Home Assistant add-on linter.
- Updated Paho MQTT to 2.2.0 after reviewing the Dependabot update.
- Treat one failed poll as transient: retain the last good state through `expire_after`, and publish `offline` after two consecutive failed polls.
- Added read-only EOS burn-phase sensor `3.5.0.20` with firmware-documented enum labels; unknown values remain explicit.
- Revalidated release contents after the phase sensor addition: 56 local tests pass, and the amd64 image builds with the new sensor.
- Current package verification after the latest test/docs adjustments: 56 tests, image build, Ruff, ShellCheck and Hadolint all passed locally.

## 0.1.9

- Raised the minimum polling interval to 10 seconds; the previous 1-second setting opened a fresh TCP connection, logged in and read ten parameters every second before the burn-phase entity was added, and had no full-set live load validation.
- Corrected the README target to "intended"; Supervisor installation/runtime has not been verified.
- Added hadolint and Home Assistant add-on linting to CI, aligned host test Python with the image, declared Docker build arguments/metadata, and enabled Dependabot.

## 0.1.8

- Pump outputs: only raw 0/1 map to `Aus`/`Ein`. Any other value is now `Unbekannt` instead of `Ein`.
- `expire_after` is now max(30 s, 3 × `update_interval`), so short intervals no longer expire between polls.
- The production image no longer contains test files, Python caches or temporary test options (`.dockerignore`).
- Removed the obsolete `build.yaml` and a malformed duplicate `app/install-requirements.txt`.
- Added `DOCS.md` (including MQTT/TLS notes), CI (Ruff, ShellCheck, unit tests, image build and mock-broker test) and `ruff.toml`.

## 0.1.7

- MQTT: non-blocking connect with automatic reconnect. After a reconnect, discovery, last values and availability are republished.
- Controller polling backs off after failures (5 s up to 300 s).
- Fatal configuration errors exit with code 78. The S6 `finish` script stops the add-on instead of restart-looping.
- The MQTT service lookup is retried for about 3 minutes at startup.
- Added MIT license, AI-assistance notice, and third-party, data, trademark and safety notes.

## 0.1.6

- Allowed a 1-second minimum `update_interval` (subsequently raised to 10 seconds in 0.1.9).

## 0.1.5

- Version bump for the DHW sensors.

## 0.1.4

- Added DHW circulation telemetry: pumps A07/A03, circulation return S10, circulation setpoint and volume flow T2.

## 0.1.3

- Added confirmed BHZ 2.0 sensors and explicit `default_entity_id` values.

## 0.1.0

- First experimental release: read-only GECAN RPC collector with MQTT Discovery.
