import json
import logging
import os
import signal
import socket
import struct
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


# Fixed allowlist only. No config option accepts arbitrary parameter addresses.
SENSORS = (
    Sensor((2, 2, 0, 16), "outdoor_temperature_s11", "Außentemperatur S11", "°C", 10,
           default_entity_id="sensor.brunner_bhz_2_0_aussentemperatur_s11"),
    Sensor((2, 2, 0, 8), "buffer_top_s03", "Pufferspeicher oben S03", "°C", 10,
           default_entity_id="sensor.brunner_bhz_2_0_pufferspeicher_oben_s03"),
    Sensor((2, 2, 0, 9), "buffer_middle_s04", "Pufferspeicher Mitte S04", "°C", 10,
           default_entity_id="sensor.brunner_bhz_2_0_pufferspeicher_mitte_s04"),
    Sensor((2, 2, 0, 10), "buffer_bottom_s05", "Pufferspeicher unten S05", "°C", 10,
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
)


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
        import datetime
        import hashlib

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
        sensor = next((s for s in SENSORS if s.address == address), None)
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
        numeric = raw & 0xFFFF
        if sensor.signed16 and numeric >= 0x8000:
            numeric -= 0x10000
        return raw, numeric / sensor.divisor


def load_options(path: str = "/data/options.json") -> dict[str, Any]:
    # Supervisor writes add-on options as JSON; use standard library only.
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("add-on options must be a JSON object")
    interval = data.get("update_interval", 300)
    if not isinstance(interval, int) or isinstance(interval, bool) or not 1 <= interval <= 3600:
        raise ValueError("update_interval must be an integer between 1 and 3600 seconds")
    data["update_interval"] = interval
    return data


def mqtt_service() -> tuple[str, int, str | None, str | None, bool]:
    host = os.environ.get("MQTT_HOST")
    if not host:
        raise RuntimeError("MQTT service discovery unavailable (configure a Mosquitto add-on)")
    return host, int(os.environ.get("MQTT_PORT", "1883")), os.environ.get("MQTT_USERNAME"), os.environ.get("MQTT_PASSWORD"), os.environ.get("MQTT_SSL", "false").lower() == "true"


def mqtt_client(host: str, port: int, username: str | None, password: str | None, ssl: bool = False):
    try:
        import paho.mqtt.client as mqtt
    except ImportError as e:
        raise RuntimeError("paho-mqtt runtime dependency is missing") from e

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            client._online_needed.set()
            client.publish("brunner_bhz2/status", payload="offline", qos=1, retain=True)

    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id="brunner_bhz2_sensors",
        protocol=mqtt.MQTTv311,
        clean_session=True,
    )
    client._online_needed = threading.Event()
    client.on_connect = on_connect
    if username:
        client.username_pw_set(username, password)
    if ssl:
        client.tls_set()
    client.will_set("brunner_bhz2/status", payload="offline", qos=1, retain=True)
    client.connect(host, port, keepalive=30)
    client.loop_start()
    return client


def publish(client: Any, topic: str, payload: bytes, retain: bool = True) -> None:
    info = client.publish(topic, payload, qos=1, retain=retain)
    info.wait_for_publish(timeout=5)
    if not info.is_published():
        raise TimeoutError(f"MQTT publish timeout for {topic}")


def discovery_config(sensor: Sensor, device_id: str, availability_topic: str, expiry: int = 180) -> dict[str, Any]:
    return {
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
        "suggested_display_precision": sensor.suggested_display_precision,
        **({"options": ["Aus", "Ein"]} if sensor.device_class == "enum" else {}),
        "device": {"identifiers": [device_id], "name": "BRUNNER BHZ 2.0", "manufacturer": "BRUNNER", "model": "BHZ 2.0"},
    }


def run(stop_event_factory=None, client_factory=mqtt_client) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    options = load_options()
    host = str(options.get("controller_host", "")).strip()
    if not host:
        raise ValueError("controller_host is required; set the BHZ 2.0 display address")
    interval = int(options["update_interval"])
    if not 60 <= interval <= 3600:
        raise ValueError("update_interval must be between 60 and 3600 seconds")
    mqtt_host, mqtt_port, mqtt_user, mqtt_password, mqtt_ssl = mqtt_service()
    client = client_factory(mqtt_host, mqtt_port, mqtt_user, mqtt_password, mqtt_ssl)
    device_id = "brunner_bhz2"
    availability_topic = "brunner_bhz2/status"
    status_topic = f"{device_id}/status"
    stop = (stop_event_factory or threading.Event)()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    availability = "offline"
    last_success = 0.0
    for sensor in SENSORS:
        config = discovery_config(sensor, device_id, availability_topic, interval * 3)
        publish(client, f"homeassistant/sensor/{device_id}/{sensor.key}/config", json.dumps(config).encode())
    LOG.info("MQTT Discovery configured for %d fixed sensors", len(SENSORS))

    while not stop.is_set():
        cycle_start = time.monotonic()
        try:
            values: list[tuple[Sensor, int, float]] = []
            with RPCClient(host) as rpc:
                version = rpc.login_read_only()
                for sensor in SENSORS:
                    raw, value = rpc.read_parameter(sensor.address)
                    if sensor.key in {"dhw_circulation_pump_a07", "dhw_loading_pump_a03"}:
                        value = "Ein" if value >= 0.5 else "Aus"
                    values.append((sensor, raw, value))
            for sensor, raw, value in values:
                topic = f"brunner_bhz2/{sensor.key}/state"
                payload = value.encode() if isinstance(value, str) else f"{value:.1f}".encode()
                publish(client, topic, payload)
            needs_online = getattr(client, "_online_needed", None)
            if availability != "online" or (needs_online is not None and needs_online.is_set()):
                publish(client, availability_topic, b"online")
                availability = "online"
                if needs_online is not None:
                    needs_online.clear()
            last_success = time.monotonic()
            LOG.info("Read and published %d allowlisted values from %s", len(values), version)
        except Exception as e:
            LOG.error("Read cycle failed: %s", e)
            # Any failed poll invalidates freshness; reconnect must complete a full cycle.
            if availability == "online":
                try:
                    publish(client, availability_topic, b"offline")
                    availability = "offline"
                except Exception as mqtt_error:
                    LOG.error("Could not publish unavailable status: %s", mqtt_error)
        delay = max(0.0, interval - (time.monotonic() - cycle_start))
        stop.wait(delay)

    try:
        publish(client, status_topic, b"offline")
    except Exception:
        pass
    client.disconnect()
    client.loop_stop()
    LOG.info("Collector stopped cleanly")


if __name__ == "__main__":
    run()
