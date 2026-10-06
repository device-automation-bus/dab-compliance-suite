from dab_client import DabClient
from dab_checker import DabChecker
from result_json import TestResult, TestSuite
from logger import LOGGER
from time import sleep
from readchar import readchar
from re import split
import datetime
import jsons
import json
import config
import os
from util.enforcement_manager import EnforcementManager
from util.enforcement_manager import ValidateCode
from util.config_loader import resolve_body_or_raise, PayloadConfigError
from util.output_image_handler import handle_output_image_response
from sys import exit as sys_exit
import re
import time
from packaging.version import Version, InvalidVersion

DAB_VERSION = "2.0" # default dab version is 2.0, this global value will be used in system/settings/... operations.

# Raised when preflight (discovery/health) decides we should stop the run.
class PreflightTermination(Exception):
    pass

def load_valid_dab_topics():
    # Load valid DAB topics using jsons
    try:
        with open("valid_dab_topics.json", "r", encoding="utf-8") as f:
            return set(jsons.load(jsons.loads(f.read())))
    except Exception as e:
        LOGGER.error(f"Could not load 'valid_dab_topics.json'. The topic validation set is empty. Exception: {type(e).__name__}: {e}")
        return set()

# Broker-free: shared by DabTester.unpack_test_case() and the --list path in main.py.
def parse_test_case(test_case, valid_dab_topics):
    def fail(reason):
        LOGGER.warn(f"Invalid test case: {reason}. This case will be skipped. Case: {test_case}")
        return (None,) * 7  # Expected structure length

    if isinstance(test_case, tuple) and len(test_case) >= 3:
        if test_case[1] == "functional" and callable(test_case[2]):
            # Functional test detected
            topic = test_case[0]
            body_str = "{}"  # No fixed payload required
            func = test_case[2]
            title = test_case[3] if len(test_case) > 3 else "FunctionalTest"
            test_version = str(test_case[4]) if len(test_case) > 4 else "2.0"
            is_negative = bool(test_case[5]) if len(test_case) > 5 else False
            expected = 0  # Expected not used but kept for tuple shape

            return topic, body_str, func, expected, title, is_negative, test_version

    # Validate input type
    if not isinstance(test_case, tuple):
        return fail("Test case is not a tuple")

    if len(test_case) not in (5, 6, 7):
        return fail(f"Expected 5, 6, or 7 elements, got {len(test_case)}")

    try:
        # Unpack mandatory components
        topic, body_str, func, expected, title = test_case[:5]

        # Defaults
        test_version = "2.0"
        is_negative = False

        # logic: test_version is always the 6th, is_negative is 7th
        if len(test_case) >= 6:
            test_version = str(test_case[5])
        if len(test_case) == 7:
            is_negative = bool(test_case[6])

        # NOTE: Do NOT evaluate lambdas here — keep body_str as-is (callable allowed)
        if body_str is not None and not (isinstance(body_str, (str, dict, list)) or callable(body_str)):
            return fail("Body must be a string, dict/list, callable, or None")
        if not isinstance(topic, str) or not topic.strip():
            return fail("Invalid or empty topic")
        if topic not in valid_dab_topics:
            return fail(f"Unknown or unsupported DAB topic: {topic}")
        # Validate function
        if not callable(func):
            return fail("Validator function is not callable")
        # Validate expected response
        if not ((isinstance(expected, int) and expected >= 0) or (isinstance(expected, str) and expected.strip())):
            return fail("Expected must be a non-negative int or non-empty string")
        # Validate test title
        if not isinstance(title, str) or not title.strip():
            return fail("Invalid or empty title")

        return topic, body_str, func, expected, title, is_negative, test_version

    except Exception as e:
        return fail(f"Unexpected error: {str(e)}")

class DabTester:
    HEAVY_TOPICS = frozenset({
        "system/logs/stop-collection",
        "output/image",
        "content/search",
        "content/recommendations",
    })

    def __init__(self, broker, override_dab_version=None):
        self.dab_client = DabClient()
        self.dab_client.connect(broker, 1883)
        self.dab_checker = DabChecker(self)
        self.verbose = False
        self.dab_version = None  # Will be set by auto-detect logic
        self.override_dab_version = override_dab_version
        self.logger = LOGGER
        self.logger.verbose = self.verbose
        self.last_valid_results = []
        # False for unattended runs: a failed preflight stops instead of prompting
        self.interactive_preflight = True
        # Set when a run was stopped during preflight
        self.preflight_terminated = False
        self.valid_dab_topics = load_valid_dab_topics()
    # -----------------------------
    # Core send/request wrapper
    # -----------------------------
    def execute_cmd(self,device_id,dab_request_topic,dab_request_body="{}"):
        self.dab_client.request(device_id,dab_request_topic,dab_request_body)
        if self.dab_client.last_error_code() == 200:
            return 0
        else:
            return 1

    @staticmethod
    def _response_object(response):
        """Return a response dictionary without raising on transport formatting."""
        if isinstance(response, dict):
            return response
        if not isinstance(response, str):
            return {}
        try:
            return json.loads(response)
        except (TypeError, ValueError):
            # Some MQTT responses are represented as a list of text chunks.
            try:
                import ast
                chunks = ast.literal_eval(response)
                if isinstance(chunks, list):
                    parsed = json.loads(" ".join(str(chunk) for chunk in chunks if chunk))
                    return parsed if isinstance(parsed, dict) else {}
            except (SyntaxError, TypeError, ValueError):
                pass
            return {}

    def _capture_restore_request(self, device_id, topic, request_body, test_result):
        """Capture the values a state-changing conformance request will overwrite."""
        try:
            requested = self._response_object(request_body)
            if not requested:
                return None

            if topic == "system/power-mode/set":
                if self.execute_cmd(device_id, "system/power-mode/get", "{}") != 0:
                    log(test_result, "[WARN] Could not read the original power mode; restore skipped.")
                    return None
                original = self._response_object(self.dab_client.response()).get("powerMode")
                if original is None:
                    log(test_result, "[WARN] Original power mode was not returned; restore skipped.")
                    return None
                log(test_result, f"[INFO] Captured original power mode: {original!r}.")
                return ("system/power-mode/set", json.dumps({"powerMode": original}), {"powerMode": original})

            if topic == "system/settings/set":
                if self.execute_cmd(device_id, "system/settings/get", "{}") != 0:
                    log(test_result, "[WARN] Could not read the original settings; restore skipped.")
                    return None
                current = self._response_object(self.dab_client.response())
                restore_values = {key: current[key] for key in requested if key in current}
                if not restore_values:
                    log(test_result, "[WARN] None of the changed settings were returned; restore skipped.")
                    return None
                log(test_result, f"[INFO] Captured original values for: {', '.join(restore_values)}.")
                return ("system/settings/set", json.dumps(restore_values), restore_values)
        except Exception as error:
            log(test_result, f"[WARN] Could not capture original state; restore skipped. {error}")
        return None

    def _restore_request(self, device_id, restore_request, test_result):
        """Best-effort state restoration; never changes the test's verdict."""
        if not restore_request:
            return
        topic, body, expected_values = restore_request
        try:
            if self.execute_cmd(device_id, topic, body) == 0:
                self.dab_client.response()  # Drain the restore response.
                get_topic = "system/power-mode/get" if topic == "system/power-mode/set" else "system/settings/get"
                if self.execute_cmd(device_id, get_topic, "{}") != 0:
                    log(test_result, f"[WARN] Restore request to '{topic}' succeeded, but verification could not read the current value.")
                    return
                current = self._response_object(self.dab_client.response())
                mismatches = {
                    key: (expected, current.get(key))
                    for key, expected in expected_values.items()
                    if current.get(key) != expected
                }
                if mismatches:
                    log(test_result, f"[WARN] Restore verification failed for '{topic}': {mismatches}. Manual restore may be required.")
                else:
                    log(test_result, f"[INFO] Restored and verified original state with '{topic}'.")
            else:
                log(test_result, f"[WARN] Restore request to '{topic}' failed; manual restore may be required.")
        except Exception as error:
            log(test_result, f"[WARN] Restore request to '{topic}' failed; manual restore may be required. {error}")

    # -----------------------------
    # Early-skip helpers (generic, payload/config aware)
    # -----------------------------
    def _skipped_result_for_invalid_case(self, device_id, test_case, reason: str):
        """Return a SKIPPED TestResult for invalid test_case so it's counted."""
        topic = "invalid/test"
        title = "InvalidTestCase"
        try:
            if isinstance(test_case, tuple) and len(test_case) >= 1 and isinstance(test_case[0], str) and test_case[0].strip():
                topic = test_case[0].strip()
            if isinstance(test_case, tuple) and len(test_case) >= 5 and isinstance(test_case[4], str) and test_case[4].strip():
                title = test_case[4].strip()
        except Exception:
            pass

        test_id = to_test_id(f"{topic}/{title}")
        tr = TestResult(test_id, device_id, topic, "{}", "SKIPPED", "", [])
        tr.test_result = "SKIPPED"  # <-- ensure writer sees it
        log(tr, f"[TEST] {title} (test_id={test_id}, device={device_id})")
        log(tr, "[DESC] Skipped because the test case could not be unpacked.")
        log(tr, f"[REASON] {reason}")
        return tr

    def _result_before_payload(self, outcome: str, device_id: str, topic: str, title: str, reason: str, extra_logs: list = None):
        """Return a TestResult directly before payload resolution."""
        test_id = to_test_id(f"{topic}/{title}")
        tr = TestResult(test_id, device_id, topic, "{}", outcome, "", [])
        tr.test_result = outcome
        self.logger.warn(f"[{outcome}] {title} (test_id={test_id}) - {reason}")
        log(tr, f"[TEST] {title} (test_id={test_id}, device={device_id})")
        for line in extra_logs or []:
            if line:
                log(tr, line)
        log(tr, f"[REASON] {reason}")
        return tr

    def _resolve_body_or_skip(self, device_id: str, topic: str, title: str, body_spec):
        """
        Build the request body. If it fails, return a SKIPPED or OPTIONAL_FAILED TestResult.
        - For DAB 2.0, app install failures become OPTIONAL_FAILED.
        - For all other cases, failures become SKIPPED.
        Returns: (ok: bool, body_str: Optional[str], tr_if_skipped: Optional[TestResult])
        """
        test_id = to_test_id(f"{topic}/{title}")
        try:
            body_str = resolve_body_or_raise(body_spec)
            return True, body_str, None
        except PayloadConfigError as e:
            reason = str(e)
            outcome = "SKIPPED"
            hint = getattr(e, "hint", "")
            log_msg = f"[{outcome}] {test_id} — payload/config missing: {reason}."
            if hint:
                log_msg += f" {hint}"
            self.logger.warn(log_msg)

            tr = TestResult(test_id, device_id, topic, "{}", outcome, "", [])
            tr.test_result = outcome
            log(tr, f"[TEST] {title} (test_id={test_id}, device={device_id})")
            log(tr, "[DESC] Skipped because request payload could not be generated.")
            log(tr, f"[REASON] {reason}")
            if hint:
                log(tr, f"[HINT] {hint}")

            return False, None, tr
    # -----------------------------
    # Preflight helpers
    # “Preflight” just means the quick checks we run before a test starts—like an aviation pre-flight checklist.
    # -----------------------------
    def _preflight_discovery_or_raise(self, device_id: str, interactive: bool = True, fatal: bool = False):
        """
        Run dab/discovery and ensure `device_id` is present.
        If not present (or discovery fails), optionally prompt:
        [R]etry, [C]ontinue anyway, or [T]erminate.
        Raises PreflightTermination on terminate (or when interactive=False).
        """
        self.logger.info(
            f"Preflight step 1 of 2: looking for the device on the MQTT broker using discovery. "
            f"Target device is '{device_id}'."
        )

        def do_discover():
            try:
                return self.dab_client.discover_devices() or []
            except Exception as e:
                self.logger.error(f"Discovery did not complete. Reason: {e}")
                return None  # signal hard failure

        # 1) First attempt
        discovered_list = do_discover()
        if discovered_list is None:
            # discovery call itself failed
            if not interactive:
                raise PreflightTermination("Discovery failed.")
            # prompt loop
            while True:
                self.logger.prompt(
                    "The device is NOT discoverable. Choose one of the options: "
                    "Retry now (R), Continue anyway (C), or Terminate this run (T)."
                )
                answer = input(
                    "\n[PROMPT] Device is NOT discoverable.\n"
                    "         Choose an action:\n"
                    "         [R]etry discovery now\n"
                    "         [C]ontinue anyway (NOT recommended)\n"
                    "         [T]erminate this run (partial results will be saved)\n"
                    "         Enter choice [R/C/T]: "
                ).strip().lower()

                if answer in ("", "r", "retry"):
                    self.logger.info("Retrying discovery once …")
                    discovered_list = do_discover()
                    if discovered_list:
                        break  # proceed to evaluate results
                    self.logger.warn("Discovery still failing.")
                    continue
                if answer in ("c", "continue"):
                    self.logger.info("Proceeding without discovery gate (NOT recommended).")
                    return
                if answer in ("t", "terminate", "q", "quit"):
                    self.logger.info("Terminating this run based on the selected option.")
                    if fatal:
                        self.Close(); sys_exit(5)
                    raise PreflightTermination("Discovery failed; user chose to terminate.")
                self.logger.info("That was not a valid choice. Enter R, C, or T.")

        if not discovered_list:
            self.logger.error("No devices responded to discovery on the broker.")
            if not interactive:
                raise PreflightTermination("No devices discovered.")
            # prompt loop
            while True:
                self.logger.prompt(
                    "No devices discovered. Choose: Retry (R), Continue anyway (C), or Terminate (T)."
                )
                answer = input(
                    "\n[PROMPT] No devices responded to discovery.\n"
                    "         Choose an action:\n"
                    "         [R]etry discovery now\n"
                    "         [C]ontinue anyway (NOT recommended)\n"
                    "         [T]erminate this run (partial results will be saved)\n"
                    "         Enter choice [R/C/T]: "
                ).strip().lower()

                if answer in ("", "r", "retry"):
                    self.logger.info("Retrying discovery once …")
                    discovered_list = do_discover() or []
                    if discovered_list:
                        break
                    self.logger.warn("Still no devices discovered.")
                    continue
                if answer in ("c", "continue"):
                    self.logger.info("Proceeding without discovery gate (NOT recommended).")
                    return
                if answer in ("t", "terminate", "q", "quit"):
                    self.logger.info("Terminating this run based on the selected option.")
                    if fatal:
                        self.Close(); sys_exit(5)
                    raise PreflightTermination("No devices discovered; user chose to terminate.")
                self.logger.info("That was not a valid choice. Enter R, C, or T.")

        # Summarize findings and ensure target is present
        found_devices = []
        target_ip = None
        for entry in discovered_list:
            did = entry.get("deviceId") or entry.get("device_id")
            ip  = entry.get("ip") or entry.get("ipAddress") or "n/a"
            if did:
                found_devices.append((did, ip))
                if did == device_id:
                    target_ip = ip

        if found_devices:
            readable = ", ".join(f"{did} at {ip}" for did, ip in found_devices)
            self.logger.info(f"Discovery found these devices: {readable}.")

        if target_ip is None:
            ids = ", ".join(sorted({d for d, _ in found_devices})) if found_devices else "none"
            self.logger.error(
                f"The target device '{device_id}' was not in the discovery results. Devices seen: {ids}."
            )
            if not interactive:
                raise PreflightTermination("Target not discoverable.")
            # prompt loop
            while True:
                self.logger.prompt(
                    "Target not in discovery results. Choose: Retry (R), Continue anyway (C), or Terminate (T)."
                )
                answer = input(
                    "\n[PROMPT] Target was NOT found in discovery results.\n"
                    "         Choose an action:\n"
                    "         [R]etry discovery now\n"
                    "         [C]ontinue anyway (NOT recommended)\n"
                    "         [T]erminate this run (partial results will be saved)\n"
                    "         Enter choice [R/C/T]: "
                ).strip().lower()

                if answer in ("", "r", "retry"):
                    self.logger.info("Retrying discovery once …")
                    discovered_list = do_discover() or []
                    # re-check for target
                    target_ip = None
                    found_devices = []
                    for entry in discovered_list:
                        did = entry.get("deviceId") or entry.get("device_id")
                        ip  = entry.get("ip") or entry.get("ipAddress") or "n/a"
                        if did:
                            found_devices.append((did, ip))
                            if did == device_id:
                                target_ip = ip
                    if target_ip is not None:
                        break
                    self.logger.warn("Target still not present in discovery results.")
                    continue
                if answer in ("c", "continue"):
                    self.logger.info("Proceeding without discovery gate (NOT recommended).")
                    return
                if answer in ("t", "terminate", "q", "quit"):
                    self.logger.info("Terminating this run based on the selected option.")
                    if fatal:
                        self.Close(); sys_exit(5)
                    raise PreflightTermination("Target not discoverable; user chose to terminate.")
                self.logger.info("That was not a valid choice. Enter R, C, or T.")

        self.logger.ok(
            f"Discovery successful. The target device '{device_id}' is reachable at {target_ip}."
        )


    def pretest_health_check(self, device_id: str, retries: int = 3, delay_sec: int = 10, interactive: bool = True, fatal: bool = False,) -> bool:
        """
        Run dab/<device-id>/health-check/get before each test.
        Retries `retries` times (in addition to the first attempt) with `delay_sec` delay.
        If still unhealthy, interactively ask user to Retry / Continue / Terminate.
        Returns True if we should proceed with the test; False to skip/stop.
        """
        total_attempts = retries + 1
        self.logger.info(f"Preflight step 2 of 2: checking device health before running the test. Target device is '{device_id}'.")

        for attempt in range(1, total_attempts + 1):
            self.logger.info(f"Health check attempt {attempt} of {total_attempts} on the topic 'dab/{device_id}/health-check/get'.")
            try:
                self.dab_client.request(device_id, "health-check/get", "{}")
                resp_text = self.dab_client.response() or ""
                status = self.dab_client.last_error_code()

                healthy = False
                message = ""
                if resp_text:
                    try:
                        j = json.loads(resp_text)
                        healthy = bool(j.get("healthy", False))
                        message = j.get("message", "")
                    except Exception:
                        pass

                status_str = status if status is not None else "N/A"
                msg_suffix = f" with message: {message}" if message else ""
                self.logger.info(f"Health check response: HTTP {status_str}. Healthy flag is {healthy}{msg_suffix}.")

                if status == 200 and healthy:
                    self.logger.ok("Health check passed. Proceeding to run the test.")
                    return True

                if attempt < total_attempts:
                    self.logger.info(f"The device did not report healthy. Waiting {delay_sec} seconds before trying again.")
                    sleep(delay_sec)

            except Exception as e:
                if attempt < total_attempts:
                    self.logger.warn(f"There was an error during the health check: {e}. Waiting {delay_sec} seconds and trying again.")
                    sleep(delay_sec)
                else:
                    self.logger.warn(f"There was an error during the health check: {e}.")

        self.logger.error("The device did not pass the health check after several attempts. Check the device power, network connectivity, DAB service availability, and connection to the MQTT broker.")

        if not interactive:
            return False

        while True:
            self.logger.prompt("The device is unhealthy. Choose one of the options: Retry now (R), Continue anyway (C), or Terminate this run (T).")
            answer = input(
                "\n[PROMPT] Device is unhealthy.\n"
                "         Choose an action:\n"
                "         [R]etry health-check now\n"
                "         [C]ontinue anyway (NOT recommended)\n"
                "         [T]erminate this run (partial results will be saved)\n"
                "         Enter choice [R/C/T]: "
            ).strip().lower()

            if answer in ("", "r", "retry"):
                try:
                    self.logger.info("Retrying the health check once immediately.")
                    self.dab_client.request(device_id, "health-check/get", "{}")
                    resp_text = self.dab_client.response() or ""
                    status = self.dab_client.last_error_code()

                    healthy = False
                    message = ""
                    if resp_text:
                        try:
                            j = json.loads(resp_text)
                            healthy = bool(j.get("healthy", False))
                            message = j.get("message", "")
                        except Exception:
                            pass

                    status_str = status if status is not None else "N/A"
                    msg_suffix = f" with message: {message}" if message else ""
                    self.logger.info(f"Health check response: HTTP {status_str}. Healthy flag is {healthy}{msg_suffix}.")

                    if status == 200 and healthy:
                        self.logger.ok("Health check passed on the retry. Proceeding.")
                        return True
                    self.logger.warn("The device is still unhealthy after the retry.")

                except Exception as e:
                    self.logger.warn(f"There was an error during the health check retry: {e}.")
                continue

            if answer in ("c", "continue"):
                self.logger.info("Proceeding even though the device reported unhealthy.")
                return True

            if answer in ("t", "terminate", "q", "quit"):
                self.logger.info("Terminating this run based on the selected option.")
                if fatal:
                    self.Close()
                    sys_exit(5)
                return False

            self.logger.info("That was not a valid choice. Enter R, C, or T.")

    def _preflight_before_each_test_or_raise(self, device_id: str):
        """
        Full preflight: discovery then health-check.
        Raises PreflightTermination if we should stop the run.
        """
        # 1) Discovery (hard gate; no prompt)
        self._preflight_discovery_or_raise(device_id, interactive=self.interactive_preflight)

        # 2) Health-check (prompt allowed)
        ok = self.pretest_health_check(device_id, retries=3, delay_sec=10, interactive=self.interactive_preflight, fatal=False)
        if not ok:
            raise PreflightTermination("Health-check failed; user chose to terminate.")

    # -----------------------------
    # Main Execute for a single test
    # -----------------------------
    def Execute(self, device_id, test_case):
        # Unpack first (do not open a section yet)
        (dab_request_topic, body_spec, validate_output_function, expected_response, test_title, is_negative, test_version) = self.unpack_test_case(test_case)

        if dab_request_topic is None:
            # Unpack failed → return a SKIPPED result so it's counted
            return self._skipped_result_for_invalid_case(device_id, test_case, "Unpack failed")

        test_id = to_test_id(f"{dab_request_topic}/{test_title}")

        # Run applicability checks before resolving payloads that may have side effects.
        if not self.dab_version:
            self.detect_dab_version(device_id)

        dab_version = self.dab_version or "2.0"

        try:
            if Version(dab_version) < Version(test_version):
                reason = f"\033[1;33m[ OPTIONAL_FAILED - Requires DAB Version {test_version}, but device version is {dab_version} ]\033[0m"
                return self._result_before_payload(
                    outcome="OPTIONAL_FAILED",
                    device_id=device_id,
                    topic=dab_request_topic,
                    title=test_title,
                    reason=reason,
                )
        except InvalidVersion as e:
            self.logger.warn(f"[WARNING] Version comparison failed (invalid version string): {e}")

        if dab_request_topic != "operations/list":
            validate_code, prechecker_log = self.dab_checker.is_operation_supported(
                device_id,
                dab_request_topic,
            )
            unsupported = validate_code == ValidateCode.UNSUPPORT
            uncertain_install = dab_request_topic == "applications/install" and validate_code == ValidateCode.UNCERTAIN
            if unsupported or uncertain_install:
                reason = "\033[1;33m[ OPTIONAL_FAILED - Required DAB Operation is NOT SUPPORTED by this device ]\033[0m"
                if uncertain_install:
                    reason = "\033[1;33m[ OPTIONAL_FAILED - Required DAB Operation support could not be confirmed by this device ]\033[0m"
                return self._result_before_payload(
                    outcome="OPTIONAL_FAILED",
                    device_id=device_id,
                    topic=dab_request_topic,
                    title=test_title,
                    reason=reason,
                    extra_logs=[prechecker_log],
                )

        # Try to build/resolve payload. If it fails, return a SKIPPED TestResult (no test_start)
        ok, dab_request_body, skipped_tr = self._resolve_body_or_skip(device_id, dab_request_topic, test_title, body_spec)
        if not ok:
            return skipped_tr

        # Announce which test is starting (printed always), now that payload is ready
        self.logger.result(f"Starting test '{test_title}' (ID {test_id}) on topic '{dab_request_topic}' for device '{device_id}'.")

        # ---------- test section ----------
        self.logger.test_start(
            name=test_title,
            test_id=test_id,
            topic=dab_request_topic,
            device=device_id,
            request_body=dab_request_body,
            suite=None  # keep None; pass suite name from callers if desired
        )
        section_wall_start = time.time()
        # -------------------------------------------------------------

        # State-changing tests must leave the device in the state observed before the test.
        restore_request = None
        state_change_attempted = False
        test_result = None
        resp_text = ""
        status_code = None

        # NEW: make sure we always try to return to Home after this test finishes
        try:
            # Full preflight (discovery + health). If it fails/terminates, let it propagate to stop the run.
            self._preflight_before_each_test_or_raise(device_id)

            # Initialize result object for logging and reporting
            test_result = TestResult(to_test_id(f"{dab_request_topic}/{test_title}"), device_id, dab_request_topic, dab_request_body, "UNKNOWN", "", [])

            if dab_request_topic in {"system/settings/set", "system/power-mode/set"}:
                restore_request = self._capture_restore_request(
                    device_id, dab_request_topic, dab_request_body, test_result
                )

            # ------------------------------------------------------------------------
            # Capability filter 
            # Gate topics that depend on settings lists. If unsupported ⇒ OPTIONAL_FAILED.
            # Uses dab_checker.precheck(...) so it can consult system/settings/list.
            # Runs for both positive and negative tests (keeps rest of logic intact).
            # ------------------------------------------------------------------------
            try:
                if dab_request_topic in {"system/settings/set"}:
                    vc, cap_log = self.dab_checker.precheck(device_id, dab_request_topic, dab_request_body)
                    if vc == ValidateCode.UNSUPPORT:
                        test_result.test_result = "OPTIONAL_FAILED"
                        if cap_log:
                            log(test_result, cap_log)
                        log(test_result, "\033[1;33m[ OPTIONAL_FAILED - Unsupported by device capability lists ]\033[0m")
                        total_ms = int((time.time() - section_wall_start) * 1000)
                        self.logger.test_end(outcome=test_result.test_result, duration_ms=total_ms)
                        return test_result
            except Exception:
                # do not alter flow on capability check errors; continue to existing checks
                pass

            # ------------------------------------------------------------------------
            # If precheck is supported and this is not a negative test case
            # Use precheck to determine if operation is supported
            # Optional precheck for non-negative tests
            # ------------------------------------------------------------------------
            if not is_negative:
                validate_code, prechecker_log = self.dab_checker.precheck(device_id, dab_request_topic, dab_request_body)
                if validate_code == ValidateCode.UNSUPPORT:
                    test_result.test_result = "OPTIONAL_FAILED"
                    log(test_result, prechecker_log)
                    log(test_result, f"\033[1;33m[ OPTIONAL_FAILED ]\033[0m")
                    total_ms = int((time.time() - section_wall_start) * 1000)
                    self.logger.test_end(outcome=test_result.test_result, duration_ms=total_ms)
                    return test_result
                log(test_result, prechecker_log)

            if dab_request_topic == "content/open" and is_negative:
                self.dab_checker.clear_opened_content_entry()

            if not is_negative and dab_request_topic == "content/open":
                entry, vc, content_log = self.dab_checker.resolve_content_open_entry(device_id)
                if content_log:
                    log(test_result, content_log)
                if entry is not None:
                    dab_request_body = json.dumps({"entryId": entry["entryId"]})
                    test_result.request = dab_request_body
                elif vc == ValidateCode.UNSUPPORT:
                    test_result.test_result = "OPTIONAL_FAILED"
                    log(test_result, "\033[1;33m[ OPTIONAL_FAILED - Content discovery unavailable to resolve live entryId ]\033[0m")
                    total_ms = int((time.time() - section_wall_start) * 1000)
                    self.logger.test_end(outcome=test_result.test_result, duration_ms=total_ms)
                    return test_result
                else:
                    test_result.test_result = "SKIPPED"
                    log(test_result, "\033[1;34m[ SKIPPED - No available content entries returned to open ]\033[0m")
                    total_ms = int((time.time() - section_wall_start) * 1000)
                    self.logger.test_end(outcome=test_result.test_result, duration_ms=total_ms)
                    return test_result

            start = datetime.datetime.now()

            try:
                # Send DAB request via broker
                try:
                    if dab_request_topic in {"system/settings/set", "system/power-mode/set"}:
                        state_change_attempted = True
                    code = self.execute_cmd(device_id, dab_request_topic, dab_request_body)
                    resp_text = self.dab_client.response() or ""
                    status_code = self.dab_client.last_error_code()
                    test_result.response = resp_text
                    if dab_request_topic in self.HEAVY_TOPICS:
                        outcome = "SUCCESS" if status_code == 200 else f"ERROR {status_code}"
                        log(test_result, f"[INFO] Response summary for '{dab_request_topic}': HTTP {status_code} ({outcome})")

                except Exception as e:
                    test_result.test_result = "SKIPPED"
                    log(test_result, f"\033[1;34m[ SKIPPED - Internal Error During Execution ]\033[0m {str(e)}")
                    total_ms = int((time.time() - section_wall_start) * 1000)
                    self.logger.test_end(outcome=test_result.test_result, duration_ms=total_ms)
                    return test_result

                # A negative test sends an invalid request, which the spec
                # requires to be rejected with an error status (section 4).
                if code == 0 and is_negative:
                    test_result.test_result = "FAILED"
                    log(test_result, "\033[1;31m[ FAILED - Invalid request accepted with status 200; expected an error status ]\033[0m")
                # If execution succeeded (error code 200)
                elif code == 0:
                    end = datetime.datetime.now()
                    durationInMs = int((end - start).total_seconds() * 1000)

                    try:
                        validate_result = validate_output_function(test_result, durationInMs, expected_response)
                        if validate_result == True:
                            validate_result, checker_log = self.dab_checker.check(device_id, dab_request_topic, dab_request_body)
                            if checker_log:
                                log(test_result, checker_log)
                        else:
                            self.dab_checker.end_precheck(device_id, dab_request_topic, dab_request_body)
                    except Exception as e:
                        test_result.test_result = "SKIPPED"
                        log(test_result, f"\033[1;34m[ SKIPPED - Internal Error During Validation ]\033[0m {str(e)}")
                        total_ms = int((time.time() - section_wall_start) * 1000)
                        self.logger.test_end(outcome=test_result.test_result, duration_ms=total_ms)
                        return test_result

                    if validate_result == True:
                        test_result.test_result = "PASS"
                        log(test_result, "\033[1;32m[ PASS ]\033[0m")
                    else:
                        test_result.test_result = "FAILED"
                        log(test_result, "\033[1;31m[ FAILED ]\033[0m")
                else:
                    # Handle non-200 error codes
                    error_code = self.dab_client.last_error_code()
                    error_msg = self.dab_client.response()

                    if is_negative and error_code in (400, 404):
                        test_result.test_result = "PASS"
                        log(test_result, f"\033[1;33m[ NEGATIVE TEST PASSED - Expected Error Code {error_code} ]\033[0m")
                    elif error_code == 501:
                        # ------------------------------------------------------------------------------
                        # Handle 501 Not Implemented:
                        # If the operation is listed in dab/operations/list but not implemented,
                        # it is treated as a hard failure — this indicates a declared operation
                        # is missing implementation.
                        # If the operation is not listed in the supported list, mark as OPTIONAL_FAILED.
                        # ------------------------------------------------------------------------------
                        # Check if operation is listed in dab/operations/list
                        supported_code, op_check_log = self.dab_checker.is_operation_supported(device_id, dab_request_topic)
                        if supported_code == ValidateCode.SUPPORT:
                            test_result.test_result = "FAILED"
                            log(test_result, op_check_log)
                            log(test_result, f"\033[1;31m[ FAILED - Required DAB operation is NOT IMPLEMENTED (501) ]\033[0m")
                        else:
                            test_result.test_result = "OPTIONAL_FAILED"
                            log(test_result, f"\033[1;33m[ OPTIONAL_FAILED - Operation may not be mandatory, received 501 ]\033[0m")

                    elif error_code == 500:
                        # 500 Internal Server Error: Indicates a crash or failure not caused by the test itself.
                        # Marked as SKIPPED to avoid counting it as a hard failure.
                        test_result.test_result = "SKIPPED"
                        log(test_result, f"\033[1;34m[ SKIPPED - Internal Error Code {error_code} ]\033[0m {error_msg}")
                    else:
                        # All other non-zero error codes indicate test failure.
                        test_result.test_result = "FAILED"
                        log(test_result, "\033[1;31m[ COMMAND FAILED ]\033[0m")
                        log(test_result, f"Error Code: {error_code}")
                    self.dab_client.last_error_msg()

            except Exception as e:
                test_result.test_result = "SKIPPED"
                log(test_result, f"\033[1;34m[ SKIPPED - Internal Error ]\033[0m {str(e)}")
            if dab_request_topic not in self.HEAVY_TOPICS and resp_text:
                try:
                    text = str(resp_text)  # no trimming

                    # If response looks like "['{', 'status: 200', ...]" try to merge it to JSON text
                    if text.startswith('[') and text.endswith(']'):
                        import ast
                        try:
                            chunks = ast.literal_eval(text)
                            if isinstance(chunks, list):
                                text = " ".join(str(x) for x in chunks if str(x))
                        except Exception:
                            pass

                    obj = json.loads(text)

                    if isinstance(obj, dict):
                        for key, value in obj.items():
                            if isinstance(value, list):
                                # No index for sub-items; print one line per value
                                for item in value:
                                    log(test_result, f"{key}: {item}")
                            elif isinstance(value, dict):
                                # Flatten one level without indices
                                for sub_key, sub_val in value.items():
                                    log(test_result, f"{key}.{sub_key}: {sub_val}")
                            else:
                                log(test_result, f"{key}: {value}")

                    elif isinstance(obj, list):
                        # Index only for the MAIN (top-level) list items
                        for i, item in enumerate(obj):
                            if isinstance(item, dict):
                                for key, value in item.items():
                                    if isinstance(value, list):
                                        for sub_item in value:
                                            log(test_result, f"item[{i}].{key}: {sub_item}")  # no sub-index
                                    elif isinstance(value, dict):
                                        for sub_key, sub_val in value.items():
                                            log(test_result, f"item[{i}].{key}.{sub_key}: {sub_val}")  # no sub-index
                                    else:
                                        log(test_result, f"item[{i}].{key}: {value}")
                            elif isinstance(item, list):
                                # Nested list: repeat the same main index for each inner value (no sub-index)
                                for sub_item in item:
                                    log(test_result, f"item[{i}]: {sub_item}")
                            else:
                                log(test_result, f"item[{i}]: {item}")

                    else:
                        # Primitive (str/number/bool/null)
                        log(test_result, str(obj))

                except Exception:
                    # Fallbacks: if we had chunk tokens, print each as a separate line; else raw text
                    try:
                        if 'chunks' in locals() and isinstance(chunks, list):
                            for chunk in chunks:
                                log(test_result, str(chunk))
                        else:
                            log(test_result, resp_text)
                    except Exception:
                        log(test_result, resp_text)



            # ---------- close the test section ----------
            total_ms = int((time.time() - section_wall_start) * 1000)
            self.logger.test_end(outcome=test_result.test_result, duration_ms=total_ms)
            # --------------------------------------------------------

            return test_result

        finally:
            if test_result is not None and dab_request_topic in self.HEAVY_TOPICS and resp_text:
                outcome = "SUCCESS" if status_code == 200 else f"ERROR {status_code}"
                test_result.response = json.dumps({
                    "status": status_code,
                    "summary": f"Response omitted for heavy topic '{dab_request_topic}' (HTTP {status_code} {outcome})",
                })
            if dab_request_topic == "content/open":
                self.dab_checker.clear_opened_content_entry()
            if test_result is not None and state_change_attempted:
                self._restore_request(device_id, restore_request, test_result)
            if dab_request_topic == "applications/install":
                try:
                    from util.runtime_api_server import stop_runtime_install_bridge

                    stop_runtime_install_bridge()
                except Exception:
                    pass
            # Always try to go back Home after the test, regardless of outcome/early return/exception.
            try:
                self.return_to_home_after_test(device_id)
            except Exception:
                # best-effort cleanup; never let this affect runner flow
                pass

    def Execute_Functional_Tests(self, device_id, functional_tests, test_result_output_path="", emit_summary=True):
        """
        Functional runner that mirrors conformance preflight:
        - For EACH test: run DAB version check, then discovery + health-check.
        - If preflight fails once, mark current + remaining as SKIPPED and stop.
        """
        result_list = []
        terminated_run = False
        total_count = len(functional_tests)
        suite_wall_start = time.time()
        dab_version = self.dab_version  # Get the device's DAB version once

        for idx, test_case in enumerate(functional_tests, 1):
            try:
                # Updated tuple unpacking to include the test_version
                dab_topic, test_category, test_func, test_name, test_version, *_ = test_case
            except ValueError:
                # Handle older test case definitions without a version
                dab_topic, test_category, test_func, test_name = test_case[:4]
                test_version = "2.0"  # Default to a version that will always pass
            except Exception:
                dab_topic, test_category, test_func, test_name, test_version = ("unknown/topic", "functional", None, "Unknown", "2.0")

            # progress line (like conformance)
            pretty_name = test_name if isinstance(test_name, str) and test_name.strip() else f"{dab_topic}/{test_category}"
            self.logger.result(f"functional progress {idx}/{total_count}: {pretty_name} on topic '{dab_topic}'.")

            # --- open a test section (mirrors conformance) ---
            test_id = to_test_id(f"{dab_topic}/{pretty_name}")
            self.logger.test_start(
                name=pretty_name,
                test_id=test_id,
                topic=dab_topic,
                device=device_id,
                request_body="{}",
                suite="functional"
            )
            section_wall_start = time.time()
            outcome_for_end = "SKIPPED"  # default if we bail early
            # --------------------------------------------------

            # MODIFIED: Use packaging.version for robust comparison
            try:
                if Version(dab_version) < Version(test_version):
                    outcome_for_end = "OPTIONAL_FAILED"
                    log_msg = f"[OPTIONAL_FAILED] Requires DAB Version {test_version}, but device version is {dab_version}. Skipping test."
                    self.logger.warn(log_msg)
                    tr = TestResult(
                        test_id, device_id, dab_topic, "{}", outcome_for_end, "",
                        [log_msg]
                    )
                    result_list.append(tr)
                    total_ms = int((time.time() - section_wall_start) * 1000)
                    self.logger.test_end(outcome=outcome_for_end, duration_ms=total_ms)
                    continue  # Skip to the next test in the loop
            except InvalidVersion as e:
                # Log a warning but allow the test to proceed if versions are malformed
                self.logger.warn(f"[WARNING] Could not compare DAB versions (required: '{test_version}', device: '{dab_version}'): {e}")

            try:
                # preflight (may raise PreflightTermination)
                self._preflight_before_each_test_or_raise(device_id)
            except PreflightTermination:
                self.preflight_terminated = True
                # Mark THIS test as skipped
                tr = TestResult(
                    test_id, device_id, dab_topic, "{}", "SKIPPED", "",
                    ["Preflight failed (discovery/health). Skipping this and remaining functional tests."]
                )
                result_list.append(tr)
                outcome_for_end = "SKIPPED"
                total_ms = int((time.time() - section_wall_start) * 1000)
                self.logger.test_end(outcome=outcome_for_end, duration_ms=total_ms)

                # Mark REMAINING tests as skipped too (no start/end sections for them)
                for remaining in functional_tests[idx:]:
                    try:
                        r_topic, r_category, *_ = remaining
                    except Exception:
                        r_topic, r_category = ("unknown/topic", "functional")
                    r_test_id = to_test_id(f"{r_topic}/{r_category}")
                    result_list.append(
                        TestResult(
                            r_test_id, device_id, r_topic, "{}", "SKIPPED", "",
                            ["Run terminated during preflight. Remaining functional tests skipped."]
                        )
                    )
                terminated_run = True
                break

            # Preflight OK → run the functional test
            try:
                if callable(test_func):
                    result = None
                    try:
                        result = test_func(dab_topic, pretty_name, self, device_id)
                        # Ensure we always append a TestResult-like object
                        if result is None:
                            result = TestResult(
                                test_id, device_id, dab_topic, "{}", "SKIPPED", "",
                                ["Functional test returned no result object."]
                            )
                        # A request without a valid response is a failure, even when the
                        # test's generic exception handler reported SKIPPED.
                        # PASS is kept: polling loops expect timeouts while rebooting.
                        if getattr(result, "no_response", False) and getattr(result, "test_result", None) in ("SKIPPED", "UNKNOWN"):
                            result.test_result = "FAILED"
                            # 'outcome' is the serialized field; tests using finish() set both
                            result.outcome = "FAILED"
                            log(result, "[FAILED] A DAB request received no valid response.")
                        result_list.append(result)
                        # derive outcome for the end marker
                        outcome_for_end = getattr(result, "test_result", None) or getattr(result, "outcome", "UNKNOWN")
                    finally:
                        # Always return to Home after each test
                        try:
                            self.return_to_home_after_test(device_id)
                        except Exception:
                            pass
                else:
                    # Not callable — record as SKIPPED but keep going
                    bad_id = to_test_id(f"{dab_topic}/{test_category}")
                    bad_result = TestResult(
                        bad_id, device_id, dab_topic, "{}", "SKIPPED", "",
                        ["Invalid functional test function: not callable."]
                    )
                    result_list.append(bad_result)
                    outcome_for_end = "SKIPPED"
                    # Still try to return Home for consistency
                    try:
                        self.return_to_home_after_test(device_id)
                    except Exception:
                        pass

            except Exception as e:
                self.logger.error(f"Functional test execution failed: {e}")
                # Even on runner-level exceptions, still try returning Home
                try:
                    self.return_to_home_after_test(device_id)
                except Exception:
                    pass
                tr = TestResult(
                    test_id, device_id, dab_topic, "{}", "SKIPPED", "",
                    [f"Functional test execution failed: {e}"]
                )
                result_list.append(tr)
                outcome_for_end = "SKIPPED"

            try:
                from util.runtime_api_server import stop_runtime_install_bridge

                stop_runtime_install_bridge()
            except Exception:
                pass

            # --- close the test section (mirrors conformance) ---
            total_ms = int((time.time() - section_wall_start) * 1000)
            self.logger.test_end(outcome=outcome_for_end, duration_ms=total_ms)
            # -----------------------------------------------------

        if not test_result_output_path:
            test_result_output_path = "./test_result/functional_result.json"

        device_info = self.get_device_info(device_id)
        total_wall_ms = int((time.time() - suite_wall_start) * 1000)
        self.write_test_result_json(
            "functional",
            result_list,
            test_result_output_path,
            device_info=device_info,
            total_wall_ms=total_wall_ms,
            emit_summary=emit_summary,
        )

        if terminated_run and self.verbose:
            self.logger.info("Functional test run ended early. Results file is written.")

    # -----------------------------
    # Conformance (suite) runner
    # -----------------------------
    def Execute_All_Tests(self, suite_name, device_id, Test_Set, test_result_output_path):
        if not self.dab_version:
            self.detect_dab_version(device_id)

        if suite_name == "functional":
            self.Execute_Functional_Tests(device_id, Test_Set, test_result_output_path)
            return
        
        # show total tests once (always as RESULT)
        total_tests = len(Test_Set)
        self.logger.result(f"Starting {suite_name} suite with {total_tests} tests.")
        suite_wall_start = time.time()
        result_list = TestSuite([], suite_name)
        try:
            # enumerate to print progress before each test
            for idx, test in enumerate(Test_Set, start=1):
                try:
                    topic, _body, _func, _expected, title, _is_negative, _ver = self.unpack_test_case(test)
                    if topic and title:
                        self.logger.result(f"{suite_name} progress {idx}/{total_tests}: {title} on topic '{topic}'.")
                    else:
                        self.logger.result(f"{suite_name} progress {idx}/{total_tests}: (test case not resolved).")
                except Exception:
                    self.logger.result(f"{suite_name} progress {idx}/{total_tests}: (test case not resolved).")

                r = self.Execute(device_id, test)
                if r:
                    result_list.test_result_list.append(r)
        except PreflightTermination:
            self.preflight_terminated = True
            self.logger.warn("The run was terminated during the preflight stage. Writing partial results and stopping.")

        if (len(test_result_output_path) == 0):
            test_result_output_path = f"./test_result/{suite_name}.json"
        device_info = self.get_device_info(device_id)
        total_wall_ms = int((time.time() - suite_wall_start) * 1000)
        self.write_test_result_json(suite_name, result_list.test_result_list, test_result_output_path, device_info = device_info, total_wall_ms=total_wall_ms)

    # -----------------------------
    # Single test runner
    # -----------------------------
    def Execute_Single_Test(self, suite_name, device_id, test_case_or_cases, test_result_output_path="", emit_summary=True):
        if not self.dab_version:
            self.detect_dab_version(device_id)

        if suite_name == "functional":
            self.Execute_Functional_Tests(
                device_id,
                test_case_or_cases,
                test_result_output_path,
                emit_summary=emit_summary,
            )
            return
        suite_wall_start = time.time()
        result_list = TestSuite([], suite_name)
        try:
            if isinstance(test_case_or_cases, list):
                for test_case in test_case_or_cases:
                    result = self.Execute(device_id, test_case)
                    if result:
                        result_list.test_result_list.append(result)
            else:
                result = self.Execute(device_id, test_case_or_cases)
                if result:
                    result_list.test_result_list.append(result)
        except PreflightTermination:
            self.preflight_terminated = True
            self.logger.warn("The run was terminated during the preflight stage. Writing partial results and stopping.")

        if len(test_result_output_path) == 0:
            test_result_output_path = f"./test_result/{suite_name}_single.json"
        device_info = self.get_device_info(device_id)
        total_wall_ms = int((time.time() - suite_wall_start) * 1000)
        self.write_test_result_json(
            suite_name,
            result_list.test_result_list,
            test_result_output_path,
            device_info=device_info,
            total_wall_ms=total_wall_ms,
            emit_summary=emit_summary,
        )

    # -----------------------------
    # JSON writer & utilities
    # -----------------------------
    def write_test_result_json(self, suite_name, result_list, output_path="", device_info=None, total_wall_ms=None, emit_summary=True):
        """
        Serialize and write the test results to a JSON file in a structured format.

        Args:
            suite_name (str): The name of the test suite executed.
            result_list (list): List of TestResult objects containing individual test outcomes.
            output_path (str): The file path where the JSON output should be saved.
            This function computes a result summary, validates the result content,
            and writes a detailed structured JSON with summary and test details.
        """
        if not output_path:
            output_path = f"./test_result/{suite_name}.json"
        os.environ["DAB_RESULTS_JSON"] = os.path.abspath(output_path)

        def _outcome_of(r):
            return getattr(r, "test_result", None) or getattr(r, "outcome", None) or ""

        # Keep only well-formed TestResult objects
        valid_results = []
        for r in result_list:
            try:
                # accept if either .test_result or .outcome exists
                if all(hasattr(r, a) for a in ("test_id", "device_id", "operation", "request")) and _outcome_of(r):
                    valid_results.append(r)
                else:
                    self.logger.warn(f"An incomplete test result was skipped in the JSON writer: {r}")
            except Exception:
                self.logger.warn(f"An invalid result object was skipped in the JSON writer: {r}")

        # --- Summarize heavy topics (no artifact saving here) ---
        for r in valid_results:
            topic = getattr(r, "operation", "") or getattr(r, "topic", "")
            if topic not in self.HEAVY_TOPICS:
                continue

            # Parse response to dict (best-effort) for status summarization
            resp_raw = getattr(r, "response", None)

            # Skip if already summarized
            if isinstance(resp_raw, str) and resp_raw.startswith("Response summary for "):
                pass
            # NEW: if response is already a list, summarize by length and skip parsing
            elif isinstance(resp_raw, list):  # e.g., old runs that tokenized the body
                setattr(r, "response", f"Response summary for '{topic}': list with {len(resp_raw)} items")
            else:
                if isinstance(resp_raw, dict):
                    resp_obj = resp_raw
                elif isinstance(resp_raw, str) and resp_raw.strip():
                    try:
                        resp_obj = json.loads(resp_raw)
                    except Exception:
                        resp_obj = {}
                else:
                    resp_obj = {}

                # Build concise summary (no big payloads in results.json)
                status = resp_obj.get("status") if isinstance(resp_obj, dict) else None
                if isinstance(status, int):
                    outcome = "SUCCESS" if status == 200 else f"ERROR {status}"
                    summary = f"Response summary for '{topic}': HTTP {status} ({outcome})"
                else:
                    summary = f"Response summary for '{topic}': stored artifact; see logs."
                setattr(r, "response", summary)
            # Ensure a logs list exists; reference any path that the step saved
            try:
                if not hasattr(r, "logs") or r.logs is None:
                    setattr(r, "logs", [])
                saved_path = getattr(r, "saved_image_path", None)
                if topic == "output/image" and saved_path:
                    r.logs.append(f"[INFO] Screenshot (from step): {saved_path}")
            except Exception:
                pass
            # NEW: scrub any previously-added response lines from logs for heavy topics
            # (keeps only non-response lines, like the screenshot info above)
            try:
                if hasattr(r, "logs") and isinstance(r.logs, list):
                    cleaned = []
                    for ln in r.logs:
                        # keep non-strings (dict/list), and non-response info lines
                        if not isinstance(ln, str):
                            cleaned.append(ln); continue
                        s = ln.lstrip()
                        # Remove only raw response previews (JSON-ish), not our structured log tags like [TEST]/[INFO]/[PASS].
                        if s.startswith("{") or s.startswith("status:") or s.startswith("[RESPONSE"):
                            continue
                        if s.startswith("item[") or s.startswith("items["):
                            continue
                        # Only drop JSON-like arrays, not log tags.
                        if s.startswith("[{") or s.startswith('["') or (len(s) > 1 and s[0] == "[" and s[1].isdigit()):
                            continue
                        cleaned.append(ln)
                    r.logs = cleaned
            except Exception:
                pass

        # -------------------------------------------------------------------------------

        # Clean only valid results so what we write is tidy (keep logs!)
        self.clean_result_fields(valid_results, fields_to_clean=["request", "response"])
        self.last_valid_results = list(valid_results)

        # Counts must match what we write
        total = len(valid_results)
        passed = sum(1 for t in valid_results if _outcome_of(t) == "PASS")
        failed = sum(1 for t in valid_results if _outcome_of(t) == "FAILED")
        optional_failed = sum(1 for t in valid_results if _outcome_of(t) == "OPTIONAL_FAILED")
        skipped = sum(1 for t in valid_results if _outcome_of(t) == "SKIPPED")

        result_data = {
            "test_version": get_test_tool_version(),
            "suite_name": suite_name,
            "device_info": device_info if device_info else {},
            "result_summary": {
                "tests_executed": total,
                "tests_passed": passed,
                "tests_failed": failed,
                "tests_optional_failed": optional_failed,
                "tests_skipped": skipped,
                "overall_passed": (failed == 0 and skipped == 0)
            },
            "test_result_list": valid_results
        }
        overall_ok = (failed == 0 and skipped == 0)
        if emit_summary:
            self.logger.result("══════════════════════════════════════════════════════════════════════════════")
            if total_wall_ms is not None:
                try:
                    pretty = self.logger._fmt_duration(total_wall_ms)
                    self.logger.result(f"Total Time: {pretty} ({int(total_wall_ms)} ms)")
                except Exception:
                    # fallback just in case
                    self.logger.result(f"Total Time: {int(total_wall_ms)} ms")
            self.logger.result("Final Results Summary")
            self.logger.result(f"Suite Summary: {suite_name}")
            self.logger.result(f"Executed        : {total}")
            self.logger.result(f"  PASS          : {passed}")
            self.logger.result(f"  FAIL          : {failed}")
            self.logger.result(f"  OPTIONAL_FAIL : {optional_failed}")
            self.logger.result(f"  SKIPPED       : {skipped}")
            self.logger.result("Results by test:")
            for result in valid_results:
                outcome = _outcome_of(result)
                test_id = getattr(result, "test_id", "<unknown>")
                self.logger.result(f"  {outcome:<16} {test_id}")
            self.logger.result(f"Overall Passed  : {'YES' if overall_ok else 'NO'}")
            self.logger.result("══════════════════════════════════════════════════════════════════════════════")
        try:
            with open(output_path, "w", encoding="utf-8") as f:
                # Beautify using jsons and indent=4 passed through jdkwargs
                f.write(jsons.dumps(result_data, jdkwargs={"indent": 4}))
            self.logger.ok(f"Saved the results JSON at {os.path.abspath(output_path)}.")
            return os.path.abspath(output_path)

        except (OSError, PermissionError, FileNotFoundError, TypeError) as e:
            # Catch only expected serialization or file write errors
            self.logger.error(f"Could not write the results JSON to '{output_path}'. Reason: {e}")
            return ""

    def unpack_test_case(self, test_case):
        return parse_test_case(test_case, self.valid_dab_topics)

    def detect_dab_version(self, device_id):
        """
        Detects DAB version by calling 'dab/version' once.
        Stores version string in self.dab_version.
        Honors override_dab_version if explicitly provided.
        """
        global DAB_VERSION
        if hasattr(self, 'override_dab_version') and self.override_dab_version:
            self.dab_version = self.override_dab_version
            DAB_VERSION = self.dab_version
            self.logger.info(f"Using the forced DAB version override: {self.dab_version}.")
            return
        try:
            self.dab_client.request(device_id, "version", "{}")
            response = self.dab_client.response()

            if response:
                resp_json = json.loads(response)
                # The version response lists every DAB version the device supports; use the highest
                valid_versions = []
                for v in resp_json.get("versions") or []:
                    try:
                        valid_versions.append((Version(str(v)), str(v)))
                    except InvalidVersion:
                        self.logger.warn(f"Ignoring invalid DAB version '{v}' in the version response.")
                if valid_versions:
                    self.dab_version = max(valid_versions)[1]
                    DAB_VERSION = self.dab_version
                    self.logger.info(f"DAB version detected: {self.dab_version}.")
                else:
                    self.logger.warn(f"The DAB version response has no valid 'versions' entry: {response}. Defaulting to 2.0.")
                    self.dab_version = "2.0"
            else:
                self.logger.warn("The DAB version check returned an empty response. Defaulting to 2.0.")
                self.dab_version = "2.0"

        except Exception as e:
            self.logger.error(f"Could not detect the DAB version due to an error: {e}. Defaulting to 2.0.")
            self.dab_version = "2.0"

    def get_device_info(self, device_id):
        try:
            self.dab_client.request(device_id, "device/info", "{}")
            response = self.dab_client.response()
            if response:
                device_info = json.loads(response)

                # Extract only the required fields
                filtered_info = {
                    'manufacturer': device_info.get('manufacturer'),
                    'model': device_info.get('model'),
                    'serialNumber': device_info.get('serialNumber'),
                    'chipset': device_info.get('chipset'),
                    'firmwareVersion': device_info.get('firmwareVersion'),
                    'firmwareBuild': device_info.get('firmwareBuild'),
                    'deviceId': device_info.get('deviceId')
                }
                return filtered_info
        except Exception as e:
            self.logger.error(f"Could not fetch the device info from 'dab/{device_id}/device/info'. Reason: {e}")
        return {}

    def clean_result_fields(self, result_list, fields_to_clean=["logs", "request", "response"]):
        """
        Clean specified fields before JSON dump:
        - Remove ANSI color codes
        - Decode escaped sequences
        - Remove surrounding quotes
        - Normalize multiline strings into clean lines
        """
        ansi_pattern = re.compile(r'\x1B\[[0-?]*[ -/]*[@-~]')
        for result in result_list:
            for field in fields_to_clean:
                if not hasattr(result, field):
                    continue
                raw_value = getattr(result, field)
                # Normalize to list of lines
                if isinstance(raw_value, list):
                    lines = raw_value
                else:
                    try:
                        decoded = bytes(str(raw_value), "utf-8").decode("unicode_escape")
                    except Exception:
                        decoded = str(raw_value)
                    lines = decoded.splitlines()
                # Clean each line
                cleaned_lines = []
                for line in lines:
                    line = ansi_pattern.sub('', line)
                    line = line.replace('"', '').replace("'", '')
                    line = line.strip()
                    if line:
                        cleaned_lines.append(line)
                setattr(result, field, cleaned_lines)
        return result_list

    def assert_device_available(self, device_id: str, fatal: bool = True) -> bool:
        """Ensure `device_id` is reachable via discovery (no health-check fallback)."""
        self.logger.info("Preflight: discovering devices to confirm the target is online.")
        try:
            devices = self.dab_client.discover_devices() or []
        except Exception as e:
            self.logger.warn(f"Discovery did not complete due to an error: {e}")
            devices = []

        if devices:
            target_ip = None
            pairs = []
            for d in devices:
                did = d.get("deviceId") or d.get("device_id")
                ip  = d.get("ip") or d.get("ipAddress") or "n/a"
                if did:
                    pairs.append(f"{did}:{ip}")
                    if did == device_id:
                        target_ip = ip
            self.logger.info(f"Discovered devices: {', '.join(pairs)}")

            if not target_ip:
                self.logger.fatal(f"The target device '{device_id}' was not found in discovery.")
                if fatal:
                    self.Close(); sys_exit(3)
                return False

            self.logger.ok(f"The target device '{device_id}' is reachable at {target_ip}.")
            return True

        # If we reach here, discovery returned no devices; do NOT fall back to health-check.
        self.logger.fatal("No devices were discovered, so the device availability cannot be verified.")
        if fatal:
            try:
                self.Close()
            except AttributeError:
                try:
                    self.dab_client.disconnect()
                except Exception:
                    pass
            sys_exit(4)
        return False
    
    def return_to_home_after_test(self, device_id, logs=None, delay=0.5):
        """
        Best-effort: send KEY_HOME once so the next test starts from Home.
        Swallows errors; adds a short log line if provided.
        """
        try:
            self.execute_cmd(device_id, "input/key-press", json.dumps({"keyCode": "KEY_HOME"}))
            _ = self.dab_client.response()  # drain response if any
            time.sleep(delay)
            if logs is not None:
                logs.append("[INFO] Post-test: sent KEY_HOME.")
        except Exception:
            if logs is not None:
                logs.append("[WARN] Post-test KEY_HOME failed (ignored).")

    def Close(self):
        self.dab_client.disconnect()

def Default_Validations(test_result, durationInMs=0, expectedLatencyMs=0):
    sleep(0.2)
    log(test_result, f"\n{test_result.operation} Latency, Expected: {expectedLatencyMs} ms, Actual: {durationInMs} ms\n")
    if durationInMs > expectedLatencyMs:
        log(test_result, f"{test_result.operation} took more time than expected.\n")
        return False
    return True

def get_test_tool_version():
    try:
        with open("test_version.txt", "r") as f:
            return f.read().strip()
    except FileNotFoundError:
        return "dev.000000"

def log(test_result, str_print):
    """
    Print to console (with color), but store a cleaned line in result.logs:
    - Strip any leading timestamp and [LEVEL] tag
    - Remove ANSI escape sequences (so no \\u001b... in JSON)
    """
    # Timestamp + optional [LEVEL] tag at the start of the line
    ts_re = re.compile(
        r'^\s*'                                   # leading spaces
        r'(?:\d{4}-\d{2}-\d{2}[ T]'               # date + space or T
        r'\d{2}:\d{2}:\d{2}(?:\.\d+)?\s*)?'       # time(.ms) (optional)
        r'(?:\[[A-Z]+\]\s*)?'                     # optional [LEVEL] tag
    )
    # ANSI escape sequences (e.g., \x1b[36m) — shown as \u001b in JSON
    ansi_re = re.compile(r'\x1B\[[0-?]*[ -/]*[@-~]')
    s = str(str_print).replace("\r\n", "\n")
    for raw in s.split("\n"):
        line = raw.strip()
        if not line:
            continue
        # Console: keep original (colors preserved by LOGGER)
        LOGGER.result(line)
        # JSON: strip timestamp/level + ANSI codes
        try:
            clean = ts_re.sub("", line)
            clean = ansi_re.sub("", clean)
            clean = clean.strip()
        except Exception:
            clean = line
        test_result.logs.append(clean)

def YesNoQuestion(test_result, question=""):
    positive = ['yes', 'y']
    negative = ['no', 'n']

    # ANSI colors
    GREEN = "\x1b[32m"
    RED   = "\x1b[31m"
    CYAN  = "\x1b[36m"
    YELL  = "\x1b[33m"
    RESET = "\x1b[0m"

    while True:
        # Show the prompt with colors: question in cyan, Y in green, N in red
        colored_prompt = f"{CYAN}{question}{RESET} ({GREEN}Y{RESET}/{RED}N{RESET})"
        # ensure prompt appears on a new line even if the previous print used end=''
        log(test_result, colored_prompt)
        user_input = readchar()
        lower = user_input.lower()
        if lower in positive:
            log(test_result, f"{GREEN}[{user_input}]{RESET}")
            return True
        elif lower in negative:
            log(test_result, f"{RED}[{user_input}]{RESET}")
            return False
        else:
            log(test_result, f"{YELL}[{user_input}] Please press Y or N.{RESET}")
            continue

def to_test_id(input_string):
    return ''.join(item.title() for item in split('([^a-zA-Z0-9])', input_string) if item.isalnum())
