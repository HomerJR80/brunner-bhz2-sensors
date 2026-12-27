import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collector


class Message:
    def wait_for_publish(self, timeout=None): pass
    def is_published(self): return True


class Mqtt:
    def __init__(self):
        self.messages = []
        self.disconnected = False
        self.will = None
    def publish(self, topic, payload, qos, retain):
        self.messages.append((topic, payload, qos, retain))
        return Message()
    def disconnect(self): self.disconnected = True
    def loop_stop(self): pass
    def will_set(self, topic, payload, qos, retain): self.will = (topic, payload, qos, retain)


class Rpc:
    def __init__(self, host): pass
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def login_read_only(self): return "mock-gecan"
    def read_parameter(self, address): return 123, 12.3


class StopAfterCycle:
    checks = 0
    def __init__(self): pass
    def is_set(self):
        type(self).checks += 1
        return type(self).checks > 1
    def wait(self, _): return False
    def set(self): pass


class SimulatedRunTests(unittest.TestCase):
    def test_full_cycle_publishes_discovery_and_shutdown_availability(self):
        mqtt = Mqtt()
        StopAfterCycle.checks = 0
        with (
            patch.object(collector, "load_options", return_value={"controller_host": "mock.invalid", "update_interval": 300, "error_log_dir": "/tmp/brunner-test-log"}),
            patch.object(collector, "mqtt_service", return_value=("mock-broker", 1883, None, None, False)),
            patch.object(collector, "mqtt_client", return_value=mqtt),
            patch.object(collector, "RPCClient", Rpc),
            patch.object(collector.signal, "signal"),
            patch.object(collector, "ERROR_LOG_DIR", tempfile.mkdtemp(prefix="brunner-test-log-")),
        ):
            collector.run(stop_event_factory=StopAfterCycle, client_factory=lambda *args: mqtt)
        configs = [(t, json.loads(p)) for t, p, _, _ in mqtt.messages if t.endswith("/config")]
        states = [(t, p.decode()) for t, p, _, _ in mqtt.messages if t.endswith("/state")]
        self.assertEqual(len(configs), 16)
        self.assertEqual(len(states), 16)
        configs_by_topic = {topic: config for topic, config in configs}
        self.assertIn("homeassistant/sensor/brunner_bhz2/combustion_temperature_t1/config", configs_by_topic)
        self.assertIn("homeassistant/sensor/brunner_bhz2/chimney_temperature_t3/config", configs_by_topic)
        for key in ("dhw_circulation_pump_a07", "dhw_loading_pump_a03", "dhw_circulation_return_s10", "dhw_circulation_setpoint", "dhw_flow_t2"):
            self.assertIn(f"homeassistant/sensor/brunner_bhz2/{key}/config", configs_by_topic)
        self.assertEqual(configs_by_topic["homeassistant/sensor/brunner_bhz2/outdoor_temperature_s11/config"]["unique_id"],
                         "brunner_bhz2_outdoor_temperature_s11")
        self.assertEqual(configs_by_topic["homeassistant/sensor/brunner_bhz2/outdoor_temperature_s11/config"]["default_entity_id"],
                         "sensor.brunner_bhz_2_0_aussentemperatur_s11")
        self.assertTrue(all("command_topic" not in c for _, c in configs))
        self.assertTrue(all(c["expire_after"] == 900 for _, c in configs))
        self.assertIn(("brunner_bhz2/status", b"online", 1, True), mqtt.messages)
        self.assertIn(("brunner_bhz2/status", b"offline", 1, True), mqtt.messages)
        self.assertTrue(mqtt.disconnected)

    def test_reconnect_after_retained_offline_restores_online_after_read(self):
        mqtt = Mqtt()
        StopAfterCycle.checks = 0

        def factory(*args):
            # Retained LWT from an earlier session is on the broker, then (re)connect fires.
            mqtt.messages.append(("brunner_bhz2/status", b"offline", 1, True))
            args[-1]()
            return mqtt
        with (
            patch.object(collector, "load_options", return_value={"controller_host": "mock.invalid", "update_interval": 300, "error_log_dir": "/tmp/brunner-test-log"}),
            patch.object(collector, "mqtt_service", return_value=("mock-broker", 1883, None, None, False)),
            patch.object(collector, "mqtt_client", return_value=mqtt),
            patch.object(collector, "RPCClient", Rpc),
            patch.object(collector.signal, "signal"),
            patch.object(collector, "ERROR_LOG_DIR", tempfile.mkdtemp(prefix="brunner-test-log-")),
        ):
            collector.run(stop_event_factory=StopAfterCycle, client_factory=factory)
        statuses = [p for t, p, _, _ in mqtt.messages if t == "brunner_bhz2/status"]
        self.assertEqual(statuses[0], b"offline")
        self.assertEqual(statuses[-2:], [b"online", b"offline"])  # online after read, offline on shutdown


if __name__ == "__main__": unittest.main()
