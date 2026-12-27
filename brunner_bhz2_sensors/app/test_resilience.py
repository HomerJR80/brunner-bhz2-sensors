"""Reconnect/availability ordering, poll backoff and fatal-config exit behaviour."""
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parent
ADDON = APP.parent
sys.path.insert(0, str(APP))
import collector

STATUS = "brunner_bhz2/status"


class Message:
    def wait_for_publish(self, timeout=None): pass
    def is_published(self): return True


class FakeClient:
    """Broker-side view: `messages` is what the broker would have received, in order."""

    def __init__(self):
        self.messages = []
        self.connected = True
        self.on_connect_hook = None
        self.after_publish = {}
        self.disconnected = False

    def is_connected(self):
        return self.connected

    def publish(self, topic, payload, qos, retain):
        self.messages.append((topic, payload, qos, retain))
        hook = self.after_publish.pop((topic, payload), None)
        if hook:
            hook()
        return Message()

    def disconnect(self): self.disconnected = True
    def loop_stop(self): pass

    def broker_reconnect(self):
        """Broker dropped us (retained LWT -> offline) and paho reconnected."""
        self.messages.append((STATUS, b"offline", 1, True))  # LWT delivered by broker
        self.connected = True
        self.on_connect_hook()

    def factory(self, host, port, username, password, ssl, on_connect):
        self.on_connect_hook = on_connect
        if self.connected:  # paho calls on_connect after the first CONNACK too
            on_connect()
        return self


class Clock:
    def __init__(self): self.now = 1000.0
    def monotonic(self): return self.now


class ScriptedStop:
    """is_set() consumes one script step per loop iteration; callables run as side effects."""

    def __init__(self, script):
        self.script = list(script)

    def is_set(self):
        if not self.script:
            return True
        step = self.script.pop(0)
        if callable(step):
            step()
            return False
        return bool(step)

    def set(self): self.script = []
    def wait(self, _): return False


def make_rpc(log, fail=lambda n: False):
    class Rpc:
        def __init__(self, host): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def login_read_only(self):
            log.append(len(log) + 1)
            if fail(len(log)):
                raise ConnectionError("controller unreachable")
            return "mock-gecan"
        def read_parameter(self, address):
            sensor = collector.SENSOR_BY_ADDRESS[address]
            raw = 100 + len(log)
            return raw, float(raw & 0x7FFF) if sensor.bitfield else float(raw)
    return Rpc


def status_messages(client):
    return [p for t, p, _, _ in client.messages if t == STATUS]


class RunHarness:
    def __init__(self, interval=300, fail=lambda n: False):
        self.client = FakeClient()
        self.polls = []
        self.clock = Clock()
        self.interval = interval
        self.fail = fail

    def run(self, script):
        stop = ScriptedStop(script)
        with (
            patch.object(collector, "load_options", return_value={"controller_host": "mock.invalid", "update_interval": self.interval}),
            patch.object(collector, "mqtt_service", return_value=("mock-broker", 1883, None, None, False)),
            patch.object(collector, "RPCClient", make_rpc(self.polls, self.fail)),
            patch.object(collector.time, "monotonic", self.clock.monotonic),
            patch.object(collector, "WAIT_SLICE", 0),
            patch.object(collector.signal, "signal"),
            patch.object(collector, "ERROR_LOG_DIR", tempfile.mkdtemp(prefix="brunner-test-log-")),
        ):
            collector.run(stop_event_factory=lambda: stop, client_factory=self.client.factory)
        return self.client


class ReconnectAvailabilityTests(unittest.TestCase):
    def test_reconnect_race_after_online_restores_online_without_new_poll(self):
        h = RunHarness()
        # The broker drops the session right after our "online" and delivers the LWT.
        h.client.after_publish[(STATUS, b"online")] = h.client.broker_reconnect
        client = h.run([False, False, False, False])
        self.assertEqual(len(h.polls), 1, "reconnect must not trigger an extra controller poll")
        before_shutdown = status_messages(client)[:-1]
        self.assertEqual(before_shutdown[-1], b"online", status_messages(client))
        self.assertEqual(status_messages(client)[-1], b"offline")  # clean shutdown

    def test_reconnect_resyncs_discovery_and_latest_states_before_online(self):
        h = RunHarness()
        client = h.run([False, False, lambda: h.client.broker_reconnect(), False])
        # The injected LWT is the first "offline" after the first "online"; inspect what follows it.
        first_online = client.messages.index((STATUS, b"online", 1, True))
        idx = next(i for i in range(first_online, len(client.messages)) if client.messages[i][:2] == (STATUS, b"offline"))
        after = client.messages[idx + 1:]
        topics = [t for t, _, _, _ in after]
        self.assertEqual(sum(t.endswith("/config") for t in topics), 17)
        self.assertEqual(sum(t.endswith("/state") for t in topics), 17)
        online_at = topics.index(STATUS)
        self.assertTrue(all(not t.endswith(("/config", "/state")) for t in topics[online_at + 1:]))
        self.assertEqual(after[online_at][1], b"online")

    def test_reconnect_while_unhealthy_republishes_offline_not_online(self):
        h = RunHarness(fail=lambda n: True)
        client = h.run([False, False, lambda: h.client.broker_reconnect(), False])
        self.assertNotIn(b"online", status_messages(client))
        self.assertFalse(any(t.endswith("/state") for t, _, _, _ in client.messages))

    def test_no_messages_queued_while_disconnected_and_latest_values_sent_on_reconnect(self):
        h = RunHarness(interval=10)
        h.client.connected = False

        def advance():
            h.clock.now += 10

        def reconnect():
            h.client.broker_reconnect()

        client = h.run([False, advance, advance, reconnect, False])
        self.assertEqual(len(h.polls), 3)
        # Nothing was handed to paho during the outage (it would be replayed stale later).
        first_offline_lwt = [i for i, m in enumerate(client.messages) if m[0] == STATUS][0]
        self.assertEqual(client.messages[:first_offline_lwt], [])
        states = {t: p for t, p, _, _ in client.messages if t.endswith("/state") and "pump" not in t}
        self.assertTrue(states)
        self.assertTrue(all(p == b"103.0" for t, p in states.items() if not (t.endswith("/burn_phase/state") or "/eos_error_bitfield_" in t)), states)
        self.assertEqual(json.loads(states["brunner_bhz2/eos_error_bitfield_1/state"])["raw"], 103)
        self.assertEqual(states["brunner_bhz2/burn_phase/state"], b"Unbekannt (103)")
        self.assertEqual(status_messages(client)[-2], b"online")

    def test_publish_refuses_to_queue_when_disconnected(self):
        client = FakeClient()
        client.connected = False
        with self.assertRaises(ConnectionError):
            collector.publish(client, "x/state", b"1")
        self.assertEqual(client.messages, [])

    def test_every_successful_poll_reasserts_online(self):
        h = RunHarness(interval=10)
        advance = lambda: setattr(h.clock, "now", h.clock.now + 10)
        client = h.run([False, advance, advance, False])
        self.assertEqual(len(h.polls), 3)
        self.assertEqual(status_messages(client).count(b"online"), 3)

    def test_first_failed_poll_publishes_offline(self):
        h = RunHarness(interval=10, fail=lambda n: n == 2)
        advance = lambda: setattr(h.clock, "now", h.clock.now + 10)
        client = h.run([False, advance, False])
        self.assertEqual(status_messages(client)[-2:], [b"online", b"offline"])

    def test_two_consecutive_failures_publish_offline(self):
        h = RunHarness(interval=10, fail=lambda n: n >= 2)
        advance = lambda: setattr(h.clock, "now", h.clock.now + 10)
        client = h.run([False, advance, False, advance, False])
        self.assertEqual(len(h.polls), 3)
        self.assertEqual(status_messages(client), [b"offline", b"online", b"offline", b"offline"])

    def test_transient_single_poll_failure_keeps_entity_online_until_recovery(self):
        h = RunHarness(interval=10, fail=lambda n: n == 2)
        advance = lambda: setattr(h.clock, "now", h.clock.now + 10)
        client = h.run([False, advance, False, advance, False])
        self.assertEqual(len(h.polls), 3)
        self.assertEqual(status_messages(client), [b"offline", b"online", b"online", b"offline"])
        self.assertTrue(any(topic.endswith("/state") for topic, *_ in client.messages))


class BackoffTests(unittest.TestCase):
    def test_next_poll_delay_never_faster_than_interval_and_capped(self):
        d = collector.next_poll_delay
        self.assertEqual(d(300, 0), 300)
        self.assertEqual(d(300, 1), 300)
        self.assertEqual(d(10, 0), 10)
        self.assertEqual([d(10, n) for n in range(1, 8)], [10, 10, 20, 40, 80, 160, 300])
        self.assertEqual(d(10, 50), 300)
        self.assertEqual(d(3600, 3), 3600)

    def test_run_backs_off_on_consecutive_controller_failures(self):
        h = RunHarness(interval=10, fail=lambda n: True)
        times = []
        rpc = make_rpc(h.polls, h.fail)

        class TimedRpc(rpc):
            def login_read_only(inner):
                times.append(h.clock.now)
                return super().login_read_only()

        tick = lambda: setattr(h.clock, "now", h.clock.now + 1)
        with patch.object(collector, "RPCClient", TimedRpc):
            stop = ScriptedStop([tick] * 60)
            with (
                patch.object(collector, "load_options", return_value={"controller_host": "mock.invalid", "update_interval": 10}),
                patch.object(collector, "mqtt_service", return_value=("b", 1883, None, None, False)),
                patch.object(collector.time, "monotonic", h.clock.monotonic),
                patch.object(collector, "WAIT_SLICE", 0),
                patch.object(collector.signal, "signal"),
            ):
                collector.run(stop_event_factory=lambda: stop, client_factory=h.client.factory)
        self.assertEqual([b - a for a, b in itertools.pairwise(times)], [10, 10, 20])

    def test_ten_second_interval_is_accepted_at_runtime(self):
        h = RunHarness(interval=10)
        client = h.run([False])
        configs = [json.loads(p) for t, p, _, _ in client.messages if t.endswith("/config")]
        self.assertEqual(len(configs), 17)
        self.assertEqual(len(h.polls), 1)
        self.assertIn(b"online", status_messages(client))


class FatalConfigTests(unittest.TestCase):
    def _main_with_options(self, options, env=None):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "options.json"
            if options is not None:
                path.write_text(options)
            env = {"MQTT_HOST": "broker"} if env is None else env
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(collector, "OPTIONS_PATH", str(path)),
                patch.object(collector, "mqtt_client") as factory,
                patch.object(collector.signal, "signal"),
            ):
                rc = collector.main()
            return rc, factory

    def test_fatal_config_errors_exit_with_config_code_before_mqtt(self):
        cases = {
            "blank host": ('{"controller_host":" ","update_interval":300}', None),
            "interval too large": ('{"controller_host":"h","update_interval":3601}', None),
            "interval zero": ('{"controller_host":"h","update_interval":0}', None),
            "interval not int": ('{"controller_host":"h","update_interval":"5"}', None),
            "missing options": (None, None),
            "broken json": ("{", None),
            "no mqtt service": ('{"controller_host":"h","update_interval":300}', {}),
            "bad mqtt port": ('{"controller_host":"h","update_interval":300}', {"MQTT_HOST": "b", "MQTT_PORT": "x"}),
        }
        for name, (options, env) in cases.items():
            with self.subTest(name):
                rc, factory = self._main_with_options(options, env)
                self.assertEqual(rc, collector.EXIT_CONFIG)
                factory.assert_not_called()

    def test_script_entrypoint_exit_code_is_config_code(self):
        with tempfile.TemporaryDirectory() as d:
            options = Path(d) / "options.json"
            options.write_text('{"controller_host":"","update_interval":300}')
            env = {**os.environ, "BRUNNER_OPTIONS_PATH": str(options), "MQTT_HOST": "b"}
            r = subprocess.run([sys.executable, str(APP / "collector.py")], env=env,
                               capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, collector.EXIT_CONFIG, r.stderr)
        self.assertIn("controller_host is required", r.stderr)


class MqttClientTests(unittest.TestCase):
    def _fake_paho(self):
        calls = []

        class Client:
            def __init__(self, **kwargs): calls.append(("init", kwargs))
            def username_pw_set(self, *a): calls.append(("auth", a))
            def will_set(self, *a, **k): calls.append(("will", a, k))
            def tls_set(self): calls.append(("tls",))
            def reconnect_delay_set(self, **k): calls.append(("reconnect_delay", k))
            def connect(self, *a, **k): raise AssertionError("blocking connect must not be used")
            def connect_async(self, *a, **k): calls.append(("connect_async", a, k))
            def loop_start(self): calls.append(("loop_start",))

        mod = type("M", (), {"Client": Client, "MQTTv311": 4,
                             "CallbackAPIVersion": type("V", (), {"VERSION2": 2})})
        return mod, calls

    def test_initial_connect_is_async_with_bounded_backoff(self):
        mod, calls = self._fake_paho()
        seen = []
        pkg = type("Mqtt", (), {"client": mod})
        with patch.dict(sys.modules, {"paho": type("Paho", (), {"mqtt": pkg}), "paho.mqtt": pkg,
                                      "paho.mqtt.client": mod}):
            client = collector.mqtt_client("broker", 1883, None, None, False, on_connect=lambda: seen.append(1))
        names = [c[0] for c in calls]
        self.assertIn("connect_async", names)
        self.assertLess(names.index("connect_async"), names.index("loop_start"))
        delay = next(c[1] for c in calls if c[0] == "reconnect_delay")
        self.assertEqual(delay, {"min_delay": 1, "max_delay": collector.MQTT_RECONNECT_MAX_DELAY})
        client.on_connect(client, None, None, 5, None)  # refused
        self.assertEqual(seen, [])
        client.on_connect(client, None, None, 0, None)
        self.assertEqual(seen, [1])


class ServiceScriptTests(unittest.TestCase):
    SVC = ADDON / "rootfs/etc/services.d/brunner-sensors"

    def test_scripts_are_valid_bash(self):
        for name in ("run", "finish"):
            with self.subTest(name):
                r = subprocess.run(["bash", "-n", str(self.SVC / name)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_finish_halts_container_on_failure_instead_of_restarting(self):
        text = (self.SVC / "finish").read_text()
        self.assertIn("/run/s6/basedir/bin/halt", text)
        self.assertIn("/run/s6-linux-init-container-results/exitcode", text)
        self.assertIn("256", text)
        self.assertIn("finish", (ADDON / "Dockerfile").read_text())
        # S6 may call finish with 256/15 for SIGTERM when stopping a service;
        # this must halt the container, not exit 0 and relaunch the service.
        # SIGKILL (9) also halts, but with a visible warning (possible OOM-kill).
        self.assertIn('if [[ "${signal}" -eq 15 ]]; then', text)
        self.assertIn('if [[ "${signal}" -eq 9 ]]; then', text)
        self.assertIn('SIGKILL', text)
        self.assertIn('exec /run/s6/basedir/bin/halt', text)
        self.assertIn('exit_code=$((128 + signal))', text)
        self.assertNotIn('exit 0  # Normal stop', text)

    def test_run_retries_mqtt_service_lookup_with_bounded_backoff(self):
        text = (self.SVC / "run").read_text()
        self.assertIn("SERVICE_RETRY_DELAYS", text)
        self.assertIn('cut -s -d\' \' -f"${attempt}"', text)
        self.assertIn("SERVICE_RETRY_DELAYS must be a space-separated list", text)
        self.assertIn("exit 78", text)


class ReadmeConsistencyTests(unittest.TestCase):
    def test_readme_matches_config_defaults_and_layout(self):
        import re
        readme = (ADDON / "README.md").read_text()
        config = (ADDON / "config.yaml").read_text()
        self.assertIn("update_interval: 300", config)
        self.assertIn("update_interval: int(10,3600)", config)
        self.assertIn("| `update_interval` | `300` |", readme)
        self.assertIn("10–3600", readme)
        self.assertNotRegex(readme, r"default (is|of) 1 second|source default is 1")
        self.assertNotRegex(readme, r"schema minimum")
        self.assertNotIn("  options.json\n", readme)
        self.assertIn("Observed on this installation:", readme)
        self.assertIn("0.1.9 was running", readme)
        self.assertIn("Version 0.1.20 is installed and publishing under the live Supervisor since 2026-12-27", readme)
        self.assertIn("developed with the assistance of AI coding tools", readme)
        self.assertIn("repository-root `LICENSE` file", readme)
        license_text = (ADDON.parent / "LICENSE").read_text()
        self.assertIn("Copyright (c) 2026 Jörg (HomerJR80)", license_text)
        self.assertIn("Permission is hereby granted", license_text)
        for path in re.findall(r"^  (rootfs/\S+|app/collector\.py|config\.yaml|Dockerfile|build\.yaml|requirements\.txt)$", readme, re.M):
            self.assertTrue((ADDON / path).exists(), path)

    def test_readme_test_count_matches_suite(self):
        import re
        readme = (ADDON / "README.md").read_text()
        match = re.search(r"\((\d+) tests\)", readme)
        self.assertIsNotNone(match)
        assert match is not None
        claimed = int(match.group(1))
        suite = unittest.defaultTestLoader.discover(str(APP), pattern="test_*.py")
        def count(s):
            return sum(count(t) for t in s) if isinstance(s, unittest.TestSuite) else 1
        self.assertEqual(claimed, count(suite))


if __name__ == "__main__": unittest.main()
