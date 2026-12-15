import json
import socket
import struct
import subprocess
import threading
import unittest
from pathlib import Path

import collector

APP = Path(__file__).resolve().parent
IMAGE = "local/brunner-bhz2-sensors:0.1.6"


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


class Broker:
    def __init__(self):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.messages = []
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        try:
            conn, _ = self.sock.accept()
            with conn:
                conn.settimeout(8)
                while True:
                    h = read_exact(conn, 1)[0]
                    body = read_exact(conn, read_remaining(conn))
                    typ = h >> 4
                    if typ == 1:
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
                    elif typ == 12: conn.sendall(b"\xd0\x00")
                    elif typ == 14: return
        except (OSError, TimeoutError, ConnectionError):
            pass
        finally:
            self.sock.close()

    def close(self): self.thread.join(timeout=10)


class StopOnce:
    calls = 0
    def __init__(self): pass
    def is_set(self):
        type(self).calls += 1
        return type(self).calls > 1
    def wait(self, _): return False
    def set(self): pass


def run_fake_collector(mqtt):
    class Rpc:
        def __init__(self, host): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def login_read_only(self): return "mock-gecan"
        def read_parameter(self, addr): return 123, 12.3
    prior = collector.RPCClient
    collector.RPCClient = Rpc
    try:
        collector.run(stop_event_factory=StopOnce, client_factory=lambda *args: mqtt)
    finally:
        collector.RPCClient = prior


class RealPahoMockBrokerTests(unittest.TestCase):
    def test_container_real_paho_to_mock_broker(self):
        broker = Broker()
        options = APP / "mock-mqtt-options.json"
        options.write_text(json.dumps({"controller_host":"mock.invalid","update_interval":300}))
        cmd = ["docker","run","--rm","--network","host","--entrypoint","python3",
               "-v",f"{APP}:/tests:ro","-v",f"{options}:/data/options.json:ro",
               "-e","MQTT_HOST=127.0.0.1","-e",f"MQTT_PORT={broker.port}",
               IMAGE,"-c","import sys;sys.path.insert(0,'/tests');from test_mock_mqtt import run_fake_collector;run_fake_collector(None)"]
        # The container run imports real mqtt_client; the supplied None is replaced below by
        # the app's production client factory. This inline harness owns only the fake GECAN.
        cmd[-1] = "import sys;sys.path.insert(0,'/tests');import collector;from test_mock_mqtt import StopOnce;\nclass Rpc:\n def __init__(self,h): pass\n def __enter__(self): return self\n def __exit__(self,*a): pass\n def login_read_only(self): return 'mock-gecan'\n def read_parameter(self,a): return 123,12.3\ncollector.RPCClient=Rpc;collector.run(stop_event_factory=StopOnce)"
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        finally:
            broker.close()
            options.unlink(missing_ok=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        cfg = [m for m in broker.messages if m[0].endswith("/config")]
        states = [m for m in broker.messages if m[0].endswith("/state")]
        self.assertEqual(len(cfg), 11)
        self.assertEqual(len(states), 11)
        by_topic = {topic: json.loads(payload) for topic, payload, _, _ in cfg}
        self.assertIn("combustion_temperature_t1", " ".join(by_topic))
        self.assertIn("chimney_temperature_t3", " ".join(by_topic))
        for key in ("dhw_circulation_pump_a07", "dhw_loading_pump_a03", "dhw_circulation_return_s10", "dhw_circulation_setpoint", "dhw_flow_t2"):
            self.assertIn(f"homeassistant/sensor/brunner_bhz2/{key}/config", by_topic)
        pump_msg = [m for m in broker.messages if m[0] == "brunner_bhz2/dhw_circulation_pump_a07/state"]
        self.assertEqual(pump_msg[0][1], b"Ein")
        self.assertEqual(by_topic["homeassistant/sensor/brunner_bhz2/outdoor_temperature_s11/config"]["unique_id"],
                         "brunner_bhz2_outdoor_temperature_s11")
        self.assertEqual(by_topic["homeassistant/sensor/brunner_bhz2/outdoor_temperature_s11/config"]["default_entity_id"],
                         "sensor.brunner_bhz_2_0_aussentemperatur_s11")
        self.assertTrue(all(q == 1 and retain for _,_,q,retain in cfg+states))
        self.assertTrue(any(t == "brunner_bhz2/status" and p == b"online" for t,p,_,_ in broker.messages))
        self.assertTrue(any(t == "brunner_bhz2/status" and p == b"offline" for t,p,_,_ in broker.messages))
        self.assertTrue(all("command_topic" not in json.loads(p) for _,p,_,_ in cfg))


if __name__ == "__main__": unittest.main()
