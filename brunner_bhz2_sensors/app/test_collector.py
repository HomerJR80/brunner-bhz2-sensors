import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))
# Protocol tests don't depend on YAML parsing; the production image doesn't use
# Python YAML either, because Supervisor passes /data/options.json.
sys.modules.setdefault("yaml", type("YamlStub", (), {"safe_load": staticmethod(lambda _f: {})}))
import collector


class AdditionalConfirmedSensorTests(unittest.TestCase):
    def test_burn_phase_sensor_is_read_only_and_decoded(self):
        self.assertEqual(collector.SENSORS[-1].address, (3, 5, 0, 20))
        self.assertEqual(collector.SENSORS[-1].name, "Abbrandphase")
        self.assertEqual(collector.decode_burn_phase(3), "Stufe 2 - Abbrand")

    def test_burn_phase_unknown_code_is_explicit(self):
        self.assertEqual(collector.decode_burn_phase(99), "Unbekannt (99)")

    def test_frame_checksum_includes_rpc_opcode_and_payload(self):
        self.assertEqual(collector.RPCClient.frame(0x3B, bytes((2, 2, 0, 0, 16))),
                         bytes((0x3B, 5, 2, 2, 0, 0, 16, 0x54)))

    def test_decode_validates_rpc_and_checksum(self):
        good = collector.RPCClient.frame(0, b"libgecan-1.5\0")
        self.assertEqual(collector.RPCClient.decode_frame(0, good[:2], good[2:]), b"libgecan-1.5\0")
        with self.assertRaises(collector.ProtocolError):
            collector.RPCClient.decode_frame(1, good[:2], good[2:])
        bad = good[:-1] + bytes((good[-1] ^ 1,))
        with self.assertRaises(collector.ProtocolError):
            collector.RPCClient.decode_frame(0, bad[:2], bad[2:])

    def test_fixed_allowlist_and_getter_encoding(self):
        self.assertEqual(len(collector.SENSORS), 12)
        self.assertEqual({s.address for s in collector.SENSORS}, {
            (2, 2, 0, 16), (2, 2, 0, 8), (2, 2, 0, 9), (2, 2, 0, 10),
            (3, 3, 0, 0), (3, 3, 0, 2), (2, 3, 0, 6), (2, 3, 0, 2),
            (2, 2, 0, 15), (2, 6, 0, 23), (2, 2, 0, 1), (3, 5, 0, 20)})
        by_address = {s.address: s for s in collector.SENSORS}
        self.assertEqual((by_address[(3, 3, 0, 0)].name, by_address[(3, 3, 0, 0)].divisor),
                         ("Brennraumtemperatur T1", 10))
        self.assertEqual((by_address[(3, 3, 0, 2)].name, by_address[(3, 3, 0, 2)].divisor),
                         ("Schornsteintemperatur T3", 10))
        self.assertEqual(by_address[(2, 2, 0, 16)].default_entity_id,
                         "sensor.brunner_bhz_2_0_aussentemperatur_s11")
        self.assertEqual(by_address[(2, 3, 0, 6)].name, "Warmwasser-Zirkulationspumpe A07")
        self.assertEqual((by_address[(2, 2, 0, 1)].unit, by_address[(3, 5, 0, 20)].name),
                         ("L/min", "Abbrandphase"))
        client = collector.RPCClient("mock")
        client.sock = object()
        with patch.object(client, "call", return_value=(530).to_bytes(4, "big")) as call:
            self.assertEqual(client.read_parameter((2, 2, 0, 8)), (530, 53.0))
        call.assert_called_once_with(collector.RPC_GET_PARAMETER, bytes((2, 2, 0, 0, 8)))
        with patch.object(client, "call") as call:
            with self.assertRaises(ValueError): client.read_parameter((2, 2, 0, 11))
        call.assert_not_called()

    def test_signed_sensor_value(self):
        client = collector.RPCClient("mock")
        client.sock = object()
        with patch.object(client, "call", return_value=(0xFFFFFFCE).to_bytes(4, "big")):
            self.assertEqual(client.read_parameter((2, 2, 0, 16)), (0xFFFFFFCE, -5.0))

    def test_login_refuses_non_readonly_level_or_unknown_api(self):
        client = collector.RPCClient("mock")
        client.sock = object()
        with patch.object(client, "call", side_effect=[b"libgecan-1.5\0", (2).to_bytes(4, "big")]):
            with self.assertRaises(collector.ProtocolError): client.login_read_only()
        with patch.object(client, "call", return_value=b"libgecan-2.0\0"):
            with self.assertRaises(collector.ProtocolError): client.login_read_only()

    def test_discovery_is_sensor_only_with_configured_expiry(self):
        config = collector.discovery_config(collector.SENSORS[0], "dev", "dev/status", 900)
        self.assertEqual(config["expire_after"], 900)
        self.assertEqual(config["availability_topic"], "dev/status")
        self.assertNotIn("command_topic", config)
        self.assertEqual(config["name"], "Außentemperatur S11")
        self.assertEqual(config["unique_id"], "dev_outdoor_temperature_s11")
        self.assertEqual(config["default_entity_id"], "sensor.brunner_bhz_2_0_aussentemperatur_s11")
        pump = next(s for s in collector.SENSORS if s.key == "dhw_circulation_pump_a07")
        pump_config = collector.discovery_config(pump, "dev", "dev/status", 900)
        self.assertEqual(pump_config["device_class"], "enum")
        self.assertEqual(pump_config["options"], ["Aus", "Ein", "Unbekannt"])
        self.assertNotIn("state_class", pump_config)
        self.assertNotIn("unit_of_measurement", pump_config)
        flow = next(s for s in collector.SENSORS if s.key == "dhw_flow_t2")
        self.assertEqual(collector.discovery_config(flow, "dev", "dev/status")["device_class"], "volume_flow_rate")

    def test_mqtt_service_discovery_and_required_options(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError): collector.mqtt_service()
        with patch.dict(os.environ, {"MQTT_HOST":"broker", "MQTT_PORT":"1884", "MQTT_USERNAME":"u", "MQTT_PASSWORD":"p", "MQTT_SSL":"false"}, clear=True):
            self.assertEqual(collector.mqtt_service(), ("broker", 1884, "u", "p", False))
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8") as f:
            f.write('{"controller_host":"example","update_interval":10}')
            f.flush()
            self.assertEqual(collector.load_options(f.name)["update_interval"], 10)
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8") as f:
            f.write('{"controller_host":"example","update_interval":9}')
            f.flush()
            with self.assertRaises(ValueError):
                collector.load_options(f.name)
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8") as f:
            f.write('{"controller_host":"example","update_interval":3601}')
            f.flush()
            with self.assertRaises(ValueError):
                collector.load_options(f.name)

    def test_run_rejects_empty_controller_before_mqtt(self):
        with patch.object(collector, "load_options", return_value={"controller_host": " ", "update_interval": 300}), patch.object(collector, "mqtt_service") as mqtt:
            with self.assertRaisesRegex(ValueError, "controller_host is required"):
                collector.run()
        mqtt.assert_not_called()

    def test_addon_metadata_is_least_privilege(self):
        cfg = Path(__file__).resolve().parents[1] / "config.yaml"
        text = cfg.read_text()
        self.assertIn("init: false", text)
        self.assertIn("mqtt:need", text)
        self.assertIn('controller_host: ""', text)
        self.assertNotIn("host_network: true", text)
        self.assertNotIn("privileged:", text)
        self.assertNotIn("startup:", text)
        self.assertNotIn("ports:", text)


if __name__ == "__main__": unittest.main()
