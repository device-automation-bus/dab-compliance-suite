import copy
import json
import subprocess
import sys
import unittest
from unittest import mock

import dab_tester
import conformance
import dab.system
import schema
from dab_checker import DabChecker
from jsonschema import ValidationError
from result_json import TestResult
from util.enforcement_manager import EnforcementManager, ValidateCode
from util.settings_resolver import (
    DYNAMIC_ALTERNATIVE,
    DYNAMIC_INVALID,
    extract_settings_map,
    is_number,
    is_setting_descriptor_supported,
    select_alternative_value,
    select_invalid_value,
    values_equal,
)


USER_TV_SETTINGS_LIST = {
    "status": 200,
    "language": ["ko-US", "en-US", "es-US", "es-PR", "fr-CA"],
    "outputResolution": [],
    "memc": True,
    "cec": True,
    "lowLatencyMode": False,
    "matchContentFrameRate": ["Disabled", "EnabledSeamlessOnly", "EnabledAlways"],
    "hdrOutputMode": ["AlwaysHdr", "DisableHdr"],
    "pictureMode": ["Auto", "Dynamic", "Standard", "Movie", "Sports", "Game", "FilmMaker"],
    "audioOutputMode": ["Stereo", "Auto", "MultichannelPcm", "PassThrough"],
    "audioOutputSource": ["NativeSpeaker", "Arc", "WirelessSpeakers"],
    "videoInputSource": ["HDMI1", "HDMI2", "HDMI3", "Home", "Composite", "Tuner"],
    "audioVolume": {"min": 0, "max": 100},
    "mute": True,
    "textToSpeech": True,
    "brightness": {"min": 0, "max": 100},
    "contrast": {"min": 0, "max": 100},
    "timeZone": [
        "America/Adak",
        "Pacific/Honolulu",
        "America/Anchorage",
        "America/Los_Angeles",
        "America/Denver",
        "America/Phoenix",
        "America/Chicago",
        "America/New_York",
        "America/Detroit",
        "America/Kentucky/Louisville",
        "America/Indiana/Indianapolis",
    ],
    "identifierForAdvertising": False,
    "personalizedAds": True,
    "highContrastText": True,
    "screenSaver": True,
    "screenSaverTimeout": {"min": 180, "max": 1800, "values": [180, 600, 1200, 1800]},
}

USER_TV_INITIAL_SETTINGS = {
    "language": "en-US",
    "memc": True,
    "cec": False,
    "matchContentFrameRate": "Disabled",
    "hdrOutputMode": "AlwaysHdr",
    "pictureMode": "Standard",
    "audioOutputMode": "Auto",
    "audioOutputSource": "NativeSpeaker",
    "videoInputSource": "Home",
    "audioVolume": 50,
    "mute": False,
    "textToSpeech": False,
    "brightness": 50,
    "contrast": 50,
    "timeZone": "America/New_York",
    "personalizedAds": True,
    "highContrastText": False,
    "screenSaver": True,
    "screenSaverTimeout": 600,
}


class FakeDabClient:
    """In-memory mock DAB 2.1 device for deterministic conformance tests."""

    def __init__(self, settings_list, current_settings, operations=None, buggy_accept_invalid=False, buggy_no_persist=False):
        self.settings_list = copy.deepcopy(settings_list)
        self.current_settings = copy.deepcopy(current_settings)
        self.operations = operations or [
            "operations/list",
            "system/settings/list",
            "system/settings/get",
            "system/settings/set",
            "health-check/get",
            "version",
        ]
        self.buggy_accept_invalid = buggy_accept_invalid
        self.buggy_no_persist = buggy_no_persist
        self._last_response = "{}"
        self._last_code = 200
        self.history = []

    def discover_devices(self):
        return [{"deviceId": "mock-device-1", "ip": "127.0.0.1"}]

    def response(self):
        return self._last_response

    def last_error_code(self):
        return self._last_code

    def last_error_msg(self):
        return self._last_response

    def _reply(self, code, payload):
        self._last_code = code
        self._last_response = json.dumps(payload)

    def request(self, device_id, topic, body="{}"):
        parsed = json.loads(body) if isinstance(body, str) and body.strip() else (body or {})
        self.history.append((topic, parsed))

        if topic == "version":
            self._reply(200, {"status": 200, "versions": ["2.0", "2.1"]})
            return
        if topic == "health-check/get":
            self._reply(200, {"status": 200, "healthy": True})
            return
        if topic == "operations/list":
            self._reply(200, {"status": 200, "operations": list(self.operations)})
            return
        if topic == "system/settings/list":
            self._reply(self.settings_list.get("status", 200), self.settings_list)
            return
        if topic == "system/settings/get":
            resp = {"status": 200}
            resp.update(copy.deepcopy(self.current_settings))
            self._reply(200, resp)
            return
        if topic == "system/settings/set":
            if not isinstance(parsed, dict) or len(parsed) != 1:
                self._reply(400, {"status": 400, "error": "Invalid set request"})
                return
            (key, val), = parsed.items()
            settings_map = extract_settings_map(self.settings_list)
            supported, _ = is_setting_descriptor_supported(settings_map, key)
            if not supported:
                self._reply(501, {"status": 501, "error": f"Setting {key} not supported"})
                return

            from util.settings_resolver import is_value_supported
            valid = is_value_supported(settings_map, key, val)
            if not valid and not self.buggy_accept_invalid:
                self._reply(400, {"status": 400, "error": f"Setting {key} does not support value {val}"})
                return

            if not self.buggy_no_persist:
                self.current_settings[key] = copy.deepcopy(val)
            self._reply(200, {"status": 200, key: copy.deepcopy(val)})
            return

        self._reply(501, {"status": 501, "error": f"Unsupported topic {topic}"})


def _make_mock_tester(fake_client, dab_version="2.1"):
    tester = dab_tester.DabTester.__new__(dab_tester.DabTester)
    tester.dab_client = fake_client
    tester.dab_checker = DabChecker(tester)
    tester.verbose = False
    tester.dab_version = dab_version
    tester.override_dab_version = dab_version
    tester.logger = dab_tester.LOGGER
    tester.valid_dab_topics = dab_tester.load_valid_dab_topics()
    tester._preflight_before_each_test_or_raise = lambda device_id: None
    tester.return_to_home_after_test = lambda device_id: None
    dab_tester.DAB_VERSION = dab_version
    return tester


def _reset_enforcement_manager():
    em = EnforcementManager()
    em.supported_operations = set()
    em.supported_keys = set()
    em.supported_voice_assistants = set()
    em.supported_settings = None
    em.has_checked_settings = False
    em.supported_applications = set()
    em.available_content_entries = []


class SettingsListValidationTests(unittest.TestCase):
    def setUp(self):
        _reset_enforcement_manager()
        dab_tester.DAB_VERSION = "2.1"

    def _run_settings_list(self, payload_dict):
        tr = TestResult(
            "SystemSettingsListConformance",
            "mock-device-1",
            "system/settings/list",
            "{}",
            "UNKNOWN",
            json.dumps(payload_dict),
            [],
        )
        ok = dab.system.settings_list(tr, durationInMs=20, expectedLatencyMs=200)
        return ok, tr

    def test_valid_dab21_tv_payload_with_screensaver_timeout_values_passes(self):
        ok, _tr = self._run_settings_list(USER_TV_SETTINGS_LIST)
        self.assertTrue(ok)
        self.assertIsNotNone(EnforcementManager().get_supported_settings())

    def test_valid_dab21_payload_with_both_screensaver_fields_matching_passes(self):
        payload = copy.deepcopy(USER_TV_SETTINGS_LIST)
        payload["screenSaverMinTimeout"] = 180
        ok, _tr = self._run_settings_list(payload)
        self.assertTrue(ok)

    def test_valid_dab21_legacy_only_screensaver_min_timeout_passes(self):
        payload = copy.deepcopy(USER_TV_SETTINGS_LIST)
        del payload["screenSaverTimeout"]
        payload["screenSaverMinTimeout"] = 120
        ok, tr = self._run_settings_list(payload)
        self.assertTrue(ok)
        self.assertTrue(any("deprecated" in line.lower() for line in tr.logs))

    def test_valid_dab21_continuous_screensaver_timeout_passes(self):
        payload = copy.deepcopy(USER_TV_SETTINGS_LIST)
        payload["screenSaverTimeout"] = {"min": 60, "max": 1800}
        ok, _tr = self._run_settings_list(payload)
        self.assertTrue(ok)

    def test_valid_dab21_omitting_optional_unsupported_settings_passes(self):
        payload = {
            "status": 200,
            "language": ["en-US", "fr-CA"],
            "mute": True,
            "audioVolume": {"min": 0, "max": 100},
            "screenSaver": True,
            "screenSaverTimeout": {"min": 180, "max": 600, "values": [180, 600]},
        }
        ok, _tr = self._run_settings_list(payload)
        self.assertTrue(ok)

    def test_mismatched_screensaver_min_timeout_fails(self):
        payload = copy.deepcopy(USER_TV_SETTINGS_LIST)
        payload["screenSaverMinTimeout"] = 60  # != screenSaverTimeout.min (180)
        ok, tr = self._run_settings_list(payload)
        self.assertFalse(ok)
        self.assertTrue(any("screenSaverMinTimeout" in line for line in tr.logs))

    def test_unsorted_screensaver_timeout_values_fails(self):
        payload = copy.deepcopy(USER_TV_SETTINGS_LIST)
        payload["screenSaverTimeout"] = {"min": 180, "max": 1800, "values": [180, 1200, 600, 1800]}
        ok, _tr = self._run_settings_list(payload)
        self.assertFalse(ok)

    def test_screensaver_timeout_min_max_mismatch_with_values_fails(self):
        payload = copy.deepcopy(USER_TV_SETTINGS_LIST)
        payload["screenSaverTimeout"] = {"min": 60, "max": 1800, "values": [180, 600, 1800]}
        ok, _tr = self._run_settings_list(payload)
        self.assertFalse(ok)

    def test_scalar_screensaver_timeout_in_list_fails(self):
        payload = copy.deepcopy(USER_TV_SETTINGS_LIST)
        payload["screenSaverTimeout"] = 600
        ok, _tr = self._run_settings_list(payload)
        self.assertFalse(ok)

    def test_invalid_enum_value_in_list_fails(self):
        payload = copy.deepcopy(USER_TV_SETTINGS_LIST)
        payload["audioOutputMode"] = ["Stereo", "Manual"]
        ok, _tr = self._run_settings_list(payload)
        self.assertFalse(ok)

    def test_inverted_numeric_range_fails(self):
        payload = copy.deepcopy(USER_TV_SETTINGS_LIST)
        payload["brightness"] = {"min": 100, "max": 0}
        ok, _tr = self._run_settings_list(payload)
        self.assertFalse(ok)

    def test_unknown_extra_key_in_dab21_list_fails(self):
        payload = copy.deepcopy(USER_TV_SETTINGS_LIST)
        payload["screensaverTimeout"] = {"min": 60, "max": 600}
        ok, _tr = self._run_settings_list(payload)
        self.assertFalse(ok)

    def test_invalid_language_tag_and_timezone_fail(self):
        bad_lang = copy.deepcopy(USER_TV_SETTINGS_LIST)
        bad_lang["language"] = ["en_US"]
        self.assertFalse(self._run_settings_list(bad_lang)[0])

        bad_tz = copy.deepcopy(USER_TV_SETTINGS_LIST)
        bad_tz["timeZone"] = ["Mars/Olympus"]
        self.assertFalse(self._run_settings_list(bad_tz)[0])


class SettingsGetAndSetValidatorTests(unittest.TestCase):
    def setUp(self):
        _reset_enforcement_manager()
        dab_tester.DAB_VERSION = "2.1"

    def test_settings_get_rejects_deprecated_list_only_screensaver_min_timeout(self):
        payload = {"status": 200, "screenSaver": True, "screenSaverTimeout": 600, "screenSaverMinTimeout": 180}
        tr = TestResult("Get", "dev", "system/settings/get", "{}", "UNKNOWN", json.dumps(payload), [])
        self.assertFalse(dab.system.settings_get(tr, durationInMs=10, expectedLatencyMs=750))

    def test_settings_set_requires_echoed_key_and_matching_value(self):
        tr_ok = TestResult(
            "Set", "dev", "system/settings/set",
            json.dumps({"screenSaverTimeout": 180}),
            "UNKNOWN",
            json.dumps({"status": 200, "screenSaverTimeout": 180}),
            [],
        )
        self.assertTrue(dab.system.settings_set(tr_ok, durationInMs=10, expectedLatencyMs=5000))

        tr_missing = TestResult(
            "Set", "dev", "system/settings/set",
            json.dumps({"screenSaverTimeout": 180}),
            "UNKNOWN",
            json.dumps({"status": 200}),
            [],
        )
        self.assertFalse(dab.system.settings_set(tr_missing, durationInMs=10, expectedLatencyMs=5000))

        tr_mismatch = TestResult(
            "Set", "dev", "system/settings/set",
            json.dumps({"screenSaverTimeout": 180}),
            "UNKNOWN",
            json.dumps({"status": 200, "screenSaverTimeout": 600}),
            [],
        )
        self.assertFalse(dab.system.settings_set(tr_mismatch, durationInMs=10, expectedLatencyMs=5000))


class SettingsResolverTests(unittest.TestCase):
    def test_select_alternative_value_for_all_descriptor_types(self):
        smap = extract_settings_map(USER_TV_SETTINGS_LIST)
        smap["outputResolution"] = [
            {"width": 3840, "height": 2160, "frequency": 60},
            {"width": 1920, "height": 1080, "frequency": 60},
        ]
        smap["identifierForAdvertising"] = True

        # Boolean toggle
        val, changed, _ = select_alternative_value(smap, "screenSaver", current_value=True, has_current=True)
        self.assertIs(val, False)
        self.assertTrue(changed)

        # Enum/list picks different value
        val, changed, _ = select_alternative_value(smap, "language", current_value="ko-US", has_current=True)
        self.assertEqual(val, "en-US")
        self.assertTrue(changed)

        # Resolution list handles int/float equality
        val, changed, _ = select_alternative_value(
            smap,
            "outputResolution",
            current_value={"width": 3840, "height": 2160, "frequency": 60.0},
            has_current=True,
        )
        self.assertEqual(val, {"width": 1920, "height": 1080, "frequency": 60})
        self.assertTrue(changed)

        # Discrete screenSaverTimeout values
        val, changed, _ = select_alternative_value(smap, "screenSaverTimeout", current_value=180, has_current=True)
        self.assertEqual(val, 600)
        self.assertTrue(changed)

        # Continuous range picks alternative even when current == midpoint
        val, changed, _ = select_alternative_value(smap, "audioVolume", current_value=50, has_current=True)
        self.assertNotEqual(val, 50)
        self.assertTrue(0 <= val <= 100)
        self.assertTrue(changed)

        # identifierForAdvertising is read-only/OS-managed (cannot be set via system/settings/set)
        orig_ifa = "38400000-8cf0-11bd-b23e-10b96e40000d"
        val, changed, note = select_alternative_value(smap, "identifierForAdvertising", current_value=orig_ifa, has_current=True)
        self.assertIsNone(val)
        self.assertFalse(changed)
        self.assertIn("read-only", note)
        inv_ifa, inv_note = select_invalid_value(smap, "identifierForAdvertising")
        self.assertIsNone(inv_ifa)
        self.assertIn("read-only", inv_note)

    def test_screensaver_timeout_discrete_and_legacy_invalid_values(self):
        smap = extract_settings_map(USER_TV_SETTINGS_LIST)
        invalid, _ = select_invalid_value(smap, "screenSaverTimeout")
        self.assertEqual(invalid, 240)
        self.assertNotIn(invalid, smap["screenSaverTimeout"]["values"])

        # Legacy screenSaverMinTimeout-only device
        legacy_map = {"screenSaver": True, "screenSaverMinTimeout": 120}
        self.assertTrue(is_setting_descriptor_supported(legacy_map, "screenSaverTimeout")[0])
        alt, changed, _ = select_alternative_value(legacy_map, "screenSaverTimeout", current_value=120, has_current=True)
        self.assertGreaterEqual(alt, 120)
        self.assertNotEqual(alt, 120)
        self.assertTrue(changed)
        invalid_legacy, _ = select_invalid_value(legacy_map, "screenSaverTimeout")
        self.assertLess(invalid_legacy, 120)

    def test_single_option_list_returns_idempotent_choice(self):
        smap = {"audioOutputSource": ["HDMI"]}
        val, changed, _ = select_alternative_value(smap, "audioOutputSource", current_value="HDMI", has_current=True)
        self.assertEqual(val, "HDMI")
        self.assertFalse(changed)


class ConformanceSuiteSettingsEndToEndTests(unittest.TestCase):
    def setUp(self):
        _reset_enforcement_manager()

    def test_conformance_has_no_hardcoded_positive_setting_values_and_no_min_timeout_set(self):
        settings_cases = [
            tc for tc in conformance.CONFORMANCE_TEST_CASE if tc[0] == "system/settings/set"
        ]
        self.assertGreater(len(settings_cases), 30)
        for tc in settings_cases:
            body_obj = json.loads(tc[1])
            (key, val), = body_obj.items()
            is_negative = tc[6]
            self.assertNotEqual(key, "screenSaverMinTimeout", "Deprecated read-only screenSaverMinTimeout must not be set.")
            self.assertNotEqual(key, "identifierForAdvertising", "OS-managed read-only identifierForAdvertising must not be set.")
            if not is_negative:
                self.assertEqual(
                    val,
                    DYNAMIC_ALTERNATIVE,
                    f"Positive setting test for '{key}' must be resolved dynamically, not hardcoded ({val!r}).",
                )
            elif key in ("audioVolume", "screenSaverTimeout", "brightness", "contrast") and "Negative Test" in tc[4]:
                self.assertEqual(
                    val,
                    DYNAMIC_INVALID,
                    f"Range/discrete negative test for '{key}' must be resolved dynamically, not hardcoded ({val!r}).",
                )

    def test_end_to_end_all_settings_conformance_cases_on_mock_tv(self):
        fake = FakeDabClient(USER_TV_SETTINGS_LIST, USER_TV_INITIAL_SETTINGS)
        tester = _make_mock_tester(fake, dab_version="2.1")

        settings_cases = [
            tc
            for tc in conformance.CONFORMANCE_TEST_CASE
            if tc[0] in ("system/settings/list", "system/settings/get", "system/settings/set")
        ]

        unsupported_keys = {"outputResolution", "lowLatencyMode", "identifierForAdvertising"}
        for tc in settings_cases:
            topic = tc[0]
            title = tc[4]
            is_negative = tc[6]
            before_history_len = len(fake.history)
            before_state = copy.deepcopy(fake.current_settings)

            result = tester.Execute("mock-device-1", tc)

            if topic == "system/settings/set":
                key = next(iter(json.loads(tc[1]).keys()))
                if key in unsupported_keys:
                    self.assertEqual(result.test_result, "OPTIONAL_FAILED", f"{title} should be OPTIONAL_FAILED")
                    # Must not have attempted system/settings/set on unsupported setting
                    set_calls = [t for t, _ in fake.history[before_history_len:] if t == "system/settings/set"]
                    self.assertEqual(set_calls, [], f"Unexpected set call for unsupported setting '{key}'")
                else:
                    self.assertEqual(result.test_result, "PASS", f"{title} failed: {result.logs}")
                    if not is_negative:
                        # Must have sent an alternative value different from original, then restored original!
                        sent_sets = [body for t, body in fake.history[before_history_len:] if t == "system/settings/set"]
                        self.assertEqual(len(sent_sets), 2, f"{title} expected [set(alt), restore(orig)], got {sent_sets}")
                        self.assertFalse(
                            values_equal(sent_sets[0][key], before_state[key]),
                            f"{title} did not choose an alternative value: orig={before_state[key]!r}, sent={sent_sets[0][key]!r}",
                        )
                        self.assertTrue(
                            values_equal(sent_sets[1][key], before_state[key]),
                            f"{title} did not restore original value: orig={before_state[key]!r}, restored={sent_sets[1][key]!r}",
                        )
                    else:
                        # Properly rejected negative test should NOT send a redundant restore set
                        sent_sets = [body for t, body in fake.history[before_history_len:] if t == "system/settings/set"]
                        self.assertEqual(len(sent_sets), 1, f"Negative test {title} should only issue 1 set attempt")
                        if key == "screenSaverTimeout" and "Negative Test" in title:
                            self.assertEqual(sent_sets[0]["screenSaverTimeout"], 240)
            else:
                self.assertEqual(result.test_result, "PASS", f"{topic}/{title} failed: {result.logs}")

            # Device state must be identical to initial state after EVERY test case!
            self.assertEqual(fake.current_settings, USER_TV_INITIAL_SETTINGS, f"State leaked after {topic}/{title}")

    def test_negative_test_fails_and_restores_when_buggy_device_accepts_invalid_value(self):
        fake = FakeDabClient(USER_TV_SETTINGS_LIST, USER_TV_INITIAL_SETTINGS, buggy_accept_invalid=True)
        tester = _make_mock_tester(fake, dab_version="2.1")

        neg_sst = next(
            tc for tc in conformance.CONFORMANCE_TEST_CASE
            if tc[0] == "system/settings/set" and tc[4] == "Set Screen Saver Timeout - Negative Test"
        )
        result = tester.Execute("mock-device-1", neg_sst)
        self.assertEqual(result.test_result, "FAILED")
        # Even though the buggy device accepted 240, restore must have put 600 back!
        self.assertEqual(fake.current_settings["screenSaverTimeout"], 600)

    def test_positive_test_fails_when_device_does_not_persist_setting(self):
        fake = FakeDabClient(USER_TV_SETTINGS_LIST, USER_TV_INITIAL_SETTINGS, buggy_no_persist=True)
        tester = _make_mock_tester(fake, dab_version="2.1")

        pos_sst = next(
            tc for tc in conformance.CONFORMANCE_TEST_CASE
            if tc[0] == "system/settings/set" and tc[4] == "Set Screen Saver Timeout"
        )
        result = tester.Execute("mock-device-1", pos_sst)
        self.assertEqual(result.test_result, "FAILED")


class EnforcementAndFunctionalHelperTests(unittest.TestCase):
    def setUp(self):
        _reset_enforcement_manager()

    def test_enforcement_manager_is_setting_supported_dab21(self):
        em = EnforcementManager()
        em.set_supported_settings(USER_TV_SETTINGS_LIST)

        self.assertEqual(em.is_setting_supported("brightness"), ValidateCode.SUPPORT)
        self.assertEqual(em.is_setting_supported("brightness", 50), ValidateCode.SUPPORT)
        self.assertEqual(em.is_setting_supported("brightness", 150), ValidateCode.UNSUPPORT)
        self.assertEqual(em.is_setting_supported("contrast", 100), ValidateCode.SUPPORT)
        self.assertEqual(em.is_setting_supported("audioVolume", 0), ValidateCode.SUPPORT)
        self.assertEqual(em.is_setting_supported("screenSaverTimeout"), ValidateCode.SUPPORT)
        self.assertEqual(em.is_setting_supported("screenSaverTimeout", 600), ValidateCode.SUPPORT)
        self.assertEqual(em.is_setting_supported("screenSaverTimeout", 240), ValidateCode.UNSUPPORT)
        self.assertEqual(em.is_setting_supported("outputResolution"), ValidateCode.UNSUPPORT)
        self.assertEqual(em.is_setting_supported("lowLatencyMode"), ValidateCode.UNSUPPORT)
        self.assertEqual(em.is_setting_supported("identifierForAdvertising"), ValidateCode.UNSUPPORT)

        # Legacy screenSaverMinTimeout fallback
        em.set_supported_settings({"status": 200, "screenSaver": True, "screenSaverMinTimeout": 120})
        self.assertEqual(em.is_setting_supported("screenSaverTimeout"), ValidateCode.SUPPORT)
        self.assertEqual(em.is_setting_supported("screenSaverTimeout", 180), ValidateCode.SUPPORT)
        self.assertEqual(em.is_setting_supported("screenSaverTimeout", 60), ValidateCode.UNSUPPORT)

    def test_functional_helpers_require_capabilities_and_screensaver_min_timeout(self):
        from functionals import functional_helpers

        # Device with PR #9 screenSaverTimeout.min=180 (omits deprecated screenSaverMinTimeout)
        fake = FakeDabClient(USER_TV_SETTINGS_LIST, USER_TV_INITIAL_SETTINGS)
        tester = _make_mock_tester(fake, dab_version="2.1")
        tr = TestResult("Func", "mock-device-1", "system/settings/set", "{}", "UNKNOWN", "", [])
        logs = []
        self.assertTrue(
            functional_helpers.require_capabilities(
                tester, "mock-device-1", "ops: system/settings/set | settings: language, brightness, screenSaverTimeout", tr, logs
            )
        )
        # min=180 >= 60 → skipped/OPTIONAL_FAILED cleanly without crashing
        self.assertFalse(functional_helpers.check_min_screensaver_timeout(tester, "mock-device-1", tr, logs))
        self.assertEqual(tr.test_result, "OPTIONAL_FAILED")

        # Device with PR #9 screenSaverTimeout.min=30 → allowed (< 60s)
        _reset_enforcement_manager()
        short_list = copy.deepcopy(USER_TV_SETTINGS_LIST)
        short_list["screenSaverTimeout"] = {"min": 30, "max": 600, "values": [30, 60, 300, 600]}
        fake_short = FakeDabClient(short_list, USER_TV_INITIAL_SETTINGS)
        tester_short = _make_mock_tester(fake_short, dab_version="2.1")
        tr_short = TestResult("Func2", "mock-device-1", "system/settings/set", "{}", "UNKNOWN", "", [])
        self.assertTrue(functional_helpers.check_min_screensaver_timeout(tester_short, "mock-device-1", tr_short, []))

        # Legacy device with only screenSaverMinTimeout=30 → still works via fallback
        _reset_enforcement_manager()
        legacy_list = {"status": 200, "screenSaver": True, "screenSaverMinTimeout": 30}
        fake_legacy = FakeDabClient(legacy_list, {"screenSaver": True, "screenSaverTimeout": 60})
        tester_legacy = _make_mock_tester(fake_legacy, dab_version="2.1")
        tr_legacy = TestResult("Func3", "mock-device-1", "system/settings/set", "{}", "UNKNOWN", "", [])
        self.assertTrue(functional_helpers.check_min_screensaver_timeout(tester_legacy, "mock-device-1", tr_legacy, []))

    def test_dab20_settings_list_and_get_enum_validation(self):
        dab_tester.DAB_VERSION = "2.0"
        payload_20 = {
            "status": 200,
            "language": ["en-US"],
            "outputResolution": [{"width": 1920, "height": 1080, "frequency": 60}],
            "memc": False,
            "cec": True,
            "lowLatencyMode": False,
            "matchContentFrameRate": ["Disabled"],
            "hdrOutputMode": ["AlwaysHdr"],
            "pictureMode": ["Standard"],
            "audioOutputMode": ["Stereo"],
            "audioOutputSource": ["HDMI"],
            "videoInputSource": [],
            "audioVolume": {"min": 0, "max": 100},
            "mute": True,
            "textToSpeech": False,
        }
        tr = TestResult("List20", "dev", "system/settings/list", "{}", "UNKNOWN", json.dumps(payload_20), [])
        self.assertTrue(dab.system.settings_list(tr, durationInMs=10, expectedLatencyMs=200))

        # Invalid enum in settings/get must fail
        tr_get_bad = TestResult(
            "GetBad", "dev", "system/settings/get", "{}", "UNKNOWN",
            json.dumps({"status": 200, "audioOutputMode": "Manual"}), [],
        )
        self.assertFalse(dab.system.settings_get(tr_get_bad, durationInMs=10, expectedLatencyMs=750))

    def test_edge_cases_nan_newlines_fallback_tz_and_empty_cache(self):
        # Non-finite floats and booleans are rejected by is_number
        self.assertFalse(is_number(float("nan")))
        self.assertFalse(is_number(float("inf")))
        self.assertFalse(is_number(float("-inf")))
        self.assertFalse(is_number(True))
        self.assertTrue(is_number(0))
        self.assertTrue(is_number(59.94))

        # Direct semantic check raises ValidationError (never TypeError) on malformed scalar
        with self.assertRaises(ValidationError):
            schema.validate_list_system_settings_semantics({"status": 200, "screenSaverTimeout": 600})
        with self.assertRaises(ValidationError):
            schema.validate_list_system_settings_semantics({"status": 200, "audioVolume": {"min": 0, "max": float("nan")}})

        # Trailing newline bypass is blocked
        with self.assertRaises(ValidationError):
            schema.validate_list_system_settings_semantics({"status": 200, "language": ["en-US\n"]})
        with self.assertRaises(ValidationError):
            schema.validate_list_system_settings_semantics({"status": 200, "timeZone": ["UTC\n"]})

        # Timezone fallback regex works when zoneinfo tzdata is unavailable
        with mock.patch.object(schema, "_get_available_timezones", return_value=frozenset()):
            schema.validate_list_system_settings_semantics({"status": 200, "timeZone": ["UTC", "America/New_York", "America/Indiana/Indianapolis"]})
            with self.assertRaises(ValidationError):
                schema.validate_list_system_settings_semantics({"status": 200, "timeZone": ["UTC\n"]})
            with self.assertRaises(ValidationError):
                schema.validate_list_system_settings_semantics({"status": 200, "timeZone": ["not a timezone"]})

        # Negative screenSaverTimeout descriptor is rejected; unsorted discrete values still yield valid invalid pick
        self.assertFalse(is_setting_descriptor_supported({"screenSaverTimeout": {"min": -5, "max": 60}}, "screenSaverTimeout")[0])
        unsorted_invalid, _ = select_invalid_value(
            {"screenSaverTimeout": {"min": 180, "max": 1800, "values": [1800, 180, 600]}},
            "screenSaverTimeout",
        )
        self.assertNotIn(unsorted_invalid, [180, 600, 1800])

        # Valid empty settings/list {"status": 200} is cached and not refetched repeatedly
        _reset_enforcement_manager()
        fake_empty = FakeDabClient({"status": 200}, {})
        tester_empty = _make_mock_tester(fake_empty, dab_version="2.1")
        tester_empty.dab_checker.resolve_settings_set_request("mock-device-1", '{"mute": "<dynamic>"}', is_negative=False)
        tester_empty.dab_checker.resolve_settings_set_request("mock-device-1", '{"cec": "<dynamic>"}', is_negative=False)
        list_calls = [t for t, _ in fake_empty.history if t == "system/settings/list"]
        self.assertEqual(len(list_calls), 1)

        # Falsy current values (0, False) are captured, mutated, and restored cleanly
        _reset_enforcement_manager()
        fake_falsy = FakeDabClient(
            {"status": 200, "audioVolume": {"min": 0, "max": 100}, "mute": True},
            {"audioVolume": 0, "mute": False},
        )
        tester_falsy = _make_mock_tester(fake_falsy, dab_version="2.1")
        for title in ("audioVolume", "mute"):
            tc = next(c for c in conformance.CONFORMANCE_TEST_CASE if c[0] == "system/settings/set" and c[4] == title)
            res = tester_falsy.Execute("mock-device-1", tc)
            self.assertEqual(res.test_result, "PASS")
        self.assertEqual(fake_falsy.current_settings, {"audioVolume": 0, "mute": False})

    def test_standalone_schema_and_conformance_import_order(self):
        # Verify circular import between schema <-> dab_tester is eliminated.
        proc = subprocess.run(
            [sys.executable, "-c", "import schema, conformance"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Standalone import failed: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()
