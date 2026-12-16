import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))
sys.modules.setdefault("yaml", type("YamlStub", (), {"safe_load": staticmethod(lambda _f: {})}))
import collector


class Tests(unittest.TestCase):
    def test_mqtt_service_requires_host_and_parses_ssl(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError): collector.mqtt_service()
        env = {"MQTT_HOST":"broker", "MQTT_PORT":"8883", "MQTT_USERNAME":"u", "MQTT_PASSWORD":"p", "MQTT_SSL":"true"}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(collector.mqtt_service(), ("broker", 8883, "u", "p", True))

    def test_mqtt_client_sets_tls_when_service_requests_it(self):
        client = type("Client", (), {"username_pw_set":lambda *a:None,"will_set":lambda *a,**k:None,"tls_set":lambda self:setattr(self,"tls",True),"reconnect_delay_set":lambda *a,**k:None,"connect_async":lambda *a,**k:None,"loop_start":lambda self:None})()
        class Mqtt:
            MQTTv311=4
            CallbackAPIVersion=type("Versions",(),{"VERSION2":2})
            def Client(self, **kwargs): self.client=client; return client
        mqtt = Mqtt()
        with patch.dict(sys.modules, {"paho":type("P",(),{"mqtt":type("M",(),{"client":mqtt})}),
                                      "paho.mqtt":type("M",(),{"client":mqtt}),
                                      "paho.mqtt.client":mqtt}):
            result = collector.mqtt_client("broker",8883,"u","p",True)
        self.assertTrue(result.tls)

    def test_discovery_expiry_and_sensor_only(self):
        config = collector.discovery_config(collector.SENSORS[0], "device", "device/status", 900)
        self.assertEqual(config["expire_after"], 900)
        self.assertNotIn("command_topic", config)

    def test_run_fails_fast_if_controller_missing(self):
        with patch.object(collector,"load_options",return_value={"controller_host":" ","update_interval":300}), patch.object(collector,"mqtt_service") as service:
            with self.assertRaisesRegex(ValueError,"controller_host is required"): collector.run()
        service.assert_not_called()

    def test_config_requires_supervisor_mqtt_and_least_privilege(self):
        text=(APP.parent/"config.yaml").read_text()
        self.assertIn("init: false",text)
        self.assertIn("mqtt:need",text)
        self.assertNotIn("host_network: true",text)
        self.assertNotIn("privileged:",text)
        self.assertNotIn("ports:",text)


if __name__ == "__main__": unittest.main()
