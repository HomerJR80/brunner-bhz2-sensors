import datetime
import hashlib
import json
import logging
import os
import signal
import socket
import struct
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any

LOG = logging.getLogger("brunner_sensors")
RPC_PORT = 5434
RPC_VERSION = 0x00
RPC_LOGIN = 0x05
RPC_GET_PARAMETER = 0x3B
READ_ONLY_SECRET = "66hFy68V_read_L2KjkB3y"  # Publicly documented GECAN level-1 key.

OPTIONS_PATH = os.environ.get("BRUNNER_OPTIONS_PATH", "/data/options.json")
DEVICE_ID = "brunner_bhz2"
AVAILABILITY_TOPIC = f"{DEVICE_ID}/status"
PUMP_KEYS = {"dhw_circulation_pump_a07", "dhw_loading_pump_a03"}
# Pump outputs: only raw low16 0/1 are confirmed. Anything else is reported as
# unknown instead of being guessed as "on".
PUMP_STATES = {0: "Aus", 1: "Ein"}
PUMP_UNKNOWN = "Unbekannt"
PUMP_OPTIONS = [*PUMP_STATES.values(), PUMP_UNKNOWN]
BURN_PHASES = {
    0: "Keine Meldung",
    1: "Ofentür offen",
    2: "Stufe 1 - Anheizen",
    3: "Stufe 2 - Abbrand",
    4: "Stufe 3 - Abbrand",
    5: "Stufe 4 - Ausbrand",
    6: "Stufe 5 - Glut",
    7: "Ruhe",
    8: "Pellet: Zündung",
    9: "Pellet: Abbrand",
    10: "Pellet: Ausbrand",
    11: "Pellet: beendet",
}
MIN_EXPIRY = 30  # Seconds; keeps HA from expiring values between short polls.

# Exit codes understood by rootfs/etc/services.d/brunner-sensors/finish.
EXIT_CONFIG = 78  # EX_CONFIG: fatal configuration error; never restart.

# Controller poll backoff after consecutive failures: 5 s, 10 s, 20 s ... capped
# at 300 s, but never faster than the configured interval.
POLL_BACKOFF_BASE = 5
POLL_BACKOFF_MAX = 300
OFFLINE_AFTER_FAILURES = 2
MQTT_RECONNECT_MAX_DELAY = 120
ERROR_LOG_DIR = os.environ.get("BRUNNER_ERROR_LOG_DIR", "/data")
WAIT_SLICE = 1.0  # Main loop wake-up granularity for reconnect resync and stop.


@dataclass(frozen=True)
class Sensor:
    address: tuple[int, int, int, int]
    key: str
    name: str
    unit: str
    divisor: int
    signed16: bool = True
    default_entity_id: str = ""
    device_class: str = "temperature"
    state_class: str = "measurement"
    suggested_display_precision: int = 1
    bitfield: bool = False


# Fixed allowlist only. No config option accepts arbitrary parameter addresses.
SENSORS = (
    Sensor((2, 2, 0, 16), "outdoor_temperature_s11", "Außentemperatur S11", "°C", 10,
           default_entity_id="sensor.brunner_bhz_2_0_aussentemperatur_s11"),
    Sensor((2, 2, 0, 8), "buffer_top_s03", "Pufferspeicher S03 oben", "°C", 10,
           default_entity_id="sensor.brunner_bhz_2_0_pufferspeicher_oben_s03"),
    Sensor((2, 2, 0, 9), "buffer_middle_s04", "Pufferspeicher S04 Mitte", "°C", 10,
           default_entity_id="sensor.brunner_bhz_2_0_pufferspeicher_mitte_s04"),
    Sensor((2, 2, 0, 10), "buffer_bottom_s05", "Pufferspeicher S05 unten", "°C", 10,
           default_entity_id="sensor.brunner_bhz_2_0_pufferspeicher_unten_s05"),
    Sensor((3, 3, 0, 0), "combustion_temperature_t1", "Brennraumtemperatur T1", "°C", 10,
           default_entity_id="sensor.brunner_bhz_2_0_brennraumtemperatur_t1"),
    Sensor((3, 3, 0, 2), "chimney_temperature_t3", "Schornsteintemperatur T3", "°C", 10,
           default_entity_id="sensor.brunner_bhz_2_0_schornsteintemperatur_t3"),
    Sensor((2, 3, 0, 6), "dhw_circulation_pump_a07", "Warmwasser-Zirkulationspumpe A07", "", 1,
           default_entity_id="sensor.brunner_bhz_2_0_warmwasser_zirkulationspumpe_a07",
           device_class="enum", state_class="", suggested_display_precision=0),
    Sensor((2, 3, 0, 2), "dhw_loading_pump_a03", "Warmwasser-Ladepumpe A03", "", 1,
           default_entity_id="sensor.brunner_bhz_2_0_warmwasser_ladepumpe_a03",
           device_class="enum", state_class="", suggested_display_precision=0),
    Sensor((2, 2, 0, 15), "dhw_circulation_return_s10", "Warmwasser-Zirkulationsrücklauf S10", "°C", 10,
           default_entity_id="sensor.brunner_bhz_2_0_warmwasser_zirkulationsruecklauf_s10"),
    Sensor((2, 6, 0, 23), "dhw_circulation_setpoint", "Warmwasser-Zirkulation Solltemperatur", "°C", 10,
           default_entity_id="sensor.brunner_bhz_2_0_warmwasser_zirkulation_solltemperatur"),
    Sensor((2, 2, 0, 1), "dhw_flow_t2", "Warmwasser-Volumenstrom T2", "L/min", 10,
           default_entity_id="sensor.brunner_bhz_2_0_warmwasser_volumenstrom_t2",
           device_class="volume_flow_rate", state_class="measurement", suggested_display_precision=1),
    Sensor((2, 2, 0, 17), "kachelofen_kessel_s12", "Kachelofen-/Kesselfühler S12", "°C", 10,
           default_entity_id="sensor.brunner_bhz_2_0_kachelofen_kesselfuehler_s12"),
    Sensor((3, 5, 0, 20), "burn_phase", "Abbrandphase", "", 1,
           default_entity_id="sensor.brunner_bhz_2_0_abbrandphase",
           device_class="", state_class="", suggested_display_precision=0),
    Sensor((3, 5, 0, 27), "eos_error_bitfield_1", "EOS Fehlerbitfeld 1 (3.5.0.27)", "", 1,
           signed16=False, default_entity_id="sensor.brunner_bhz_2_0_eos_fehlerbitfeld_1",
           device_class="", state_class="", suggested_display_precision=0, bitfield=True),
    Sensor((3, 5, 0, 28), "eos_error_bitfield_2", "EOS Fehlerbitfeld 2 (3.5.0.28)", "", 1,
           signed16=False, default_entity_id="sensor.brunner_bhz_2_0_eos_fehlerbitfeld_2",
           device_class="", state_class="", suggested_display_precision=0, bitfield=True),
    Sensor((3, 5, 0, 29), "eos_error_bitfield_3", "EOS Fehlerbitfeld 3 (3.5.0.29)", "", 1,
           signed16=False, default_entity_id="sensor.brunner_bhz_2_0_eos_fehlerbitfeld_3",
           device_class="", state_class="", suggested_display_precision=0, bitfield=True),
    Sensor((3, 5, 0, 30), "eos_error_bitfield_4", "EOS Fehlerbitfeld 4 (3.5.0.30)", "", 1,
           signed16=False, default_entity_id="sensor.brunner_bhz_2_0_eos_fehlerbitfeld_4",
           device_class="", state_class="", suggested_display_precision=0, bitfield=True),
)
SENSOR_BY_ADDRESS = {sensor.address: sensor for sensor in SENSORS}


class ProtocolError(Exception):
    """Malformed or unexpected GECAN RPC response."""


class RPCClient:
    def __init__(self, host: str, timeout: float = 5.0, sock: Any = None):
        self.host = host
        self.timeout = timeout
        self.sock = sock
        self.version = ""
        self.security_level = 0

    @staticmethod
    def frame(rpc: int, payload: bytes = b"") -> bytes:
        if not 0 <= rpc <= 255 or len(payload) > 255:
            raise ValueError("RPC id/payload out of range")
        checksum = (rpc + len(payload) + sum(payload)) & 0xFF
        return bytes((rpc, len(payload))) + payload + bytes((checksum,))

    @staticmethod
    def decode_frame(expected_rpc: int, header: bytes, tail: bytes) -> bytes:
        if len(header) != 2:
            raise ProtocolError("short RPC header")
        rpc, length = header
        if rpc != expected_rpc:
            raise ProtocolError(f"unexpected RPC response id {rpc:#x}")
        if len(tail) != length + 1:
            raise ProtocolError("RPC response length mismatch")
        payload, checksum = tail[:-1], tail[-1]
        if checksum != ((rpc + length + sum(payload)) & 0xFF):
            raise ProtocolError("RPC response checksum mismatch")
        return payload

    def __enter__(self) -> "RPCClient":
        if self.sock is None:
            self.sock = socket.create_connection((self.host, RPC_PORT), timeout=self.timeout)
            self.sock.settimeout(self.timeout)
        return self

    def __exit__(self, *_: object) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def _recv_exact(self, count: int) -> bytes:
        if self.sock is None:
            raise RuntimeError("RPC socket not open")
        buf = bytearray()
        while len(buf) < count:
            part = self.sock.recv(count - len(buf))
            if not part:
                raise ConnectionError("controller closed RPC socket")
            buf.extend(part)
        return bytes(buf)

    def call(self, rpc: int, payload: bytes = b"") -> bytes:
        if self.sock is None:
            raise RuntimeError("RPC socket not open")
        self.sock.sendall(self.frame(rpc, payload))
        header = self._recv_exact(2)
        if header[1] > 128:
            raise ProtocolError("RPC response exceeds size limit")
        tail = self._recv_exact(header[1] + 1)
        return self.decode_frame(rpc, header, tail)

    def login_read_only(self) -> str:
        version_data = self.call(RPC_VERSION)
        self.version = version_data.split(b"\0", 1)[0].decode("ascii", "replace")
        if not self.version.startswith("libgecan-1"):
            raise ProtocolError(f"unsupported GECAN API version {self.version!r}")
        hour = datetime.datetime.now(datetime.timezone.utc).strftime("%Y_%m_%d_%H")
        key = hashlib.sha1(f"libgecan-1_{READ_ONLY_SECRET}_{hour}".encode()).hexdigest().encode() + b"\0"
        reply = self.call(RPC_LOGIN, key)
        if len(reply) != 4:
            raise ProtocolError("invalid login response length")
        self.security_level = struct.unpack(">I", reply)[0]
        if self.security_level != 1:
            raise ProtocolError(f"refusing security level {self.security_level}; expected read-only level 1")
        return self.version

    def read_parameter(self, address: tuple[int, int, int, int]) -> tuple[int, float]:
        sensor = SENSOR_BY_ADDRESS.get(address)
        if sensor is None:
            raise ValueError("parameter is not in the fixed read-only allowlist")
        if self.sock is None:
            raise RuntimeError("RPC socket not open")
        node, module, instance, parameter = address
        request = bytes((node, module, instance, parameter >> 8, parameter & 0xFF))
        result = self.call(RPC_GET_PARAMETER, request)
        if len(result) != 4:
            raise ProtocolError("unexpected getter result length")
        raw = struct.unpack(">I", result)[0]
        if sensor.bitfield:
            try:
                encode_bitfield(raw)
            except ValueError as e:
                raise ProtocolError(f"invalid value for {sensor.key}: raw 0x{raw:08X} ({e})") from e
            return raw, float(raw)
        numeric = raw & 0xFFFF
        if sensor.signed16 and numeric >= 0x8000:
            numeric -= 0x10000
        return raw, numeric / sensor.divisor


class ConfigError(ValueError):
    """Fatal configuration problem; restarting cannot fix it."""


def load_options(path: str = OPTIONS_PATH) -> dict[str, Any]:
    # Supervisor writes add-on options as JSON; use standard library only.
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("add-on options must be a JSON object")
    interval = data.get("update_interval", 300)
    if not isinstance(interval, int) or isinstance(interval, bool) or not 10 <= interval <= 3600:
        raise ValueError("update_interval must be an integer between 10 and 3600 seconds")
    data["update_interval"] = interval
    return data


def mqtt_service() -> tuple[str, int, str | None, str | None, bool]:
    host = os.environ.get("MQTT_HOST")
    if not host:
        raise RuntimeError("MQTT service discovery unavailable (configure a Mosquitto add-on)")
    return host, int(os.environ.get("MQTT_PORT", "1883")), os.environ.get("MQTT_USERNAME"), os.environ.get("MQTT_PASSWORD"), os.environ.get("MQTT_SSL", "false").lower() == "true"


def next_poll_delay(interval: int, failures: int) -> float:
    """Seconds until the next controller poll; backs off on consecutive failures."""
    if failures <= 0:
        return interval
    backoff = min(POLL_BACKOFF_BASE * 2 ** min(failures - 1, 16), POLL_BACKOFF_MAX)
    return max(interval, backoff)


def mqtt_client(host: str, port: int, username: str | None, password: str | None, ssl: bool = False,
                on_connect=None):
    """Start a paho client in the background; never blocks or raises on broker outages.

    The initial connect and all reconnects are retried by paho's network thread with
    exponential backoff (1 s .. MQTT_RECONNECT_MAX_DELAY). `on_connect()` is invoked
    from that thread after every accepted CONNACK and must not publish itself.
    """
    try:
        import paho.mqtt.client as mqtt
    except ImportError as e:
        raise RuntimeError("paho-mqtt runtime dependency is missing") from e

    def handle_connect(client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            LOG.info("Connected to MQTT broker %s:%s", host, port)
            if on_connect is not None:
                on_connect()
        else:
            LOG.error("MQTT broker refused connection: %s", reason_code)

    def handle_disconnect(client, userdata, flags, reason_code, properties):
        LOG.warning("Disconnected from MQTT broker (%s); paho will reconnect", reason_code)

    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id="brunner_bhz2_sensors",
        protocol=mqtt.MQTTv311,
        clean_session=True,
    )
    client.on_connect = handle_connect
    client.on_disconnect = handle_disconnect
    if username:
        client.username_pw_set(username, password)
    if ssl:
        client.tls_set()
    client.will_set(AVAILABILITY_TOPIC, payload="offline", qos=1, retain=True)
    client.reconnect_delay_set(min_delay=1, max_delay=MQTT_RECONNECT_MAX_DELAY)
    client.connect_async(host, port, keepalive=30)
    client.loop_start()
    return client


def publish(client: Any, topic: str, payload: bytes, retain: bool = True) -> None:
    # Never hand messages to paho while disconnected: it would queue them and replay
    # stale values/availability after the reconnect, possibly after a newer "online".
    is_connected = getattr(client, "is_connected", None)
    if is_connected is not None and not is_connected():
        raise ConnectionError(f"MQTT not connected; not publishing {topic}")
    info = client.publish(topic, payload, qos=1, retain=retain)
    info.wait_for_publish(timeout=5)
    if not info.is_published():
        raise TimeoutError(f"MQTT publish timeout for {topic}")


def discovery_expiry(interval: int) -> int:
    """HA `expire_after`: three poll intervals, but never below MIN_EXPIRY seconds."""
    return max(MIN_EXPIRY, interval * 3)


def pump_state(raw: int) -> str:
    return PUMP_STATES.get(raw & 0xFFFF, PUMP_UNKNOWN)


def decode_burn_phase(raw: int) -> str:
    """Decode the documented EOS burn-phase enumeration without guessing unknown codes."""
    value = raw & 0xFFFF
    return BURN_PHASES.get(value, f"Unbekannt ({value})")


def encode_bitfield(raw: int) -> dict[str, Any]:
    """Validate the metadata's 15-bit error word, exposing raw data and set positions.

    Positions are numbered from zero at the least-significant bit. This is a
    representation of the raw field, not a decoded error-code list.
    """
    if not isinstance(raw, int) or isinstance(raw, bool) or not 0 <= raw <= 0x7FFF:
        raise ValueError("EOS error bitfield raw value must be an integer in the firmware's 15-bit range")
    return {
        "raw": raw,
        "hex": f"0x{raw:04X}",
        "set_bits": [bit for bit in range(15) if raw & (1 << bit)],
    }


def discovery_config(sensor: Sensor, device_id: str, availability_topic: str, expiry: int = 180) -> dict[str, Any]:
    config = {
        "name": sensor.name,
        "unique_id": f"{device_id}_{sensor.key}",
        **({"device_class": sensor.device_class} if sensor.device_class else {}),
        **({"state_class": sensor.state_class} if sensor.state_class else {}),
        "default_entity_id": sensor.default_entity_id,
        "state_topic": f"{device_id}/{sensor.key}/state",
        "availability_topic": availability_topic,
        "payload_available": "online",
        "payload_not_available": "offline",
        "expire_after": expiry,
        **({"unit_of_measurement": sensor.unit} if sensor.unit else {}),
        # A display precision implies a numeric sensor; text sensors such as the
        # burn phase must not carry it, or HA rejects their text states.
        **({"suggested_display_precision": sensor.suggested_display_precision}
           if (sensor.unit or sensor.device_class or sensor.bitfield) else {}),
        **({"options": PUMP_OPTIONS} if sensor.device_class == "enum" else {}),
        "device": {"identifiers": [device_id], "name": "BRUNNER BHZ 2.0", "manufacturer": "BRUNNER", "model": "BHZ 2.0"},
    }
    if sensor.bitfield:
        config["value_template"] = "{{ value_json.raw }}"
        config["json_attributes_topic"] = config["state_topic"]
    return config


class ErrorFieldLogger:
    """Persist bitfield snapshots on change (plus a heartbeat) and mirror changes to the log."""

    def __init__(self, directory: str, max_bytes: int = 1_048_576, heartbeat_seconds: int = 3600):
        self.path = os.path.join(directory, "error_bitfields.jsonl")
        self.max_bytes = max_bytes
        self.heartbeat_seconds = heartbeat_seconds
        self._last_signature = None
        self._last_logged_signature = None
        self._last_write_at = None
        self._pending = False
        self._last_warning = 0.0
        if max_bytes < 256:
            raise ValueError("error-bitfield log size limit must be at least 256 bytes")

    def record(self, timestamp: str, display_message: str, fields: dict[str, dict[str, Any]]) -> None:
        signature = tuple(sorted((key, spec["raw"]) for key, spec in fields.items()))
        changed = signature != self._last_signature
        now = time.monotonic()
        due = self._last_write_at is None or now - self._last_write_at >= self.heartbeat_seconds
        if changed and signature != self._last_logged_signature:
            LOG.info("Error bitfields changed: %s", self._describe(fields))
            self._last_logged_signature = signature
        if not (changed or due or self._pending):
            return
        if self._commit_record(timestamp, display_message, fields):
            self._last_signature = signature
            self._last_write_at = now
            self._pending = False

    @staticmethod
    def _describe(fields: dict[str, dict[str, Any]]) -> str:
        parts = []
        for key in sorted(fields):
            value = fields[key]
            raw = value.get("raw")
            hex_word = value.get("hex") or (f"0x{raw:04X}" if isinstance(raw, int) else "?")
            bits = value.get("set_bits") or []
            parts.append(f"{key}: {hex_word} bits[{','.join(str(bit) for bit in bits) or '-'}]")
        return "; ".join(parts)

    def _commit_record(self, timestamp: str, display_message: str, fields: dict[str, dict[str, Any]]) -> bool:
        try:
            safe_message = display_message if isinstance(display_message, str) else ""
            safe_message = safe_message.encode("utf-8", "replace").decode("utf-8")[:256]
            row = {"timestamp": timestamp, "display_message": safe_message, "fields": fields}
            encoded = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        except Exception as e:
            self._warn(f"could not encode error-bitfield history: {type(e).__name__}: {e}")
            return False
        if len(encoded) > self.max_bytes:
            self._warn("record exceeds retention cap; sample not stored")
            return False
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "rb") as f:
                previous = f.readlines()
        except FileNotFoundError:
            previous = []
        except OSError as e:
            self._warn(f"could not read error-bitfield history: {e}")
            return False
        lines = previous + [encoded]
        while sum(map(len, lines)) > self.max_bytes:
            lines.pop(0)
        temporary = f"{self.path}.tmp"
        try:
            with open(temporary, "wb") as f:
                f.writelines(lines)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, self.path)
        except OSError:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            self._warn("could not write error-bitfield history")
            return False
        return True

    def _warn(self, message: str) -> None:
        now = time.monotonic()
        if now - self._last_warning >= 300:
            LOG.warning("Error-bitfield history: %s", message)
            self._last_warning = now


def poll_controller(host: str) -> tuple[str, list[tuple[Sensor, bytes]], dict[str, dict[str, Any]]]:
    values: list[tuple[Sensor, bytes]] = []
    bitfields: dict[str, dict[str, Any]] = {}
    with RPCClient(host) as rpc:
        version = rpc.login_read_only()
        for sensor in SENSORS:
            try:
                raw, value = rpc.read_parameter(sensor.address)
            except ProtocolError as e:
                if not sensor.bitfield:
                    raise
                # Isolate the fault to this entity: skip its state, keep the
                # remaining telemetry online. The entity expires via expire_after.
                LOG.warning("Skipping %s: %s", sensor.key, e)
                continue
            if sensor.key in PUMP_KEYS:
                payload = pump_state(raw).encode()
            elif sensor.key == "burn_phase":
                payload = decode_burn_phase(raw).encode()
            elif sensor.bitfield:
                try:
                    encoded = encode_bitfield(raw)
                except ValueError as e:
                    LOG.warning("Skipping %s: raw 0x%08X (%s)", sensor.key, raw, e)
                    continue
                payload = json.dumps(encoded).encode()
                bitfields[sensor.key] = encoded
            else:
                payload = f"{value:.1f}".encode()
            values.append((sensor, payload))
    return version, values, bitfields


def run(stop_event_factory=None, client_factory=mqtt_client) -> None:
    """Collector main loop.

    Availability rules (all MQTT publishing happens on this thread, in order):
    - After every (re)connect: republish discovery; if the last poll succeeded,
      republish its values and then "online", otherwise "offline". This overrides
      the broker's retained Last Will without waiting for the next poll.
    - After every successful poll: publish values, then "online".
    - After the second consecutive failed poll: publish "offline"; retry with backoff.
    Raises ConfigError for fatal configuration problems before touching MQTT.
    """
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        options = load_options(OPTIONS_PATH)
    except (OSError, ValueError) as e:
        raise ConfigError(f"invalid add-on options: {e}") from e
    host = str(options.get("controller_host", "")).strip()
    if not host:
        raise ConfigError("controller_host is required; set the BHZ 2.0 display address")
    interval = options["update_interval"]
    if not isinstance(interval, int) or isinstance(interval, bool) or not 10 <= interval <= 3600:
        raise ConfigError("update_interval must be an integer between 10 and 3600 seconds")
    try:
        mqtt_host, mqtt_port, mqtt_user, mqtt_password, mqtt_ssl = mqtt_service()
    except (RuntimeError, ValueError) as e:
        raise ConfigError(f"invalid MQTT service settings: {e}") from e

    error_logger = ErrorFieldLogger(ERROR_LOG_DIR)
    display_message = options.get("display_message", "")
    if not isinstance(display_message, str):
        display_message = ""
    display_message = display_message.encode("utf-8", "replace").decode("utf-8")[:256]
    if display_message:
        LOG.info("Display message note for error-bitfield samples: %s", display_message)
    stop = (stop_event_factory or threading.Event)()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    resync = threading.Event()
    resync.set()  # Publish discovery as soon as a connection exists.
    client = client_factory(mqtt_host, mqtt_port, mqtt_user, mqtt_password, mqtt_ssl, resync.set)

    healthy = False
    latest: list[tuple[Sensor, bytes]] = []
    failures = 0

    def publish_availability() -> None:
        if healthy:
            for sensor, payload in latest:
                publish(client, f"{DEVICE_ID}/{sensor.key}/state", payload)
            publish(client, AVAILABILITY_TOPIC, b"online")
        else:
            publish(client, AVAILABILITY_TOPIC, b"offline")

    def sync_after_connect() -> None:
        is_connected = getattr(client, "is_connected", None)
        if is_connected is not None and not is_connected():
            return  # on_connect will set resync again.
        for sensor in SENSORS:
            config = discovery_config(sensor, DEVICE_ID, AVAILABILITY_TOPIC, discovery_expiry(interval))
            publish(client, f"homeassistant/sensor/{DEVICE_ID}/{sensor.key}/config", json.dumps(config).encode())
        publish_availability()
        LOG.info("MQTT Discovery and availability (%s) synchronised for %d fixed sensors",
                 "online" if healthy else "offline", len(SENSORS))

    next_poll = time.monotonic()
    while not stop.is_set():
        if resync.is_set():
            resync.clear()
            try:
                sync_after_connect()
            except Exception as e:
                LOG.warning("MQTT resync failed, retrying after reconnect: %s", e)
                resync.set()

        cycle_start = time.monotonic()
        if cycle_start >= next_poll:
            try:
                version, values, bitfields = poll_controller(host)
                if bitfields:
                    error_logger.record(datetime.datetime.now(datetime.timezone.utc).isoformat(), display_message, bitfields)
            except Exception as e:
                was_healthy = healthy
                failures += 1
                LOG.error("Read cycle failed (%d consecutive): %s", failures, e)
                if failures >= OFFLINE_AFTER_FAILURES:
                    healthy, latest = False, []
                    if failures == OFFLINE_AFTER_FAILURES:
                        try:
                            publish(client, AVAILABILITY_TOPIC, b"offline")
                        except Exception as mqtt_error:
                            LOG.warning("Could not publish unavailable status: %s", mqtt_error)
                            resync.set()
                elif was_healthy:
                    # Keep the last valid state published during the first transient
                    # failure. MQTT expires it if recovery does not arrive promptly.
                    healthy = True
            else:
                failures, healthy, latest = 0, True, values
                try:
                    publish_availability()
                    LOG.info("Read and published %d allowlisted values from %s", len(values), version)
                except Exception as mqtt_error:
                    LOG.warning("Read %d values but MQTT publish failed; will resend on reconnect: %s",
                                len(values), mqtt_error)
                    resync.set()
            delay = next_poll_delay(interval, failures)
            if failures:
                LOG.info("Next controller poll in %.0f s", delay)
            next_poll = cycle_start + delay
        stop.wait(max(0.0, min(WAIT_SLICE, next_poll - time.monotonic())))

    try:
        publish(client, AVAILABILITY_TOPIC, b"offline")
    except Exception:
        pass
    client.disconnect()
    client.loop_stop()
    LOG.info("Collector stopped cleanly")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        run()
    except ConfigError as e:
        LOG.critical("Fatal configuration error, not restarting: %s", e)
        return EXIT_CONFIG
    except Exception:
        LOG.exception("Collector crashed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
