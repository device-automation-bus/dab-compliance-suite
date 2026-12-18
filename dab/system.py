from time import sleep
from dab_tester import YesNoQuestion, Default_Validations
import jsons
from schema import (
    dab_response_validator,
    is_dab_20,
    KNOWN_SYSTEM_SETTINGS_20,
    KNOWN_SYSTEM_SETTINGS_21,
)
from util.enforcement_manager import EnforcementManager
from util.settings_resolver import values_equal
from logger import LOGGER
import dab_tester


def _format_schema_error(error):
    """Format a jsonschema ValidationError into a single concise diagnostic line."""
    msg = getattr(error, "message", None)
    path = list(getattr(error, "absolute_path", []))
    if msg:
        if path:
            path_str = ".".join(str(p) for p in path)
            return f"{path_str}: {msg}"
        return msg
    return str(error)


def _record_log(test_result, message, level="error"):
    """Emit ``message`` to LOGGER and append it to ``test_result.logs`` if present."""
    log_fn = getattr(LOGGER, level, None)
    if callable(log_fn):
        log_fn(message)
    if getattr(test_result, "logs", None) is not None:
        test_result.logs.append(message)

def restart(test_result, durationInMs=0,expectedLatencyMs=0):
    try:
        dab_response_validator.validate_dab_response_schema(test_result.response)
    except Exception as error:
        print("Schema error:", error)
        return False
    response  = jsons.loads(test_result.response)
    if response['status'] != 200:
        return False
    LOGGER.info("system/restart issued. Device will reboot; subsequent preflight health-check will wait for readiness.")
    return YesNoQuestion(test_result, "Device re-started?")

def settings_get(test_result, durationInMs=0,expectedLatencyMs=0):
    """Validate a ``system/settings/get`` response against DAB schema and latency."""
    try:
        dab_response_validator.validate_get_system_settings_response_schema(test_result.response)
    except Exception as error:
        _record_log(test_result, f"system/settings/get schema validation error: {_format_schema_error(error)}", level="error")
        return False
    response  = jsons.loads(test_result.response)
    if response['status'] != 200:
        return False
    sleep(0.1)
    return Default_Validations(test_result, durationInMs, expectedLatencyMs)

def settings_set(test_result, durationInMs=0,expectedLatencyMs=0):
    """Validate a ``system/settings/set`` response schema, echoed value, and latency."""
    try:
        dab_response_validator.validate_set_system_settings_response_schema(test_result.response)
    except Exception as error:
        _record_log(test_result, f"system/settings/set schema validation error: {_format_schema_error(error)}", level="error")
        return False
    response = jsons.loads(test_result.response)
    if response['status'] != 200:
        return False

    # Per DAB spec, SetSystemSettingsResponse must echo the updated setting key/value.
    try:
        req_obj = jsons.loads(test_result.request) if isinstance(test_result.request, str) else test_result.request
    except Exception:
        req_obj = None
    if isinstance(req_obj, dict) and req_obj:
        for key, expected_val in req_obj.items():
            if key not in response:
                _record_log(
                    test_result,
                    f"system/settings/set response missing updated setting key '{key}' (expected {expected_val!r}).",
                    level="error",
                )
                return False
            if not values_equal(response[key], expected_val):
                _record_log(
                    test_result,
                    f"system/settings/set response value mismatch for '{key}': expected {expected_val!r}, got {response[key]!r}.",
                    level="error",
                )
                return False

    sleep(0.1)
    return Default_Validations(test_result, durationInMs, expectedLatencyMs)

def settings_list(test_result, durationInMs=0, expectedLatencyMs=0):
    """Validate ``system/settings/list`` against DAB 2.0/2.1 schema and semantics.

    Caches validated ``200`` responses in :class:`EnforcementManager`. If schema
    validation fails, clears the cache so downstream ``system/settings/set``
    tests may still re-fetch the raw response and evaluate individual settings
    independently.
    """
    try:
        response = jsons.loads(test_result.response)
    except Exception as error:
        _record_log(test_result, f"system/settings/list: JSON parse error: {error}", level="warn")
        EnforcementManager().set_supported_settings(None)
        return False

    if not isinstance(response, dict):
        _record_log(test_result, "system/settings/list: response is not a JSON object.", level="error")
        EnforcementManager().set_supported_settings(None)
        return False

    status = response.get("status")
    if status != 200:
        _record_log(
            test_result,
            f"system/settings/list returned non-200 status {status}.",
            level="result",
        )
        EnforcementManager().set_supported_settings(None)
        return False

    try:
        dab_response_validator.validate_list_system_settings_schema(test_result.response)
    except Exception as error:
        _record_log(
            test_result,
            f"system/settings/list schema/spec validation failed: {_format_schema_error(error)}",
            level="error",
        )
        EnforcementManager().set_supported_settings(None)
        return False

    # Cache validated supported settings map for downstream system/settings/set tests.
    EnforcementManager().set_supported_settings(response)

    version = getattr(dab_tester, "DAB_VERSION", None) or "2.0"
    known_keys = KNOWN_SYSTEM_SETTINGS_20 if is_dab_20(version) else KNOWN_SYSTEM_SETTINGS_21

    # Informative log for omitted optional settings (do not fail per DAB spec).
    omitted = []
    for key in known_keys:
        if key in response:
            continue
        # Per DAB 2.1 PR #9, legacy devices may advertise only screenSaverMinTimeout.
        if key == "screenSaverTimeout" and "screenSaverMinTimeout" in response:
            _record_log(
                test_result,
                "system/settings/list: 'screenSaverTimeout' omitted; using deprecated 'screenSaverMinTimeout' compatibility fallback.",
                level="info",
            )
            continue
        omitted.append(key)

    if omitted:
        _record_log(
            test_result,
            f"system/settings/list ({version}) — Omitted optional/unsupported settings: [{', '.join(omitted)}]",
            level="result",
        )

    sleep(0.1)
    return Default_Validations(test_result, durationInMs, expectedLatencyMs)

def start_log_collection(test_result, durationInMs=0, expectedLatencyMs=0):
    try:
        dab_response_validator.validate_start_log_collection_response_schema(test_result.response)
    except Exception as error:
        print("Schema error:", error)
        return False
    response = jsons.loads(test_result.response)
    if response['status'] != 200:
        return False
    sleep(0.1)
    return Default_Validations(test_result, durationInMs, expectedLatencyMs)

def stop_log_collection(test_result, durationInMs=0, expectedLatencyMs=0):
    try:
        dab_response_validator.validate_stop_log_collection_response_schema(test_result.response)
    except Exception as error:
        print("Schema error:", error)
        return False
    response = jsons.loads(test_result.response)
    if response['status'] != 200:
        return False
    sleep(0.1)
    return Default_Validations(test_result, durationInMs, expectedLatencyMs)


def power_mode_get(test_result, durationInMs=0, expectedLatencyMs=0):
    try:
        dab_response_validator.validate_power_mode_get_response_schema(test_result.response)
    except Exception as error:
        print("Schema error:", error)
        return False
    response = jsons.loads(test_result.response)
    if response['status'] != 200:
        return False
    sleep(0.1)
    return Default_Validations(test_result, durationInMs, expectedLatencyMs)

def power_mode_set(test_result, durationInMs=0, expectedLatencyMs=0):
    try:
        dab_response_validator.validate_power_mode_set_response_schema(test_result.response)
    except Exception as error:
        print("Schema error:", error)
        return False
    response = jsons.loads(test_result.response)
    if response['status'] != 200:
        return False
    sleep(0.1)
    return Default_Validations(test_result, durationInMs, expectedLatencyMs)
