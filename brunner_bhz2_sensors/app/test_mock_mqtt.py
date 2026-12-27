import json
import socket
import struct
import subprocess
import threading
import unittest
from pathlib import Path

import collector

APP = Path(__file__).resolve().parent
IMAGE = "local/brunner-bhz2-sensors:0.1.20"


def read_exact(sock, size):
    out = bytearray()
    while len(out) < size:
        part = sock.recv(size - len(out))
        if not part: raise ConnectionError("mock broker disconnected")
        out.extend(part)
    return bytes(out)


def read_remaining(sock):
    value, mult = 0, 1
    while True:
        b = read_exact(sock, 1)[0]
        value += (b & 127) * mult
        if not b & 128: return value
        mult *= 128


def parse_will(body):
    """Return (topic, payload) of the Last Will in an MQTT 3.1.1 CONNECT body, or None."""
    pos = 2 + struct.unpack(">H", body[:2])[0] + 1  # protocol name + level
    flags = body[pos]
    pos += 3  # flags + keepalive
    pos += 2 + struct.unpack(">H", body[pos:pos+2])[0]  # client id
    if not flags & 0x04:
        return None
    n = struct.unpack(">H", body[pos:pos+2])[0]
    topic = body[pos+2:pos+2+n].decode()
    pos += 2 + n
    m = struct.unpack(">H", body[pos:pos+2])[0]
    return topic, body[pos+2:pos+2+m]


class Broker:
    """Minimal MQTT 3.1.1 broker. With drop_after_online, the first session is cut
    right after its first retained "online" and the Last Will is "delivered" (recorded),
    like Mosquitto does for an ungraceful disconnect; a second session is then served."""

    def __init__(self, drop_after_online=False):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.messages = []
        self.sessions = 0
        self.drop_after_online = drop_after_online
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        try:
            for _ in range(2 if self.drop_after_online else 1):
                conn, _ = self.sock.accept()
                self.sessions += 1
                if not self.serve_session(conn, drop=self.drop_after_online and self.sessions == 1):
                    return
        except (OSError, TimeoutError, ConnectionError):
            pass
        finally:
            self.sock.close()

    def serve_session(self, conn, drop):
        """Returns True if the session was cut by the broker (client should reconnect)."""
        will = None
        with conn:
            conn.settimeout(8)
            try:
                while True:
                    h = read_exact(conn, 1)[0]
                    body = read_exact(conn, read_remaining(conn))
                    typ = h >> 4
                    if typ == 1:
                        will = parse_will(body)
                        conn.sendall(b"\x20\x02\x00\x00")
                    elif typ == 3:
                        n = struct.unpack(">H", body[:2])[0]
                        topic = body[2:2+n].decode()
                        qos, pos = (h >> 1) & 3, 2+n
                        pid = None
                        if qos:
                            pid = struct.unpack(">H", body[pos:pos+2])[0]
                            pos += 2
                        self.messages.append((topic, body[pos:], qos, h & 1))
                        if qos == 1: conn.sendall(b"\x40\x02" + struct.pack(">H", pid))
                        if drop and topic == "brunner_bhz2/status" and body[pos:] == b"online":
                            conn.shutdown(socket.SHUT_RDWR)
                            if will: self.messages.append((will[0], will[1], 1, 1))
                            return True
                    elif typ == 12: conn.sendall(b"\xd0\x00")
                    elif typ == 14: return False
            except (OSError, TimeoutError, ConnectionError):
                if will: self.messages.append((will[0], will[1], 1, 1))
                return False

    def close(self): self.thread.join(timeout=10)


def container_harness(expected_online, deadline_s=20.0):
    """Runs inside the image: real paho + production mqtt_client, fake GECAN only.

    Stops once `expected_online` retained "online" messages were acknowledged by the
    broker (or after the deadline), so connect_async/reconnect timing is respected.
    """
    import time
    online = []
    config_messages = []
    state_messages = []
    real_publish = collector.publish

    def counting_publish(client, topic, payload, retain=True):
        real_publish(client, topic, payload, retain)
        if topic.endswith("/config"):
            config_messages.append((topic, payload))
        elif topic.endswith("/state") and topic != collector.AVAILABILITY_TOPIC:
            state_messages.append((topic, payload))
        if topic == collector.AVAILABILITY_TOPIC and payload == b"online":
            online.append(time.monotonic())

    class Stop:
        def __init__(self): self.deadline = time.monotonic() + deadline_s; self.flag = False
        def is_set(self): return self.flag or (len(config_messages) >= 17 and len(online) >= expected_online) or time.monotonic() > self.deadline
        def set(self): self.flag = True
        def wait(self, n): time.sleep(min(n, 0.05))

    class Rpc:
        def __init__(self, host): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def login_read_only(self): return "mock-gecan"
        def read_parameter(self, addr):
            # Pump outputs report raw 1 (on); everything else a plausible measurement.
            sensor = next(s for s in collector.SENSORS if s.address == addr)
            return (1, 1.0) if sensor.key in collector.PUMP_KEYS else (123, 12.3)

    collector.RPCClient = Rpc
    collector.publish = counting_publish
    collector.WAIT_SLICE = 0.05
    collector.run(stop_event_factory=Stop)
    if len(online) < expected_online:
        raise SystemExit(f"only {len(online)} of {expected_online} online publishes")
    if len(config_messages) < 17 or len(state_messages) < 17:
        raise SystemExit(f"expected 17 discovery configs and 16+ state publishes; got {len(config_messages)} configs and {len(state_messages)} states")
    if len({t for t, _ in config_messages}) != 17:
        raise SystemExit(f"expected 17 unique discovery config topics; got {sorted({t for t, _ in config_messages})}")


def run_container(broker):
    options = APP / "mock-mqtt-options.json"
    options.write_text(json.dumps({"controller_host": "mock.invalid", "update_interval": 300}))
    expected = 2 if broker.drop_after_online else 1
    cmd = ["docker", "run", "--rm", "--network", "host", "--entrypoint", "python3",
           "-v", f"{APP}:/tests:ro", "-v", f"{options}:/data/options.json:ro",
           "-e", "BRUNNER_ERROR_LOG_DIR=/tmp/brunner-error-log", "-e", "MQTT_HOST=127.0.0.1", "-e", f"MQTT_PORT={broker.port}",
           IMAGE, "-c", f"import sys;sys.path.insert(0,'/tests');import test_mock_mqtt as t;t.container_harness({expected})"]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    finally:
        broker.close()
        options.unlink(missing_ok=True)


class ProductionImageTests(unittest.TestCase):
    def test_image_contains_collector_but_no_tests_caches_or_temp_options(self):
        probe = ("import glob,json;print(json.dumps(sorted(glob.glob('/app/test_*')+glob.glob('/app/__pycache__/test_*')"
                 "+glob.glob('/app/*options.json')+glob.glob('/app/install-requirements.txt'))))")
        result = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "python3", IMAGE, "-c", probe],
                                check=False, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [])


class RealPahoMockBrokerTests(unittest.TestCase):
    def test_container_real_paho_to_mock_broker(self):
        broker = Broker()
        result = run_container(broker)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        cfg = [m for m in broker.messages if m[0].endswith("/config")]
        states = [m for m in broker.messages if m[0].endswith("/state")]
        self.assertGreaterEqual(len(cfg), 17)
        self.assertGreaterEqual(len(states), 17)
        self.assertEqual(len({t for t, *_ in cfg}), 17)  # exactly one config per entity
        self.assertEqual(len({t for t, *_ in states}), 17)
        by_topic = {topic: json.loads(payload) for topic, payload, _, _ in cfg}
        self.assertIn("combustion_temperature_t1", " ".join(by_topic))
        self.assertIn("chimney_temperature_t3", " ".join(by_topic))
        for key in ("dhw_circulation_pump_a07", "dhw_loading_pump_a03", "dhw_circulation_return_s10", "dhw_circulation_setpoint", "dhw_flow_t2"):
            self.assertIn(f"homeassistant/sensor/brunner_bhz2/{key}/config", by_topic)
        pump_msg = [m for m in broker.messages if m[0] == "brunner_bhz2/dhw_circulation_pump_a07/state"]
        self.assertEqual(pump_msg[0][1], b"Ein")
        self.assertEqual(by_topic["homeassistant/sensor/brunner_bhz2/dhw_circulation_pump_a07/config"]["options"],
                         ["Aus", "Ein", "Unbekannt"])
        self.assertTrue(all(c["expire_after"] == 900 for c in by_topic.values()))
        err1 = by_topic["homeassistant/sensor/brunner_bhz2/eos_error_bitfield_1/config"]
        err1_state = next(p for topic, p, _, _ in broker.messages if topic == "brunner_bhz2/eos_error_bitfield_1/state")
        self.assertEqual(json.loads(err1_state), {"raw": 123, "hex": "0x007B", "set_bits": [0, 1, 3, 4, 5, 6]})
        self.assertEqual(err1["value_template"], "{{ value_json.raw }}")
        self.assertEqual(err1["json_attributes_topic"], err1["state_topic"])
        self.assertEqual(by_topic["homeassistant/sensor/brunner_bhz2/outdoor_temperature_s11/config"]["unique_id"],
                         "brunner_bhz2_outdoor_temperature_s11")
        self.assertEqual(by_topic["homeassistant/sensor/brunner_bhz2/outdoor_temperature_s11/config"]["default_entity_id"],
                         "sensor.brunner_bhz_2_0_aussentemperatur_s11")
        self.assertTrue(all(q == 1 and retain for _,_,q,retain in cfg+states))
        self.assertTrue(any(t == "brunner_bhz2/status" and p == b"online" for t,p,_,_ in broker.messages))
        self.assertTrue(any(t == "brunner_bhz2/status" and p == b"offline" for t,p,_,_ in broker.messages))
        self.assertTrue(all("command_topic" not in json.loads(p) for _, p, _, _ in cfg))

    def test_container_restores_online_after_broker_drop_and_lwt(self):
        broker = Broker(drop_after_online=True)
        result = run_container(broker)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(broker.sessions, 2, result.stderr)
        status = [p for t, p, _, _ in broker.messages if t == "brunner_bhz2/status"]
        # online -> broker cuts session and publishes LWT offline -> reconnect -> online -> clean stop offline
        self.assertEqual(status, [b"online", b"offline", b"online", b"offline"], status)
        lwt = [i for i, m in enumerate(broker.messages) if m[:2] == ("brunner_bhz2/status", b"offline")][0]
        after = broker.messages[lwt + 1:]
        after_cfg = [m for m in after if m[0].endswith("/config")]
        after_states = [m for m in after if m[0].endswith("/state")]
        self.assertGreaterEqual(len(after_cfg), 17)
        self.assertGreaterEqual(len(after_states), 17)
        self.assertEqual(len({t for t, *_ in after_cfg}), 17)


if __name__ == "__main__": unittest.main()