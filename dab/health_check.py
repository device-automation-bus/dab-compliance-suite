from schema import dab_response_validator
from time import sleep
import time
from dab_tester import Default_Validations, log
import jsons

POWER_CYCLE_OFFLINE_TIMEOUT_SEC = 60.0
POWER_CYCLE_RECOVERY_TIMEOUT_SEC = 120.0
POWER_CYCLE_POLL_INTERVAL_SEC = 2.0
POWER_CYCLE_PROBE_TIMEOUT_SEC = 3.0
_PROGRESS_LOG_INTERVAL_SEC = 10.0

def get(test_result, durationInMs=0,expectedLatencyMs=0):
    try:
        dab_response_validator.validate_health_check_response_schema(test_result.response)
    except Exception as error:
        print("Schema error:", error)
        return False
    response  = jsons.loads(test_result.response)
    if response['status'] != 200:
        return False
    sleep(0.1)
    return Default_Validations(test_result, durationInMs, expectedLatencyMs)


def _probe_health_check(dab_client, device_id, probe_timeout_sec):
    """Send a bounded ``health-check/get`` probe and verify ``status == 200`` and ``healthy is True``."""
    try:
        dab_client.request(device_id, "health-check/get", "{}", timeout=probe_timeout_sec)
        status = dab_client.last_error_code()
        resp_text = dab_client.response() or ""
    except Exception:
        return False, -1, ""

    if status != 200 or not resp_text:
        return False, status, resp_text

    try:
        dab_response_validator.validate_health_check_response_schema(resp_text)
        payload = jsons.loads(resp_text)
    except Exception:
        return False, status, resp_text

    return (payload.get("status") == 200 and payload.get("healthy") is True), status, resp_text


def _is_device_discoverable(dab_client, device_id, wait_seconds=1.0):
    """Return True if ``device_id`` responds to ``dab/discovery`` within ``wait_seconds``."""
    try:
        devices = dab_client.discover_devices(attempts=1, wait_seconds=max(0.2, float(wait_seconds))) or []
    except Exception:
        return False

    return any(
        isinstance(entry, dict) and (entry.get("deviceId") or entry.get("device_id")) == device_id
        for entry in devices
    )


def power_cycle_recovery(
    test_result,
    durationInMs=0,
    expectedLatencyMs=120000,
    tester=None,
    *,
    offline_timeout_sec=POWER_CYCLE_OFFLINE_TIMEOUT_SEC,
    poll_interval_sec=POWER_CYCLE_POLL_INTERVAL_SEC,
    probe_timeout_sec=POWER_CYCLE_PROBE_TIMEOUT_SEC,
    input_fn=input,
    sleep_fn=sleep,
    clock_fn=time.monotonic,
):
    """Validate automatic DAB recovery after a complete physical power cycle.

    No manual pass/fail verification is required:
    1. Validate baseline ``health-check/get`` is healthy.
    2. Instruct complete physical AC power disconnection (no remote, physical
       button, or ADB) and poll until both ``health-check/get`` and
       ``dab/discovery`` confirm the device is OFFLINE.
    3. Instruct physical power reconnection without manual intervention and
       poll ``dab/discovery`` + ``health-check/get`` for up to 120 seconds
       (``expectedLatencyMs``). Fails if the device does not come back online
       and healthy within the timeout.
    """
    try:
        dab_response_validator.validate_health_check_response_schema(test_result.response)
        initial_resp = jsons.loads(test_result.response)
    except Exception as error:
        log(test_result, f"[FAILED] Initial health-check/get schema validation failed: {error}")
        return False

    if initial_resp.get("status") != 200 or initial_resp.get("healthy") is not True:
        log(test_result, f"[FAILED] Device is not healthy before power cycle: {initial_resp}")
        return False

    dab_client = getattr(tester, "dab_client", None)
    if dab_client is None:
        log(test_result, "[FAILED] Internal error: tester/dab_client is required for power-cycle recovery check.")
        return False

    device_id = test_result.device_id
    max_recovery_sec = float(expectedLatencyMs) / 1000.0 if expectedLatencyMs else POWER_CYCLE_RECOVERY_TIMEOUT_SEC

    # Phase 1: Disconnect physical power completely and verify the device goes OFFLINE.
    log(
        test_result,
        f"[ACTION REQUIRED] Step 1/2 — Completely disconnect physical power from device '{device_id}' "
        "(unplug AC power cable / switch off outlet). Do NOT use a remote, standby button, or ADB.",
    )
    log(test_result, f"[INFO] Polling health-check/get until '{device_id}' goes OFFLINE (max {offline_timeout_sec:.0f}s)...")

    offline_start = clock_fn()
    offline_deadline = offline_start + float(offline_timeout_sec)
    last_log_at = -_PROGRESS_LOG_INTERVAL_SEC
    went_offline = False

    while True:
        remaining = offline_deadline - clock_fn()
        if remaining <= 0:
            break
        healthy, _status, _resp = _probe_health_check(dab_client, device_id, min(float(probe_timeout_sec), max(0.5, remaining)))
        if not healthy and not _is_device_discoverable(dab_client, device_id, wait_seconds=min(1.0, max(0.2, offline_deadline - clock_fn()))):
            went_offline = True
            break
        elapsed = clock_fn() - offline_start
        if elapsed - last_log_at >= _PROGRESS_LOG_INTERVAL_SEC:
            log(test_result, f"[INFO] '{device_id}' still online; waiting for power disconnection ({elapsed:.0f}s / {offline_timeout_sec:.0f}s)...")
            last_log_at = elapsed
        rem_after = offline_deadline - clock_fn()
        if rem_after <= 0:
            break
        sleep_fn(min(float(poll_interval_sec), rem_after))

    if not went_offline:
        log(test_result, f"[FAILED] Device '{device_id}' remained online for {offline_timeout_sec:.0f}s; power disconnection was not detected.")
        return False

    log(test_result, f"[OK] Device '{device_id}' is confirmed OFFLINE.")

    # Close the stale/half-open MQTT client right away so paho-mqtt's background thread
    # does not later raise unhandled TimeoutError (ETIMEDOUT) while waiting for boot.
    disconnect_fn = getattr(dab_client, "disconnect", None)
    if callable(disconnect_fn):
        try:
            disconnect_fn()
        except Exception:
            pass

    # Phase 2: Reconnect physical power and verify automatic DAB recovery within 120s.
    log(
        test_result,
        f"[ACTION REQUIRED] Step 2/2 — Reconnect physical power to turn ON device '{device_id}' now. "
        "Do NOT press any remote key, physical button, or run any ADB/debug bridge command.",
    )
    try:
        input_fn(f"\n[PROMPT] Press ENTER once physical power is turned ON to start the {max_recovery_sec:.0f}s recovery check: ")
    except EOFError:
        log(test_result, "[WARN] Non-interactive stdin detected; starting recovery timer immediately.")

    log(test_result, f"[INFO] Checking DAB visibility and health-check/get for up to {max_recovery_sec:.0f}s...")
    recovery_start = clock_fn()
    recovery_deadline = recovery_start + max_recovery_sec
    ensure_connected = getattr(dab_client, "ensure_connected", None)
    reconnected_after_power_on = not callable(ensure_connected)
    last_state = None
    last_log_at = -_PROGRESS_LOG_INTERVAL_SEC

    while True:
        remaining = recovery_deadline - clock_fn()
        if remaining <= 0:
            break

        if callable(ensure_connected):
            conn_t = min(float(probe_timeout_sec), max(0.5, remaining))
            # Force one fresh connection after power-off to clear silent half-open TCP sockets.
            if not ensure_connected(timeout=conn_t, force=not reconnected_after_power_on):
                elapsed = clock_fn() - recovery_start
                if last_state != "broker" or elapsed - last_log_at >= _PROGRESS_LOG_INTERVAL_SEC:
                    log(test_result, f"[INFO] Waiting for broker/device '{device_id}' ({elapsed:.0f}s / {max_recovery_sec:.0f}s)...")
                    last_state, last_log_at = "broker", elapsed
                rem_after = recovery_deadline - clock_fn()
                if rem_after <= 0:
                    break
                sleep_fn(min(float(poll_interval_sec), rem_after))
                continue
            reconnected_after_power_on = True

        discoverable = _is_device_discoverable(dab_client, device_id, wait_seconds=min(1.0, max(0.2, recovery_deadline - clock_fn())))
        if discoverable:
            rem_health = recovery_deadline - clock_fn()
            if rem_health <= 0:
                break
            healthy, status, resp_text = _probe_health_check(dab_client, device_id, min(float(probe_timeout_sec), max(0.5, rem_health)))
            elapsed = clock_fn() - recovery_start
            if healthy and elapsed <= max_recovery_sec:
                test_result.response = resp_text
                log(
                    test_result,
                    f"[INFO] Device '{device_id}' automatically recovered online (discoverable + healthy=True) "
                    f"in {elapsed:.2f}s (limit: {max_recovery_sec:.0f}s) without manual intervention.",
                )
                return True
            if elapsed > max_recovery_sec:
                break
            if last_state != "unhealthy" or elapsed - last_log_at >= _PROGRESS_LOG_INTERVAL_SEC:
                log(test_result, f"[INFO] '{device_id}' discovered; waiting for healthy=True (status={status}, {elapsed:.0f}s / {max_recovery_sec:.0f}s)...")
                last_state, last_log_at = "unhealthy", elapsed
        else:
            elapsed = clock_fn() - recovery_start
            if last_state != "not_visible" or elapsed - last_log_at >= _PROGRESS_LOG_INTERVAL_SEC:
                log(test_result, f"[INFO] Waiting for '{device_id}' visibility on DAB ({elapsed:.0f}s / {max_recovery_sec:.0f}s)...")
                last_state, last_log_at = "not_visible", elapsed

        rem_after = recovery_deadline - clock_fn()
        if rem_after <= 0:
            break
        sleep_fn(min(float(poll_interval_sec), rem_after))

    test_result.response = ""
    log(
        test_result,
        f"[FAILED] Device '{device_id}' did NOT come online (discoverable + healthy) within {max_recovery_sec:.0f}s after physical power cycle.",
    )
    return False


power_cycle_recovery.takes_tester = True
power_cycle_recovery.skip_return_to_home = True
