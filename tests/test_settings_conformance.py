import copy
import json
from pathlib import Path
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

REPO_ROOT = Path(__file__).resolve().parent.parent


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


def _mock_device_accepts_setting(settings_list, key, val):
    """Independent mock-device validation oracle (avoids coupling to settings_resolver)."""
    if key not in settings_list:
        if key == "screenSaverTimeout" and isinstance(settings_list.get("screenSaverMinTimeout"), (int, float)):
            mn = settings_list["screenSaverMinTimeout"]
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                return True, False
            return True, val >= mn
        return False, False

    desc = settings_list[key]
    if isinstance(desc, bool):
        if not desc:
            return False, False
        if key == "identifierForAdvertising":
            return True, isinstance(val, str)
        return True, isinstance(val, bool)
    if isinstance(desc, list):
        if not desc:
            return False, False
        return True, val in desc
    if isinstance(desc, dict) and "min" in desc and "max" in desc:
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return True, False
        if key == "screenSaverTimeout" and "values" in desc:
            return True, val in desc["values"]
        return True, desc["min"] <= val <= desc["max"]
    return False, False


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
            supported, valid = _mock_device_accepts_setting(self.settings_list, key, val)
            if not supported:
                self._reply(501, {"status": 501, "error": f"Setting {key} not supported"})
                return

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
        self._orig_dab_version = dab_tester.DAB_VERSION
        _reset_enforcement_manager()
        dab_tester.DAB_VERSION = "2.1"

    def tearDown(self):
        dab_tester.DAB_VERSION = self._orig_dab_version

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

    def test_screensaver_timeout_values_duplicates_empty_max_mismatch_and_negative_min_fail(self):
        dup = copy.deepcopy(USER_TV_SETTINGS_LIST)
        dup["screenSaverTimeout"] = {"min": 180, "max": 600, "values": [180, 180, 600]}
        self.assertFalse(self._run_settings_list(dup)[0])

        empty = copy.deepcopy(USER_TV_SETTINGS_LIST)
        empty["screenSaverTimeout"] = {"min": 180, "max": 600, "values": []}
        self.assertFalse(self._run_settings_list(empty)[0])

        max_mismatch = copy.deepcopy(USER_TV_SETTINGS_LIST)
        max_mismatch["screenSaverTimeout"] = {"min": 180, "max": 1800, "values": [180, 600, 1200]}
        self.assertFalse(self._run_settings_list(max_mismatch)[0])

        neg_min = copy.deepcopy(USER_TV_SETTINGS_LIST)
        del neg_min["screenSaverTimeout"]
        neg_min["screenSaverMinTimeout"] = -10
        self.assertFalse(self._run_settings_list(neg_min)[0])

        with self.assertRaises(ValidationError):
            schema.validate_list_system_settings_semantics({"status": 200, "screenSaverMinTimeout": -1})
        with self.assertRaises(ValidationError):
            schema.validate_list_system_settings_semantics({"status": 200, "screenSaverTimeout": {"min": -5, "max": 60}})

    def test_output_resolution_bounds_extra_key_and_nan_inf_fail(self):
        # width <= 0
        bad_w = copy.deepcopy(USER_TV_SETTINGS_LIST)
        bad_w["outputResolution"] = [{"width": 0, "height": 1080, "frequency": 60}]
        self.assertFalse(self._run_settings_list(bad_w)[0])

        # extra key
        extra_k = copy.deepcopy(USER_TV_SETTINGS_LIST)
        extra_k["outputResolution"] = [{"width": 1920, "height": 1080, "frequency": 60, "hdr": True}]
        self.assertFalse(self._run_settings_list(extra_k)[0])

        # NaN / Infinity in JSON string rejected by strict JSON parser in list/get/set
        for bad_freq in ("NaN", "Infinity", "-Infinity"):
            raw_list = f'{{"status": 200, "outputResolution": [{{"width": 1920, "height": 1080, "frequency": {bad_freq}}}]}}'
            with self.assertRaises(ValidationError):
                schema.dab_response_validator.validate_list_system_settings_schema(raw_list)
            raw_get = f'{{"status": 200, "outputResolution": {{"width": 1920, "height": 1080, "frequency": {bad_freq}}}}}'
            with self.assertRaises(ValidationError):
                schema.dab_response_validator.validate_get_system_settings_response_schema(raw_get)
            with self.assertRaises(ValidationError):
                schema.dab_response_validator.validate_set_system_settings_response_schema(raw_get)

        # Direct Python dict semantic validation also rejects NaN/inf frequency
        with self.assertRaises(ValidationError):
            schema.validate_list_system_settings_semantics(
                {"status": 200, "outputResolution": [{"width": 1920, "height": 1080, "frequency": float("nan")}]}
            )
        with self.assertRaises(ValidationError):
            schema.validate_system_settings_semantics(
                {"status": 200, "outputResolution": {"width": 1920, "height": 1080, "frequency": float("inf")}}
            )

    def test_dab21_error_response_rejects_extra_properties(self):
        with self.assertRaises(ValidationError):
            schema.dab_response_validator.validate_list_system_settings_schema(
                json.dumps({"status": 500, "error": "boom", "extra": 123})
            )
        # Valid status != 200 with only status + error passes schema
        schema.dab_response_validator.validate_list_system_settings_schema(
            json.dumps({"status": 500, "error": "boom"})
        )


class SettingsGetAndSetValidatorTests(unittest.TestCase):
    def setUp(self):
        self._orig_dab_version = dab_tester.DAB_VERSION
        _reset_enforcement_manager()
        dab_tester.DAB_VERSION = "2.1"

    def tearDown(self):
        dab_tester.DAB_VERSION = self._orig_dab_version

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

    def test_resolver_robustness_against_malformed_dicts_large_ints_and_integral_floats(self):
        # Synthetic sentinel key in raw device payload must never raise KeyError
        malformed = {"screenSaverTimeout": {"_legacy_min_only": True}}
        supported, _ = is_setting_descriptor_supported(malformed, "screenSaverTimeout")
        self.assertFalse(supported)
        val, changed, _ = select_alternative_value(malformed, "screenSaverTimeout")
        self.assertIsNone(val)
        self.assertFalse(changed)

        # Very large ints must not raise OverflowError; 2**53 != 2**53 + 1 must not lose precision
        huge = 10**400
        self.assertTrue(is_number(huge))
        self.assertTrue(values_equal(huge, huge))
        self.assertFalse(values_equal(2**53, 2**53 + 1))
        self.assertTrue(values_equal(60, 60.0))

        # Integral float bounds normalize to clean integers
        fmap = {"brightness": {"min": 0.0, "max": 15.0}}
        alt, changed, _ = select_alternative_value(fmap, "brightness", current_value=7, has_current=True)
        self.assertIsInstance(alt, int)
        self.assertTrue(changed)
        self.assertNotEqual(alt, 7)

        # 'values' is only interpreted for screenSaverTimeout (not other numeric ranges)
        non_sst = {"brightness": {"min": 0, "max": 100, "values": [10, 20]}}
        alt_b, _, _ = select_alternative_value(non_sst, "brightness", current_value=10, has_current=True)
        self.assertEqual(alt_b, 50)

        # Continuous screenSaverTimeout negative uses +60 offset consistently
        cont_sst = {"screenSaverTimeout": {"min": 60, "max": 600}}
        inv_cont, _ = select_invalid_value(cont_sst, "screenSaverTimeout")
        self.assertEqual(inv_cont, 660)


class ConformanceSuiteSettingsEndToEndTests(unittest.TestCase):
    def setUp(self):
        self._orig_dab_version = dab_tester.DAB_VERSION
        _reset_enforcement_manager()

    def tearDown(self):
        dab_tester.DAB_VERSION = self._orig_dab_version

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

        unsupported_keys = {"outputResolution", "lowLatencyMode"}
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

    def test_read_only_settings_blocked_upfront_without_get_for_dynamic_and_literal(self):
        settings_list = copy.deepcopy(USER_TV_SETTINGS_LIST)
        settings_list["identifierForAdvertising"] = True
        settings_list["screenSaverMinTimeout"] = 180
        fake = FakeDabClient(settings_list, USER_TV_INITIAL_SETTINGS)
        tester = _make_mock_tester(fake, dab_version="2.1")

        for body, is_neg in (
            ('{"identifierForAdvertising": "<dynamic>"}', False),
            ('{"identifierForAdvertising": "<dynamic_invalid>"}', True),
            ('{"identifierForAdvertising": "38400000-8cf0-11bd-b23e-10b96e40000d"}', False),
            ('{"identifierForAdvertising": true}', True),
            ('{"screenSaverMinTimeout": "<dynamic>"}', False),
            ('{"screenSaverMinTimeout": 60}', False),
        ):
            before = len(fake.history)
            resolved, restore, vc, _log = tester.dab_checker.resolve_settings_set_request(
                "mock-device-1", body, is_negative=is_neg
            )
            self.assertEqual(vc, ValidateCode.UNSUPPORT)
            self.assertIsNone(resolved)
            self.assertIsNone(restore)
            # Must not waste system/settings/get or system/settings/list calls on read-only keys
            self.assertEqual(fake.history[before:], [])

    def test_settings_list_schema_failure_clears_cache_and_downstream_refetches(self):
        bad_list = copy.deepcopy(USER_TV_SETTINGS_LIST)
        bad_list["audioOutputMode"] = ["Stereo", "InvalidMode"]
        fake = FakeDabClient(bad_list, USER_TV_INITIAL_SETTINGS)
        tester = _make_mock_tester(fake, dab_version="2.1")

        # settings_list validator fails and clears EnforcementManager cache
        tr = TestResult("List", "mock-device-1", "system/settings/list", "{}", "UNKNOWN", json.dumps(bad_list), [])
        self.assertFalse(dab.system.settings_list(tr, durationInMs=10, expectedLatencyMs=200))
        self.assertIsNone(EnforcementManager().get_supported_settings())

        # Downstream set test for an unrelated valid setting still refetches and works
        resolved, restore, vc, _log = tester.dab_checker.resolve_settings_set_request(
            "mock-device-1", '{"mute": "<dynamic>"}', is_negative=False
        )
        self.assertEqual(vc, ValidateCode.SUPPORT)
        self.assertEqual(json.loads(resolved), {"mute": True})
        self.assertIsNotNone(restore)
        self.assertEqual([t for t, _ in fake.history if t == "system/settings/list"], ["system/settings/list"])

    def test_settings_list_error_cached_to_avoid_repeated_fetches(self):
        fake = FakeDabClient({"status": 500, "error": "internal error"}, {})
        tester = _make_mock_tester(fake, dab_version="2.1")

        for body in ('{"mute": "<dynamic>"}', '{"cec": "<dynamic>"}', '{"language": "<dynamic>"}'):
            _, _, vc, _ = tester.dab_checker.resolve_settings_set_request("mock-device-1", body, is_negative=False)
            self.assertEqual(vc, ValidateCode.UNSUPPORT)

        list_calls = [t for t, _ in fake.history if t == "system/settings/list"]
        self.assertEqual(len(list_calls), 1)

    def test_missing_current_key_and_idempotent_single_option_skip_restore(self):
        # Missing key in system/settings/get proceeds without restore
        fake_missing = FakeDabClient({"status": 200, "mute": True}, {})
        tester_missing = _make_mock_tester(fake_missing, dab_version="2.1")
        resolved, restore, vc, _ = tester_missing.dab_checker.resolve_settings_set_request(
            "mock-device-1", '{"mute": "<dynamic>"}', is_negative=False
        )
        self.assertEqual(vc, ValidateCode.SUPPORT)
        self.assertEqual(json.loads(resolved), {"mute": True})
        self.assertIsNone(restore)

        # Single-option setting already at current value skips redundant restore
        _reset_enforcement_manager()
        fake_single = FakeDabClient({"status": 200, "audioOutputSource": ["HDMI"]}, {"audioOutputSource": "HDMI"})
        tester_single = _make_mock_tester(fake_single, dab_version="2.1")
        tc = next(c for c in conformance.CONFORMANCE_TEST_CASE if c[0] == "system/settings/set" and c[4] == "audioOutputSource")
        res = tester_single.Execute("mock-device-1", tc)
        self.assertEqual(res.test_result, "PASS")
        set_calls = [body for t, body in fake_single.history if t == "system/settings/set"]
        self.assertEqual(set_calls, [{"audioOutputSource": "HDMI"}])


class EnforcementAndEdgeCaseTests(unittest.TestCase):
    def setUp(self):
        self._orig_dab_version = dab_tester.DAB_VERSION
        _reset_enforcement_manager()

    def tearDown(self):
        dab_tester.DAB_VERSION = self._orig_dab_version

    def test_enforcement_manager_is_setting_supported_dab21(self):
        em = EnforcementManager()
        # Unset or non-200 cache is UNCERTAIN
        self.assertEqual(em.is_setting_supported("mute"), ValidateCode.UNCERTAIN)
        em.set_supported_settings({"status": 500, "error": "boom"})
        self.assertEqual(em.is_setting_supported("mute"), ValidateCode.UNCERTAIN)

        # Valid empty 200 settings/list means omitted settings are UNSUPPORT (not UNCERTAIN)
        em.set_supported_settings({"status": 200})
        self.assertEqual(em.is_setting_supported("mute"), ValidateCode.UNSUPPORT)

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

    def test_dab20_settings_list_allow_additional_and_version_consistency(self):
        dab_tester.DAB_VERSION = "2.0.1"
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
            "vendorCustomExtension": "ok-in-dab20",
        }
        tr = TestResult("List20", "dev", "system/settings/list", "{}", "UNKNOWN", json.dumps(payload_20), [])
        self.assertTrue(dab.system.settings_list(tr, durationInMs=10, expectedLatencyMs=200))
        # Consistent with is_dab_20("2.0.1"): DAB 2.1 keys must NOT be reported as omitted
        self.assertFalse(any("screenSaverTimeout" in line for line in tr.logs))

        # Invalid enum in settings/get must fail
        tr_get_bad = TestResult(
            "GetBad", "dev", "system/settings/get", "{}", "UNKNOWN",
            json.dumps({"status": 200, "audioOutputMode": "Manual"}), [],
        )
        self.assertFalse(dab.system.settings_get(tr_get_bad, durationInMs=10, expectedLatencyMs=750))

    def test_edge_cases_nan_newlines_rfc5646_fallback_tz_and_empty_cache(self):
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

        # RFC 5646 edge cases: valid tags pass, dangling singletons & trailing newlines fail
        schema.validate_list_system_settings_semantics(
            {"status": 200, "language": ["en", "en-US", "zh-Hans-CN", "es-419", "en-u-ca-gregory", "i-default", "x-custom"]}
        )
        for bad_tag in ("en_US", "en-x", "en-1", "en-US\n"):
            with self.assertRaises(ValidationError):
                schema.validate_list_system_settings_semantics({"status": 200, "language": [bad_tag]})
        with self.assertRaises(ValidationError):
            schema.validate_list_system_settings_semantics({"status": 200, "timeZone": ["UTC\n"]})

        # Timezone fallback regex logs a one-time warning and accepts legacy IANA identifiers
        with mock.patch.object(schema, "_get_available_timezones", return_value=frozenset()), \
             mock.patch.object(schema, "_TZ_FALLBACK_WARNED", False), \
             mock.patch.object(schema.LOGGER, "warn") as mock_warn:
            schema.validate_list_system_settings_semantics(
                {"status": 200, "timeZone": ["UTC", "GMT0", "CET", "EST", "PST8PDT", "America/New_York", "America/Indiana/Indianapolis"]}
            )
            mock_warn.assert_called_once()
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
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Standalone import failed: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()
