from schema import dab_response_validator
from time import sleep
import time
from dab_tester import Default_Validations, log
import jsons

POWER_CYCLE_OFFLINE_TIMEOUT_SEC = 60.0
POWER_CYCLE_RECOVERY_TIMEOUT_SEC = 60.0
POWER_CYCLE_POLL_INTERVAL_SEC = 2.0
POWER_CYCLE_PROBE_TIMEOUT_SEC = 3.0


def get(test_result, durationInMs=0, expectedLatencyMs=0):
    """Validate a ``health-check/get`` response schema, status, and latency."""
    try:
        dab_response_validator.validate_health_check_response_schema(test_result.response)
    except Exception as error:
        print("Schema error:", error)
        return False
    response = jsons.loads(test_result.response)
    if response['status'] != 200:
        return False
    sleep(0.1)
    return Default_Validations(test_result, durationInMs, expectedLatencyMs)


def _probe_health_check(dab_client, device_id, probe_timeout_sec):
    """Send a bounded ``health-check/get`` probe and check ``status == 200`` and ``healthy is True``.

    Returns:
        Tuple ``(is_healthy: bool, status_code: int, response_text: str)``.
    """
    try:
        try:
            dab_client.request(device_id, "health-check/get", "{}", timeout=probe_timeout_sec)
        except TypeError:
            dab_client.request(device_id, "health-check/get", "{}")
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

    for entry in devices:
        if isinstance(entry, dict):
            did = entry.get("deviceId") or entry.get("device_id")
            if did == device_id:
                return True
    return False


def power_cycle_recovery(
    test_result,
    durationInMs=0,
    expectedLatencyMs=60000,
    tester=None,
    *,
    offline_timeout_sec=POWER_CYCLE_OFFLINE_TIMEOUT_SEC,
    recovery_timeout_sec=None,
    poll_interval_sec=POWER_CYCLE_POLL_INTERVAL_SEC,
    probe_timeout_sec=POWER_CYCLE_PROBE_TIMEOUT_SEC,
    input_fn=input,
    sleep_fn=sleep,
    clock_fn=time.monotonic,
):
    """Validate automatic DAB recovery after a complete physical power cycle.

    Verifies that a device automatically restores DAB visibility and healthy
    status after complete AC power disconnection and reconnection without any
    manual remote key presses, physical device buttons, ADB/debug bridge
    commands, or manual pass/fail confirmation:

    1. Validate the baseline ``health-check/get`` response is healthy.
    2. Instruct the operator to completely disconnect physical power and poll
       until the device is confirmed OFFLINE (health-check fails and device is
       not discoverable).
    3. Instruct the operator to reconnect physical power without touching any
       remote/key/debug bridge and poll ``dab/discovery`` + ``health-check/get``
       for up to 60 seconds (or ``expectedLatencyMs``). Fails if the device
       does not return online and healthy within the time limit.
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
    max_recovery_sec = (
        float(recovery_timeout_sec)
        if recovery_timeout_sec is not None
        else (float(expectedLatencyMs) / 1000.0 if expectedLatencyMs else POWER_CYCLE_RECOVERY_TIMEOUT_SEC)
    )

    # Phase 1: Instruct complete physical power disconnection and confirm device goes OFFLINE.
    disconnect_msg = (
        f"[ACTION REQUIRED] Step 1/2 — Completely disconnect physical power from device '{device_id}' "
        "(unplug AC power cable / turn off power outlet). "
        "Do NOT use a remote control, standby button, or ADB/debug bridge commands."
    )
    log(test_result, disconnect_msg)
    log(test_result, f"[INFO] Checking health-check/get until device '{device_id}' goes OFFLINE (max {offline_timeout_sec:.0f}s)...")

    offline_start = clock_fn()
    offline_deadline = offline_start + float(offline_timeout_sec)
    went_offline = False

    while clock_fn() < offline_deadline:
        remaining = offline_deadline - clock_fn()
        if remaining <= 0:
            break
        probe_t = min(float(probe_timeout_sec), max(0.5, remaining))
        healthy, _status, _resp = _probe_health_check(dab_client, device_id, probe_t)
        if not healthy:
            disc_t = min(1.0, max(0.2, offline_deadline - clock_fn()))
            if not _is_device_discoverable(dab_client, device_id, wait_seconds=disc_t):
                went_offline = True
                break
        elapsed = clock_fn() - offline_start
        log(test_result, f"[INFO] Device '{device_id}' is still online; waiting for complete power disconnection ({elapsed:.0f}s / {offline_timeout_sec:.0f}s)...")
        rem_after = offline_deadline - clock_fn()
        if rem_after <= 0:
            break
        sleep_fn(min(float(poll_interval_sec), rem_after))

    if not went_offline:
        log(
            test_result,
            f"[FAILED] Device '{device_id}' remained online for {offline_timeout_sec:.0f}s; complete power disconnection was not detected.",
        )
        return False

    log(test_result, f"[OK] Device '{device_id}' is confirmed OFFLINE.")

    # Phase 2: Instruct physical power reconnection and poll up to 60s for automatic DAB recovery.
    reconnect_msg = (
        f"[ACTION REQUIRED] Step 2/2 — Reconnect physical power to turn ON device '{device_id}' now. "
        "Do NOT press any remote key, physical button, or run any debug bridge (ADB) commands — "
        f"DAB must recover automatically within {max_recovery_sec:.0f}s."
    )
    log(test_result, reconnect_msg)

    try:
        input_fn(
            f"\n[PROMPT] Reconnect physical power to '{device_id}' now, then press ENTER to start the "
            f"{max_recovery_sec:.0f}s automatic DAB recovery check: "
        )
    except EOFError:
        log(test_result, "[WARN] Non-interactive stdin detected; starting recovery timer immediately.")

    log(test_result, f"[INFO] Polling DAB discovery and health-check/get for up to {max_recovery_sec:.0f}s...")
    recovery_start = clock_fn()
    recovery_deadline = recovery_start + max_recovery_sec
    ensure_connected = getattr(dab_client, "ensure_connected", None)

    while clock_fn() < recovery_deadline:
        remaining = recovery_deadline - clock_fn()
        if remaining <= 0:
            break

        if callable(ensure_connected):
            conn_t = min(float(probe_timeout_sec), max(0.5, remaining))
            if not ensure_connected(timeout=conn_t):
                elapsed = clock_fn() - recovery_start
                log(test_result, f"[INFO] Waiting for broker/device '{device_id}' to come online ({elapsed:.0f}s / {max_recovery_sec:.0f}s)...")
                rem_after = recovery_deadline - clock_fn()
                if rem_after <= 0:
                    break
                sleep_fn(min(float(poll_interval_sec), rem_after))
                continue

        disc_t = min(1.0, max(0.2, recovery_deadline - clock_fn()))
        discoverable = _is_device_discoverable(dab_client, device_id, wait_seconds=disc_t)
        if discoverable:
            rem_health = recovery_deadline - clock_fn()
            if rem_health <= 0:
                break
            probe_t = min(float(probe_timeout_sec), max(0.5, rem_health))
            healthy, status, resp_text = _probe_health_check(dab_client, device_id, probe_t)
            elapsed = clock_fn() - recovery_start
            if healthy and elapsed <= max_recovery_sec:
                test_result.response = resp_text
                log(
                    test_result,
                    f"[INFO] Device '{device_id}' automatically recovered online (discoverable + health-check healthy=True) "
                    f"in {elapsed:.2f}s (limit: {max_recovery_sec:.0f}s) without manual intervention.",
                )
                return True
            if elapsed > max_recovery_sec:
                break
            log(
                test_result,
                f"[INFO] Device '{device_id}' is discoverable, waiting for healthy health-check/get (status={status}, {elapsed:.0f}s / {max_recovery_sec:.0f}s)...",
            )
        else:
            elapsed = clock_fn() - recovery_start
            log(test_result, f"[INFO] Waiting for device '{device_id}' visibility on DAB ({elapsed:.0f}s / {max_recovery_sec:.0f}s)...")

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
