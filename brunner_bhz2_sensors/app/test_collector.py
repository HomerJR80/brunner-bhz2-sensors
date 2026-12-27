import json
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
        phase = next(s for s in collector.SENSORS if s.address == (3, 5, 0, 20))
        self.assertEqual(phase.name, "Abbrandphase")
        self.assertEqual(collector.decode_burn_phase(3), "Stufe 2 - Abbrand")

    def test_burn_phase_is_published_as_plain_text_not_restricted_enum(self):
        phase = next(s for s in collector.SENSORS if s.key == "burn_phase")
        self.assertEqual(phase.device_class, "")
        config = collector.discovery_config(phase, "dev", "dev/status")
        self.assertNotIn("device_class", config)
        self.assertNotIn("options", config)
        self.assertNotIn("suggested_display_precision", config)
        self.assertNotIn("command_topic", config)
        temperature = next(s for s in collector.SENSORS if s.key == "combustion_temperature_t1")
        self.assertIn("suggested_display_precision", collector.discovery_config(temperature, "dev", "dev/status"))
        self.assertEqual(collector.decode_burn_phase(4), "Stufe 3 - Abbrand")

    def test_kachelofen_kessel_s12_is_in_the_allowlist(self):
        s12 = next(s for s in collector.SENSORS if s.address == (2, 2, 0, 17))
        self.assertEqual(s12.name, "Kachelofen-/Kesselfühler S12")
        self.assertEqual(s12.divisor, 10)
        self.assertEqual(s12.default_entity_id, "sensor.brunner_bhz_2_0_kachelofen_kesselfuehler_s12")

    def test_burn_phase_unknown_code_is_explicit(self):
        self.assertEqual(collector.decode_burn_phase(99), "Unbekannt (99)")

    def test_error_bitfield_raw_value_and_zero_based_set_bit_list(self):
        fields = [s for s in collector.SENSORS if s.key.startswith("eos_error_bitfield_")]
        self.assertEqual(len(fields), 4)
        self.assertEqual(len({s.address for s in fields}), 4)
        self.assertEqual({s.address for s in fields}, {(3, 5, 0, n) for n in range(27, 31)})
        self.assertEqual(collector.encode_bitfield(0), {"raw": 0, "hex": "0x0000", "set_bits": []})
        self.assertEqual(collector.encode_bitfield(1), {"raw": 1, "hex": "0x0001", "set_bits": [0]})
        self.assertEqual(collector.encode_bitfield(0b10000101),
                         {"raw": 133, "hex": "0x0085", "set_bits": [0, 2, 7]})
        self.assertEqual(collector.encode_bitfield(0x4001),
                         {"raw": 16385, "hex": "0x4001", "set_bits": [0, 14]})
        self.assertEqual(collector.encode_bitfield(0x7FFF),
                         {"raw": 32767, "hex": "0x7FFF", "set_bits": list(range(15))})
        for invalid in (-1, 0x8000, 0x10000, 0xFFFFFFFF, True):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                collector.encode_bitfield(invalid)
        with self.assertRaises(ValueError):
            collector.encode_bitfield(1.0)  # type: ignore[arg-type]

    def test_error_bitfield_logs_keep_raw_values_and_message_context(self):
        fields = [s for s in collector.SENSORS if s.bitfield]
        with tempfile.TemporaryDirectory() as temp_dir:
            logger = collector.ErrorFieldLogger(temp_dir)
            stamp = "2026-12-27T10:00:00+00:00"
            records = {fields[0].key: collector.encode_bitfield(0x4001),
                       fields[1].key: collector.encode_bitfield(0),
                       fields[2].key: collector.encode_bitfield(5),
                       fields[3].key: collector.encode_bitfield(32767)}
            logger.record(stamp, "Display: F?? Meldung", records)
            output = Path(temp_dir, "error_bitfields.jsonl").read_text(encoding="utf-8")
            self.assertEqual(len(output.splitlines()), 1)
            row = json.loads(output)
            self.assertEqual(row, {"timestamp": stamp, "display_message": "Display: F?? Meldung",
                                   "fields": records})

    def test_error_bitfield_log_sanitizes_non_string_and_surrogate_display_note(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            logger = collector.ErrorFieldLogger(temp_dir)
            logger.record("ts", "note \ud800", {"field": {"raw": 1}})
            row = json.loads(Path(temp_dir, "error_bitfields.jsonl").read_text(encoding="utf-8"))
            self.assertEqual(row["display_message"], "note ?")
            logger.record("ts2", None, {"field": {"raw": 2}})  # type: ignore[arg-type]
            rows = [json.loads(line) for line in Path(temp_dir, "error_bitfields.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[-1]["display_message"], "")

    def test_error_bitfield_history_writes_on_change_and_heartbeat_only(self):
        fields_off = {"f": {"raw": 0, "hex": "0x0000", "set_bits": []}}
        fields_on = {"f": {"raw": 5, "hex": "0x0005", "set_bits": [0, 2]}}
        clock = {"now": 0.0}
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(collector.time, "monotonic", lambda: clock["now"]):
                logger = collector.ErrorFieldLogger(temp_dir, heartbeat_seconds=60)
                logger.record("t1", "", fields_off)   # first sample: baseline write
                logger.record("t2", "", fields_off)   # unchanged, no heartbeat: skipped
                clock["now"] = 61
                logger.record("t3", "", fields_off)   # heartbeat due: written
                logger.record("t4", "", fields_off)   # unchanged, no heartbeat: skipped
                logger.record("t5", "", fields_on)    # change: written
                logger.record("t6", "", fields_on)    # unchanged: skipped
                clock["now"] = 200
                logger.record("t7", "", fields_on)    # no change; heartbeat due at 61+60=121: written
            rows = [json.loads(line)["timestamp"] for line in Path(temp_dir, "error_bitfields.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows, ["t1", "t3", "t5", "t7"])

    def test_error_bitfield_changes_are_visible_in_the_addon_log(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            logger = collector.ErrorFieldLogger(temp_dir, heartbeat_seconds=3600)
            with self.assertLogs(collector.LOG, level="INFO") as captured:
                logger.record("t1", "", {"f": {"raw": 5, "hex": "0x0005", "set_bits": [0, 2]}})
            self.assertTrue(any("changed" in m and "0x0005" in m for m in captured.output), captured.output)
            with self.assertNoLogs(collector.LOG, level="INFO"):
                logger.record("t2", "", {"f": {"raw": 5, "hex": "0x0005", "set_bits": [0, 2]}})

    def test_error_bitfield_log_rejects_single_record_larger_than_retention_cap(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            logger = collector.ErrorFieldLogger(temp_dir, max_bytes=256)
            logger.record("timestamp", "M" * 2000, {"field": {"raw": 1}})
            path = Path(temp_dir, "error_bitfields.jsonl")
            self.assertFalse(path.exists())

    def test_failed_atomic_prune_preserves_previous_complete_log(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            logger = collector.ErrorFieldLogger(temp_dir, max_bytes=256)
            logger.record("first", "", {"field": {"raw": 1}})
            path = Path(temp_dir, "error_bitfields.jsonl")
            before = path.read_bytes()
            with patch("collector.os.replace", side_effect=OSError("simulated rename failure")):
                logger.record("second", "", {"field": {"raw": 2}})
            self.assertEqual(path.read_bytes(), before)

    def test_error_bitfield_log_is_bounded_and_oldest_lines_are_pruned(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            logger = collector.ErrorFieldLogger(temp_dir, max_bytes=256)
            for i in range(10):
                logger.record(f"sample-{i}", "M" * 40, {"field": {"raw": i}})
            lines = Path(temp_dir, "error_bitfields.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(Path(temp_dir, "error_bitfields.jsonl").stat().st_size, 256)
            self.assertIn('"timestamp":"sample-9"', lines[-1])
            self.assertNotIn('"timestamp":"sample-0"', "\n".join(lines))

    def test_error_bitfield_history_records_only_valid_samples_and_current_display_note(self):
        class FakeRpc:
            def __init__(self, host): pass
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def login_read_only(self): return "mock-gecan"
            def read_parameter(self, address):
                sensor = collector.SENSOR_BY_ADDRESS[address]
                if sensor.bitfield:
                    raw = 5 + address[3] - 27
                    return raw, float(raw)
                return 1, 1.0
        old_rpc, collector.RPCClient = collector.RPCClient, FakeRpc
        try:
            version, values, fields = collector.poll_controller("mock.invalid")
        finally:
            collector.RPCClient = old_rpc
        with tempfile.TemporaryDirectory() as temp_dir:
            logger = collector.ErrorFieldLogger(temp_dir)
            logger.record("timestamp", "display error text", fields)
            json.loads(Path(temp_dir, "error_bitfields.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(len(values), 17)
        self.assertEqual(len(fields), 4)
        self.assertEqual(fields["eos_error_bitfield_1"]["set_bits"], [0, 2])
        field = next(s for s in collector.SENSORS if s.key.startswith("eos_error_bitfield_"))
        config = collector.discovery_config(field, "dev", "dev/status")
        self.assertEqual(config["value_template"], "{{ value_json.raw }}")
        self.assertEqual(config["json_attributes_topic"], config["state_topic"])
        self.assertEqual([c for c in (config.get("device_class"), config.get("state_class"), config.get("unit_of_measurement")) if c], [])
        self.assertNotIn("command_topic", config)

    def test_out_of_range_bitfield_is_skipped_others_still_publish(self):
        class FakeRpc:
            def __init__(self, host): pass
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def login_read_only(self): return "mock-gecan"
            def read_parameter(self, address):
                sensor = collector.SENSOR_BY_ADDRESS[address]
                if sensor.bitfield and address[3] == 29:
                    return 0x10000, 65536.0  # High word set: invalid, must be skipped.
                return 0, 0.0
        old_rpc, collector.RPCClient = collector.RPCClient, FakeRpc
        try:
            version, values, fields = collector.poll_controller("mock.invalid")
        finally:
            collector.RPCClient = old_rpc
        self.assertEqual(version, "mock-gecan")
        published = {s.key for s, _ in values}
        self.assertEqual(len(published), 16)
        self.assertNotIn("eos_error_bitfield_3", published)
        self.assertNotIn("eos_error_bitfield_3", fields)
        self.assertEqual(len(fields), 3)

    def test_error_bitfield_discovery_uses_raw_state_and_json_attributes(self):
        field = next(s for s in collector.SENSORS if s.key.startswith("eos_error_bitfield_"))
        config = collector.discovery_config(field, "dev", "dev/status")
        self.assertEqual(config["value_template"], "{{ value_json.raw }}")
        self.assertEqual(config["json_attributes_topic"], config["state_topic"])
        self.assertEqual([c for c in (config.get("device_class"), config.get("state_class"), config.get("unit_of_measurement")) if c], [])
        self.assertNotIn("command_topic", config)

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
        self.assertEqual(len(collector.SENSORS), 17)
        self.assertEqual({s.address for s in collector.SENSORS}, {
            (2, 2, 0, 16), (2, 2, 0, 8), (2, 2, 0, 9), (2, 2, 0, 10),
            (3, 3, 0, 0), (3, 3, 0, 2), (2, 3, 0, 6), (2, 3, 0, 2), (2, 2, 0, 17),
            (2, 2, 0, 15), (2, 6, 0, 23), (2, 2, 0, 1), (3, 5, 0, 20),
            (3, 5, 0, 27), (3, 5, 0, 28), (3, 5, 0, 29), (3, 5, 0, 30)})
        self.assertEqual([s.address for s in collector.SENSORS if s.bitfield], [(3, 5, 0, n) for n in range(27, 31)])
        by_address = {s.address: s for s in collector.SENSORS}
        self.assertEqual((by_address[(3, 3, 0, 0)].name, by_address[(3, 3, 0, 0)].divisor),
                         ("Brennraumtemperatur T1", 10))
        self.assertEqual((by_address[(3, 3, 0, 2)].name, by_address[(3, 3, 0, 2)].divisor),
                         ("Schornsteintemperatur T3", 10))
        self.assertEqual(by_address[(2, 2, 0, 16)].default_entity_id,
                         "sensor.brunner_bhz_2_0_aussentemperatur_s11")
        self.assertEqual(by_address[(2, 3, 0, 6)].name, "Warmwasser-Zirkulationspumpe A07")
        self.assertEqual(by_address[(2, 2, 0, 1)].unit, "L/min")
        self.assertEqual(by_address[(3, 5, 0, 20)].name, "Abbrandphase")
        self.assertEqual([s.name for s in collector.SENSORS if s.bitfield], [
            f"EOS Fehlerbitfeld {i} (3.5.0.{i + 26})" for i in range(1, 5)])
        self.assertTrue(all(not s.signed16 and s.divisor == 1 for s in collector.SENSORS if s.bitfield))
        client = collector.RPCClient("mock")
        client.sock = object()
        with patch.object(client, "call", return_value=(530).to_bytes(4, "big")) as call:
            self.assertEqual(client.read_parameter((2, 2, 0, 8)), (530, 53.0))
        call.assert_called_once_with(collector.RPC_GET_PARAMETER, bytes((2, 2, 0, 0, 8)))
        error_sensor = next(s for s in collector.SENSORS if s.address == (3, 5, 0, 27))
        with patch.object(client, "call", return_value=(0x4001).to_bytes(4, "big")):
            self.assertEqual(client.read_parameter(error_sensor.address), (0x4001, 16385.0))
        with patch.object(client, "call", return_value=(0x8000).to_bytes(4, "big")):
            with self.assertRaises(collector.ProtocolError):
                client.read_parameter(error_sensor.address)
        for invalid_raw in (0x10000, 0xFFFFFFFF):
            with self.subTest(invalid_raw=hex(invalid_raw)), patch.object(client, "call", return_value=invalid_raw.to_bytes(4, "big")):
                with self.assertRaises(collector.ProtocolError):
                    client.read_parameter(error_sensor.address)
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
