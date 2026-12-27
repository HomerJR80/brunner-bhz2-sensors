"""Conservative sensor hardening and repository hygiene checks (no live I/O)."""
import json
import re
import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parent
ADDON = APP.parent
REPO = ADDON.parent
sys.path.insert(0, str(APP))
import collector  # noqa: E402
from test_resilience import RunHarness  # noqa: E402

PUMP_ADDRESSES = {s.address for s in collector.SENSORS if s.key in collector.PUMP_KEYS}


def addon_version():
    return re.search(r'^version: "([^"]+)"$', (ADDON / "config.yaml").read_text(), re.MULTILINE).group(1)


class FakeRpc:
    """Returns a fixed 32-bit getter result for the pump outputs, 0 elsewhere."""

    pump_raw = 0

    def __init__(self, host): pass
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def login_read_only(self): return "mock-gecan"

    def read_parameter(self, address):
        raw = type(self).pump_raw if address in PUMP_ADDRESSES else 0
        return raw, (raw & 0xFFFF) / 1


class PumpStateTests(unittest.TestCase):
    def poll_pump_payloads(self, raw):
        FakeRpc.pump_raw = raw
        orig, collector.RPCClient = collector.RPCClient, FakeRpc
        try:
            _version, values, _bitfields = collector.poll_controller("mock.invalid")
        finally:
            collector.RPCClient = orig
        return {s.key: p for s, p in values if s.key in collector.PUMP_KEYS}

    def test_raw_low16_zero_is_off_and_one_is_on(self):
        for raw, expected in ((0, b"Aus"), (1, b"Ein"), (0x0001_0000, b"Aus"), (0xABCD_0001, b"Ein")):
            with self.subTest(raw=hex(raw)):
                self.assertEqual(set(self.poll_pump_payloads(raw).values()), {expected})

    def test_any_other_raw_value_is_unknown_not_on(self):
        for raw in (2, 3, 10, 0x7FFF, 0x8000, 0xFFFF, 0xFFFF_FFFF):
            with self.subTest(raw=hex(raw)):
                self.assertEqual(set(self.poll_pump_payloads(raw).values()), {b"Unbekannt"})

    def test_pump_enum_options_include_unknown(self):
        for sensor in collector.SENSORS:
            if sensor.key in collector.PUMP_KEYS:
                config = collector.discovery_config(sensor, "dev", "dev/status", 900)
                self.assertEqual(config["options"], ["Aus", "Ein", "Unbekannt"])


class ExpiryTests(unittest.TestCase):
    def test_expiry_is_three_intervals_but_at_least_30_seconds(self):
        self.assertEqual([collector.discovery_expiry(i) for i in (10, 30, 300, 3600)],
                         [30, 90, 900, 10800])

    def test_minimum_interval_discovery_uses_minimum_expiry(self):
        h = RunHarness(interval=10)
        client = h.run([False])
        configs = [json.loads(p) for t, p, _, _ in client.messages if t.endswith("/config")]
        self.assertEqual(len(configs), 17)
        self.assertTrue(all(c["expire_after"] == 30 for c in configs), configs[0]["expire_after"])

    def test_readme_documents_expiry_rule(self):
        self.assertIn("Sensor values expire in Home Assistant", (ADDON / "README.md").read_text())
        self.assertIn("`expire_after` = max(30 s, 3 × `update_interval`)", (ADDON / "README.md").read_text())


class RepositoryHygieneTests(unittest.TestCase):
    def test_supervisor_target_wording_matches_observed_history(self):
        readme = (ADDON / "README.md").read_text()
        self.assertIn("Observed on this installation:", readme)
        self.assertIn("0.1.9 was running", readme)
        self.assertIn("Version 0.1.20 is installed and publishing under the live Supervisor since 2026-12-27", readme)
        self.assertNotIn("Verified target:", readme)

    def test_interval_minimum_is_consistent_in_config_docs_and_runtime(self):
        config = (ADDON / "config.yaml").read_text()
        self.assertIn("update_interval: int(10,3600)", config)
        self.assertIn("display_message: str", config)
        self.assertIn('display_message: ""', config)
        self.assertNotIn("error_log_dir", config)
        self.assertIn("1 MiB", (ADDON / "DOCS.md").read_text())
        docs = (ADDON / "DOCS.md").read_text()
        self.assertIn("10–3600", docs)

    def test_malformed_duplicate_requirements_file_is_removed(self):
        self.assertFalse((APP / "install-requirements.txt").exists())
        self.assertIn("paho-mqtt==2.2.0", (ADDON / "requirements.txt").read_text())

    def test_deprecated_build_yaml_is_removed_and_dockerfile_is_self_contained(self):
        # Supervisor warns that build.yaml is deprecated; this one had no keys left.
        self.assertFalse((ADDON / "build.yaml").exists())
        self.assertRegex((ADDON / "Dockerfile").read_text(), re.compile(r"^FROM ghcr\.io/home-assistant/base-python:\S+$", re.MULTILINE))

    def test_dockerignore_keeps_tests_cache_and_temp_options_out_of_image(self):
        patterns = (ADDON / ".dockerignore").read_text().split()
        for pattern in ("app/test_*.py", "**/__pycache__", "**/*.py[cod]", "app/*-options.json"):
            self.assertIn(pattern, patterns)
        self.assertNotIn("app/collector.py", patterns)

    def test_version_is_consistent_across_config_tests_docs_and_changelog(self):
        version = addon_version()
        self.assertEqual(version, "0.1.20")
        import test_mock_mqtt
        self.assertEqual(test_mock_mqtt.IMAGE, f"local/brunner-bhz2-sensors:{version}")
        readme = (ADDON / "README.md").read_text()
        self.assertIn(f"--build-arg BUILD_VERSION={version} -t local/brunner-bhz2-sensors:{version} .", readme)
        changelog = (ADDON / "CHANGELOG.md").read_text()
        self.assertEqual(re.findall(r"^## (\S+)", changelog, re.MULTILINE)[0], version)

    def test_docs_explain_tls_without_claiming_it_is_never_needed(self):
        docs = (ADDON / "DOCS.md").read_text()
        for text in ("`ssl`", "ssl: false", "ssl: true", "trust store"):
            self.assertIn(text, docs)
        self.assertNotRegex(docs.lower(), r"tls (is )?(never|not) (needed|necessary|required)")
        for doc in (docs, (ADDON / "README.md").read_text()):
            self.assertIn("Supervisor", doc)

    def test_open_points_without_evidence_are_documented_not_guessed(self):
        docs = (ADDON / "DOCS.md").read_text()
        self.assertIn("sentinel", docs)
        self.assertIn("seventeen fixed values", docs)
        self.assertIn("exceeds the 1 MiB cap", docs)
        self.assertIn("/data/error_bitfields.jsonl", docs)

    def test_ci_runs_ruff_shellcheck_unittest_and_image_build(self):
        ci = (REPO / ".github/workflows/ci.yaml").read_text()
        for step in ("ruff check", "shellcheck", "hadolint", "action-addon-linter", "docker build", "python3 -m unittest discover"):
            self.assertIn(step, ci)
        self.assertIn("python-version: \"3.15\"", ci)
        self.assertTrue((REPO / ".github/dependabot.yml").exists())


if __name__ == "__main__": unittest.main()
