from dab_client import DabClient
from schema import dab_response_validator
from util.enforcement_manager import EnforcementManager
from util.enforcement_manager import ValidateCode
from util.settings_resolver import (
    DYNAMIC_ALTERNATIVE,
    DYNAMIC_INVALID,
    READ_ONLY_SETTINGS,
    extract_settings_map,
    is_setting_descriptor_supported,
    is_value_supported,
    select_alternative_value,
    select_invalid_value,
    values_equal,
)
from time import sleep
import json
from logger import LOGGER  # <— use the shared singleton logger

class DabChecker:
    def __init__(self, dab_tester):
        self.dab_tester = dab_tester
        self.logger = LOGGER

        # Keep track of the dynamically selected ContentEntry for content/open post-check
        self._last_opened_content_entry = None
        # Avoid repeatedly hammering a failing/timing-out system/settings/list endpoint.
        self._settings_list_failures = {}

    def __parse_single_setting_request(self, dab_request_body):
        """Parse a single-key ``system/settings/set`` body into ``(key, value, err)``."""
        if isinstance(dab_request_body, dict):
            obj = dab_request_body
        else:
            raw = (dab_request_body or "").strip()
            if not raw:
                return None, None, "empty request body"
            try:
                obj = json.loads(raw)
            except Exception as err:
                return None, None, str(err)
        if not isinstance(obj, dict) or len(obj) != 1:
            return None, None, "expected a single-key JSON object"
        (key, value), = obj.items()
        return key, value, None

    def __ensure_supported_settings(self, device_id):
        """Return ``(settings_map, error_log)`` from cache or a fresh device fetch."""
        em = EnforcementManager()
        cached = em.get_supported_settings()
        if em.check_supported_settings() and isinstance(cached, dict) and cached.get("status") == 200:
            self._settings_list_failures.pop(device_id, None)
            self.logger.info("Using cached system/settings/list data.")
            return extract_settings_map(cached), ""

        if device_id in self._settings_list_failures:
            return None, self._settings_list_failures[device_id]

        self.logger.info("Fetching system/settings/list from device...")
        resp = self.__execute_cmd(device_id, "system/settings/list", "{}")
        if not resp or not isinstance(resp, dict) or resp.get("status") != 200:
            last = self.dab_tester.dab_client.last_error_code()
            self.logger.warn(f"system/settings/list unavailable (error {last}).")
            err_log = f"\nsystem/settings/list unavailable (error {last}); cannot verify setting support.\n"
            self._settings_list_failures[device_id] = err_log
            return None, err_log

        self._settings_list_failures.pop(device_id, None)
        em.set_supported_settings(resp)
        settings_map = extract_settings_map(resp)
        self.logger.info("Cached system/settings/list from device.")
        return settings_map, ""

    def resolve_settings_set_request(self, device_id, dab_request_body, is_negative=False):
        """Resolve a ``system/settings/set`` request dynamically before execution.

        Consults ``system/settings/list`` for capability support and reads the
        device's current value via ``system/settings/get`` once so that:

        - Unsupported settings return ``ValidateCode.UNSUPPORT`` without mutating state.
        - Positive tests select an alternative supported value different from the
          current value (when more than one option exists) and return a restore
          tuple to put back the original value after the test.
        - Dynamic negative tests select an unlisted or out-of-range value from
          the advertised descriptor while keeping static bad-request payloads intact.

        Args:
            device_id: Target DAB device identifier.
            dab_request_body: JSON string or single-key dict request template.
            is_negative: True when executing a negative/bad-request test case.

        Returns:
            Tuple ``(resolved_body_str, restore_request, ValidateCode, log_text)``.
        """
        request_key, raw_value, parse_err = self.__parse_single_setting_request(dab_request_body)
        if parse_err is not None:
            self.logger.warn(f"system/settings/set: could not parse request body ({parse_err}).")
            if dab_request_body is None:
                body_str = "{}"
            elif isinstance(dab_request_body, str):
                body_str = dab_request_body
            else:
                body_str = json.dumps(dab_request_body)
            return body_str, None, ValidateCode.UNCERTAIN, f"\nsystem/settings/set: could not parse request ({parse_err}).\n"

        if request_key in READ_ONLY_SETTINGS:
            reason = f"'{request_key}' is read-only/OS-managed and cannot be set via system/settings/set."
            self.logger.info(reason)
            return None, None, ValidateCode.UNSUPPORT, f"\n{reason}\n"

        settings_map, err_log = self.__ensure_supported_settings(device_id)
        if settings_map is None:
            return None, None, ValidateCode.UNSUPPORT, err_log

        supported, support_reason = is_setting_descriptor_supported(settings_map, request_key)
        if not supported:
            self.logger.info(support_reason)
            return None, None, ValidateCode.UNSUPPORT, f"\n{support_reason}\n"

        log_lines = [f"[INFO] {support_reason}"]

        # Fetch current value once to select an alternative value and prepare restore state.
        has_current = False
        current_value = None
        restore_request = None
        current_resp = self.__execute_cmd(device_id, "system/settings/get", "{}")
        if isinstance(current_resp, dict) and current_resp.get("status") == 200 and request_key in current_resp:
            has_current = True
            current_value = current_resp[request_key]
            restore_request = (
                "system/settings/set",
                json.dumps({request_key: current_value}),
                {request_key: current_value},
            )
            log_lines.append(f"[INFO] Captured original '{request_key}' value from system/settings/get: {current_value!r}.")
        else:
            log_lines.append(
                f"[WARN] Current value for '{request_key}' was not returned by system/settings/get; restore will be skipped."
            )

        if is_negative:
            if raw_value == DYNAMIC_INVALID:
                invalid_val, note = select_invalid_value(settings_map, request_key)
                if invalid_val is None:
                    return None, None, ValidateCode.UNSUPPORT, f"\n{note}\n"
                resolved_body = json.dumps({request_key: invalid_val})
                log_lines.append(f"[INFO] {note}")
            else:
                resolved_body = dab_request_body if isinstance(dab_request_body, str) else json.dumps(dab_request_body)
                log_lines.append(f"[INFO] Negative test for '{request_key}'; sending invalid payload as-is.")
            return resolved_body, restore_request, ValidateCode.SUPPORT, "\n".join(log_lines)

        # Positive test: select a supported alternative value different from current_value.
        if raw_value == DYNAMIC_ALTERNATIVE:
            selected, changed, note = select_alternative_value(
                settings_map, request_key, current_value=current_value, has_current=has_current
            )
            if selected is None:
                return None, None, ValidateCode.UNSUPPORT, f"\n{note}\n"
            resolved_body = json.dumps({request_key: selected})
            log_lines.append(f"[INFO] {note}")
            if not changed:
                restore_request = None
            return resolved_body, restore_request, ValidateCode.SUPPORT, "\n".join(log_lines)

        # Explicit literal positive payload (e.g. custom test case): keep if supported, else adapt.
        if is_value_supported(settings_map, request_key, raw_value):
            resolved_body = json.dumps({request_key: raw_value})
            log_lines.append(f"[INFO] Explicit value {raw_value!r} for '{request_key}' is supported by system/settings/list.")
            if has_current and values_equal(raw_value, current_value):
                restore_request = None
            return resolved_body, restore_request, ValidateCode.SUPPORT, "\n".join(log_lines)

        selected, changed, note = select_alternative_value(
            settings_map, request_key, current_value=current_value, has_current=has_current
        )
        if selected is None:
            return None, None, ValidateCode.UNSUPPORT, f"\n{note}\n"
        resolved_body = json.dumps({request_key: selected})
        log_lines.append(f"[INFO] Requested value {raw_value!r} not in system/settings/list; {note}")
        if not changed:
            restore_request = None
        return resolved_body, restore_request, ValidateCode.SUPPORT, "\n".join(log_lines)

    def __execute_cmd(self, device_id, dab_topic, dab_body):
        # verbose detail about the command being sent
        self.logger.info(f"Sending request to '{dab_topic}' for device '{device_id}'.")
        code = self.dab_tester.execute_cmd(device_id, dab_topic, dab_body)
        dab_response = self.dab_tester.dab_client.response()
        if code == 0:
            self.logger.ok(f"Received a valid response from '{dab_topic}'.")
            try:
                response = json.loads(dab_response)
            except Exception as e:
                self.logger.warn(f"Response payload from '{dab_topic}' was not valid JSON: {e}")
                return None
            return response
        else:
            err = self.dab_tester.dab_client.last_error_code()
            self.logger.warn(f"No valid response from '{dab_topic}'. Error code: {err}")
            return None

    def is_operation_supported(self, device_id, operation):
        validate_code = ValidateCode.UNCERTAIN
        prechecker_log = f"\n{operation} is uncertain whether it is supported on this device. Ongoing...\n"
        if not EnforcementManager().get_supported_operations():
            dab_precheck_topic = "operations/list"
            dab_precheck_body = "{}"
            self.logger.info("Fetching the list of supported DAB operations from the device.")
            dab_response = self.__execute_cmd(device_id, dab_precheck_topic, dab_precheck_body)
            operations = dab_response['operations'] if dab_response is not None else None
            EnforcementManager().add_supported_operations(operations)

        if not EnforcementManager().get_supported_operations():
            # rely on caller to emit prechecker_log as a result line
            return validate_code, prechecker_log

        if EnforcementManager().is_operation_supported(operation):
            validate_code = ValidateCode.SUPPORT
            prechecker_log = f"\n{operation} is supported on this device. Ongoing...\n"
        else:
            validate_code = ValidateCode.UNSUPPORT
            prechecker_log = f"\n{operation} is NOT supported on this device. Ongoing...\n"

        return validate_code, prechecker_log

    def precheck(self, device_id, dab_request_topic, dab_request_body):
        """
        Checks if the DAB operation is supported by the target before send the DAB request to the target.

        Args:
            device_id: The device id
            dab_request_topic: the request dab topic
            dab_request_body: the request dab body

         Returns:
            validate_code:
                ValidateCode.SUPPORT, target supports this DAB operation.
                ValidateCode.UNSUPPORT, target doesn't support this DAB operation.
                ValidateCode.UNCERTAIN, uncertain whether the target support this DAB operation.
            prechecker_log:
                output message
        """
        match dab_request_topic:
            case 'system/settings/set':
                return self.__precheck_system_settings_set(device_id, dab_request_body)
            case 'voice/set':
                return self.__precheck_voice_set(device_id, dab_request_body)
            case 'voice/send-text' | 'voice/send-audio':
                return self.__precheck_voice_send_text_audio(device_id, dab_request_body)
            case 'device-telemetry/start':
                return self.__precheck_device_telemetry_start(device_id, dab_request_body)
            case 'device-telemetry/stop':
                return self.__precheck_device_telemetry_stop(device_id, dab_request_body)
            case 'app-telemetry/start':
                return self.__precheck_app_telemetry_start(device_id, dab_request_body)
            case 'app-telemetry/stop':
                return self.__precheck_app_telemetry_stop(device_id, dab_request_body)
            case 'input/key-press' | 'input/long-key-press':
                return self.__precheck_key_press(device_id, dab_request_body)
            case 'system/logs/stop-collection':
                return self.__precheck_logs_stop_collection(device_id, dab_request_body)
            case _:
                return ValidateCode.SUPPORT, ""

    def __precheck_system_settings_set(self, device_id, dab_request_body):
        """Verify whether the target setting key is advertised as supported."""
        request_key, _request_value, parse_err = self.__parse_single_setting_request(dab_request_body)
        if parse_err is not None:
            self.logger.warn(f"settings/set precheck: invalid request body ({parse_err}).")
            return ValidateCode.UNCERTAIN, f"\nsettings/set: invalid request body ({parse_err}); UNCERTAIN.\n"

        if request_key in READ_ONLY_SETTINGS:
            reason = f"'{request_key}' is read-only/OS-managed and cannot be set via system/settings/set."
            self.logger.info(reason)
            return None, None, ValidateCode.UNSUPPORT, f"\n{reason}\n"

        settings_map, err_log = self.__ensure_supported_settings(device_id)
        if settings_map is None:
            return ValidateCode.UNSUPPORT, err_log

        supported, reason = is_setting_descriptor_supported(settings_map, request_key)
        self.logger.info(reason)
        if not supported:
            return ValidateCode.UNSUPPORT, f"\n{reason}\n"
        return ValidateCode.SUPPORT, f"\n{reason}\n"

    def __precheck_voice_set(self, device_id, dab_request_body):
        request_body = json.loads(dab_request_body)
        (request_key, request_value), = request_body.items()
        dab_precheck_topic = "voice/list"
        dab_precheck_body = "{}"

        validate_code = ValidateCode.UNCERTAIN
        prechecker_log = f"\nvoice set {request_value['name']} is uncertain whether it is supported on this device. Ongoing...\n"

        if not EnforcementManager().get_supported_voice_assistants():
            self.logger.info("Fetching the list of supported voice systems from the device.")
            dab_response = self.__execute_cmd(device_id, dab_precheck_topic, dab_precheck_body)

            if not dab_response or 'voiceSystems' not in dab_response:
                EnforcementManager().set_supported_voice_assistants(None)
                return validate_code, prechecker_log

            EnforcementManager().set_supported_voice_assistants(dab_response['voiceSystems'])

        voice_assistant = EnforcementManager().get_supported_voice_assistants(request_value['name'])

        if not voice_assistant:
            prechecker_log = f"\nvoice set {request_key} is NOT supported on this device. Ongoing...\n"
            return ValidateCode.UNSUPPORT, prechecker_log

        prechecker_log = f"\nvoice set {request_key} is supported on this device. Ongoing...\n"
        return ValidateCode.SUPPORT, prechecker_log

    def __precheck_voice_send_text_audio(self, device_id, dab_request_body):
        request_body = json.loads(dab_request_body)
        request_voice_system = request_body['voiceSystem']
        dab_precheck_body = json.dumps({"voiceSystem": {"name": request_voice_system, "enabled": True}}, indent = 4)

        validate_code, prechecker_log = self.__precheck_voice_set(device_id, dab_precheck_body)

        if validate_code == ValidateCode.UNCERTAIN:
            return validate_code, prechecker_log
        elif validate_code == ValidateCode.UNSUPPORT:
            prechecker_log = f"\nvoice system {request_voice_system} is NOT supported on this device. Ongoing...\n"
            return validate_code, prechecker_log

        voice_assistant = EnforcementManager().get_supported_voice_assistants(request_voice_system)
        if voice_assistant["enabled"]:
            prechecker_log = f"\nvoice system {request_voice_system} is enabled on this device. Ongoing...\n"
            return validate_code, prechecker_log

        self.logger.info(f"Voice system '{request_voice_system}' is disabled. Attempting to enable it for this test.")
        dab_precheck_topic = "voice/set"
        voice_assistant["enabled"] = True
        dab_precheck_body = json.dumps({"voiceSystem": voice_assistant}, indent = 4)

        self.__execute_cmd(device_id, dab_precheck_topic, dab_precheck_body)
        sleep(5)
        validate_result, precheck_log = self.__check_voice_set(device_id, dab_precheck_body)

        if validate_result:
            prechecker_log = f"\nvoice system {request_voice_system} is enabled on this device. Ongoing...\n"
            return ValidateCode.SUPPORT, prechecker_log

        prechecker_log = f"\nvoice system {request_voice_system} is not enabled on this device. Ongoing...\n"
        return ValidateCode.UNSUPPORT, prechecker_log

    def __precheck_device_telemetry_start(self, device_id, dab_request_body):
        dab_precheck_topic = "device-telemetry/stop"
        dab_precheck_body = "{}"

        self.logger.info("Stopping any existing device telemetry so the start request can be validated cleanly.")
        self.__execute_cmd(device_id, dab_precheck_topic, dab_precheck_body)
        prechecker_log = f"\ndevice telemetry is stopped on this device. Try to start...\n"
        return ValidateCode.SUPPORT, prechecker_log

    def __precheck_device_telemetry_stop(self, device_id, dab_request_body):
        dab_precheck_topic = "device-telemetry/start"
        dab_precheck_body = json.dumps({"duration": 1000}, indent = 4)

        self.logger.info("Starting device telemetry briefly to verify the stop request behaves correctly.")
        self.__execute_cmd(device_id, dab_precheck_topic, dab_precheck_body)

        validate_result = self.__check_telemetry_metrics(device_id)

        if not validate_result:
            self.logger.warn("Device telemetry did not appear to start.")
            prechecker_log = f"\ndevice telemetry is not started.\n"
            return ValidateCode.UNSUPPORT, prechecker_log
        else:
            prechecker_log = f"\ndevice telemetry is started on this device. Try to stop...\n"
            return ValidateCode.SUPPORT, prechecker_log

    def __precheck_app_telemetry_start(self, device_id, dab_request_body):
        dab_precheck_topic = "app-telemetry/stop"
        request_body = json.loads(dab_request_body)
        appId = request_body['appId']
        dab_precheck_body = json.dumps({"appId": appId}, indent = 4)

        self.logger.info(f"Stopping any existing telemetry for app '{appId}' so the start request can be validated cleanly.")
        self.__execute_cmd(device_id, dab_precheck_topic, dab_precheck_body)
        prechecker_log = f"\napp {appId} telemetry is stopped on this device. Try to start...\n"
        return ValidateCode.SUPPORT, prechecker_log

    def __precheck_app_telemetry_stop(self, device_id, dab_request_body):
        dab_precheck_topic = "app-telemetry/start"
        request_body = json.loads(dab_request_body)
        appId = request_body['appId']
        dab_precheck_body = json.dumps({"appId": appId, "duration": 1000}, indent = 4)

        self.logger.info(f"Starting telemetry for app '{appId}' briefly to verify the stop request behaves correctly.")
        self.__execute_cmd(device_id, dab_precheck_topic, dab_precheck_body)

        validate_result = self.__check_telemetry_metrics(device_id, appId)

        if not validate_result:
            self.logger.warn(f"App '{appId}' telemetry did not appear to start.")
            prechecker_log = f"\napp {appId} telemetry is not started.\n"
            return ValidateCode.UNSUPPORT, prechecker_log
        else:
            prechecker_log = f"\napp {appId} telemetry is started on this device. Try to stop...\n"
            return ValidateCode.SUPPORT, prechecker_log

    def __precheck_key_press(self, device_id, dab_request_body):
        dab_precheck_topic = "input/key/list"
        dab_precheck_body = "{}"
        request_body = json.loads(dab_request_body)
        key = request_body['keyCode']

        validate_code = ValidateCode.UNCERTAIN
        prechecker_log = f"\n{key} is uncertain whether it is supported on this device. Ongoing...\n"

        if not EnforcementManager().get_supported_keys():
            self.logger.info("Fetching the list of supported input keys from the device.")
            dab_response = self.__execute_cmd(device_id, dab_precheck_topic, dab_precheck_body)
            keys = dab_response['keyCodes'] if dab_response else None
            EnforcementManager().add_supported_keys(keys)

        if not EnforcementManager().get_supported_keys():
            return validate_code, prechecker_log

        if EnforcementManager().is_key_supported(key):
            validate_code = ValidateCode.SUPPORT
            prechecker_log = f"\n{key} is supported on this device. Ongoing...\n"
        else:
            validate_code = ValidateCode.UNSUPPORT
            prechecker_log = f"\n{key} is NOT supported on this device. Ongoing...\n"

        return validate_code, prechecker_log

    def __precheck_logs_stop_collection(self, device_id, dab_request_body):
        dab_precheck_topic = "system/logs/start-collection"
        dab_precheck_body = "{}"

        self.logger.info("Start logs collection.")
        dab_response = self.__execute_cmd(device_id, dab_precheck_topic, dab_precheck_body)
        self.logger.info(f"Waiting for 10 sec after start log-collection")
        sleep(10)
        if dab_response:
            prechecker_log = f"\nlogs collection is started on this device. Ongoing...\n"
            validate_code = ValidateCode.SUPPORT
        else:
            prechecker_log = f"\nstart logs collection failed on this device.\n"
            validate_code = ValidateCode.UNSUPPORT

        return validate_code, prechecker_log

    def end_precheck(self, device_id, dab_request_topic, dab_request_body):
        match dab_request_topic:
            case 'device-telemetry/start' | 'device-telemetry/stop':
                self.__execute_cmd(device_id, 'device-telemetry/stop', '{}')
            case 'app-telemetry/start' | 'app-telemetry/stop':
                request_body = json.loads(dab_request_body)
                appId = request_body['appId']
                self.__execute_cmd(device_id, 'app-telemetry/stop', json.dumps({"appId": appId}, indent = 4))
            case 'content/open':
                self._last_opened_content_entry = None

    def clear_opened_content_entry(self):
        self._last_opened_content_entry = None

    def resolve_content_open_entry(self, device_id):
        """
        Resolve a live ContentEntry for positive content/open conformance testing:
          1) Reuse cached entries from earlier content/recommendations or content/search runs.
          2) If cache is empty, fetch live entries via content/recommendations, falling back
             to content/search ({"searchText": "home"}).
        Returns: (entry_dict | None, ValidateCode, log_message)
        """
        self._last_opened_content_entry = None
        em = EnforcementManager()
        entries = em.get_available_content_entries()
        source = "cached content entries"

        if not entries:
            fetch_plan = [
                ("content/recommendations", "{}"),
                ("content/search", json.dumps({"searchText": "home"})),
            ]
            saw_501 = 0
            attempted = 0
            for fetch_topic, fetch_body in fetch_plan:
                if em.get_supported_operations() and not em.is_operation_supported(fetch_topic):
                    saw_501 += 1
                    continue
                attempted += 1
                self.logger.info(f"[content/open precheck] Fetching available content via '{fetch_topic}'.")
                resp = self.__execute_cmd(device_id, fetch_topic, fetch_body)
                if not resp:
                    if self.dab_tester.dab_client.last_error_code() == 501:
                        saw_501 += 1
                    continue
                raw_entries = resp.get("entries") if isinstance(resp, dict) else None
                if isinstance(raw_entries, list) and raw_entries:
                    em.add_available_content_entries(raw_entries)
                    entries = em.get_available_content_entries()
                    if entries:
                        source = fetch_topic
                        break

            if not entries:
                if saw_501 >= len(fetch_plan) or (attempted == 0 and saw_501 > 0):
                    return (
                        None,
                        ValidateCode.UNSUPPORT,
                        "\ncontent/open precheck: content/recommendations and content/search are unsupported; "
                        "cannot discover a live entryId.\n",
                    )
                return (
                    None,
                    ValidateCode.UNCERTAIN,
                    "\ncontent/open precheck: no available content entries returned by content/recommendations "
                    "or content/search; cannot select a live entryId.\n",
                )

        # Prefer YouTube (if available in entries), then any installed app, else first valid entry.
        selected = None
        preferred_yt = "youtube"
        try:
            import config as dab_config
            preferred_yt = (dab_config.apps.get("youtube") or "YouTube").strip().lower()
        except Exception:
            pass
        for item in entries:
            if (item.get("appId") or "").strip().lower() == preferred_yt:
                selected = item
                break
        if selected is None:
            supported_apps = em.get_supported_applications() if hasattr(em, "get_supported_applications") else getattr(em, "supported_applications", set())
            supported_lower = {a.strip().lower() for a in supported_apps if isinstance(a, str)}
            if supported_lower:
                for item in entries:
                    if (item.get("appId") or "").strip().lower() in supported_lower:
                        selected = item
                        break
        if selected is None:
            for item in entries:
                if (item.get("appId") or "").strip():
                    selected = item
                    break
        if selected is None:
            selected = entries[0]

        self._last_opened_content_entry = selected
        precheck_log = (
            f"\n[content/open precheck] Selected live entry from {source}: "
            f"entryId={selected['entryId']!r}, appId={selected.get('appId')!r}, title={selected.get('title')!r}\n"
        )
        return selected, ValidateCode.SUPPORT, precheck_log

    def check(self, device_id, dab_request_topic, dab_request_body):
        """
        Checks if the request DAB operation is executed correctly on the target.

        Args:
            device_id: The device id
            dab_request_topic: the request dab topic
            dab_request_body: the request dab body

         Returns:
            validate_result:
                True if successful, False otherwise.
            checker_log:
                output message.
        """
        match dab_request_topic:
            case 'applications/launch' | 'applications/launch-with-content':
                return self.__check_application_state(device_id, dab_request_body)
            case 'applications/exit':
                return self.__check_application_state(device_id, dab_request_body, 'EXIT')
            case 'system/settings/set':
                return self.__check_system_settings_set(device_id, dab_request_body)
            case 'voice/set':
                return self.__check_voice_set(device_id, dab_request_body)
            case 'device-telemetry/start':
                return self.__check_device_telemetry_start(device_id, dab_request_body)
            case 'device-telemetry/stop':
                return self.__check_device_telemetry_stop(device_id, dab_request_body)
            case 'app-telemetry/start':
                return self.__check_app_telemetry_start(device_id, dab_request_body)
            case 'app-telemetry/stop':
                return self.__check_app_telemetry_stop(device_id, dab_request_body)
            case 'system/logs/stop-collection':
                return self.__check_logs_chunks(device_id, dab_request_body)
            case 'content/open':
                return self.__check_content_open(device_id, dab_request_body)
            case _:
                return True, ""

    def __check_content_open(self, device_id, dab_request_body):
        entry = self._last_opened_content_entry
        self._last_opened_content_entry = None
        if not isinstance(entry, dict):
            return True, ""
        # Guard against stale entry state on mismatched/negative requests.
        try:
            req_obj = json.loads(dab_request_body) if isinstance(dab_request_body, str) else (dab_request_body or {})
            req_eid = (req_obj.get("entryId") or "").strip() if isinstance(req_obj, dict) else ""
        except Exception:
            req_eid = ""
        if req_eid != (entry.get("entryId") or "").strip():
            return True, ""
        app_id = (entry.get("appId") or "").strip()
        if not app_id:
            return True, ""

        em = EnforcementManager()
        if em.get_supported_operations() and not em.is_operation_supported("applications/get-state"):
            return True, f"\ncontent/open post-check skipped: applications/get-state not supported on device.\n"

        dab_check_body = json.dumps({"appId": app_id})
        actual_state = "UNKNOWN"
        for attempt in range(2):
            dab_response = self.__execute_cmd(device_id, "applications/get-state", dab_check_body)
            if dab_response and "state" in dab_response:
                actual_state = dab_response["state"]
                if actual_state == "FOREGROUND":
                    return True, f"\ncontent/open post-check: application {app_id} State, Expected: FOREGROUND, Actual: {actual_state}\n"
                if attempt == 0:
                    sleep(1)
            else:
                err = self.dab_tester.dab_client.last_error_code()
                if err in (404, 501):
                    return True, (
                        f"\ncontent/open post-check note: applications/get-state returned {err} for appId '{app_id}'; "
                        f"skipping foreground state assertion.\n"
                    )
                if attempt == 0:
                    sleep(1)

        return False, f"\ncontent/open post-check FAILED: application {app_id} State, Expected: FOREGROUND, Actual: {actual_state}\n"

    def __check_application_state(self, device_id, dab_request_body, expected_state = 'FOREGROUND'):
        dab_check_topic = "applications/get-state"
        request_body = json.loads(dab_request_body)
        appId = request_body['appId']
        dab_check_body = json.dumps({"appId": appId}, indent = 4)

        if expected_state == 'EXIT':
            if 'background' in request_body:
                expected_state = 'BACKGROUND' if request_body['background'] == True else 'STOPPED'
            else:
                expected_state = 'STOPPED'

        validate_result = False
        actual_state = 'UNKNOWN'

        dab_response = self.__execute_cmd(device_id, dab_check_topic, dab_check_body)
        if dab_response and 'state' in dab_response:
            actual_state = dab_response['state']
            validate_result = True if actual_state == expected_state else False

        checker_log = f"\napplication {appId} State, Expected: {expected_state}, Actual: {actual_state}\n"
        return validate_result, checker_log

    def __check_system_settings_set(self, device_id, dab_request_body):
        """Verify via ``system/settings/get`` that the updated setting persisted."""
        dab_check_topic = "system/settings/get"
        dab_check_body = "{}"

        request_key, expected_value, parse_err = self.__parse_single_setting_request(dab_request_body)
        if parse_err is not None:
            return False, f"\nsystem settings set check failed: invalid request ({parse_err})\n"

        validate_result = False
        actual_value = 'UNKNOWN'

        dab_response = self.__execute_cmd(device_id, dab_check_topic, dab_check_body)
        if isinstance(dab_response, dict) and request_key in dab_response:
            actual_value = dab_response[request_key]
            validate_result = values_equal(actual_value, expected_value)

        checker_log = f"\nsystem settings set {request_key} Value, Expected: {expected_value}, Actual: {actual_value}\n"
        return validate_result, checker_log

    def __check_voice_set(self, device_id, dab_request_body):
        dab_check_topic = "voice/list"
        dab_check_body = "{}"
        request_body = json.loads(dab_request_body)
        (request_key, request_value), = request_body.items()

        validate_result = False
        actual_value = 'UNKNOWN'
        checker_log = f"\nvoice set {request_value['name']} Value, Expected: {request_value['enabled']}, Actual: {actual_value}\n"

        dab_response = self.__execute_cmd(device_id, dab_check_topic, dab_check_body)
        if not dab_response or 'voiceSystems' not in dab_response:
            EnforcementManager().set_supported_voice_assistants(None)
            return validate_result, checker_log

        EnforcementManager().set_supported_voice_assistants(dab_response['voiceSystems'])
        for voice_assistant in dab_response['voiceSystems']:
            if voice_assistant['name'] == request_value['name']:
                actual_value = voice_assistant['enabled']
                validate_result = True if voice_assistant['enabled'] == request_value['enabled'] else False

        checker_log = f"\nvoice set {request_value['name']} Value, Expected: {request_value['enabled']}, Actual: {actual_value}\n"
        return validate_result, checker_log

    def __check_device_telemetry_start(self, device_id, dab_request_body):
        validate_result = self.__check_telemetry_metrics(device_id)

        checker_log = f"\ndevice telemetry start, Expected: True, Actual: {validate_result}\n"
        self.logger.info("Stopping device telemetry after validation.")
        self.__execute_cmd(device_id, 'device-telemetry/stop', '{}')
        return validate_result, checker_log

    def __check_device_telemetry_stop(self, device_id, dab_request_body):
        validate_result = not self.__check_telemetry_metrics(device_id)
        checker_log = f"\ndevice telemetry stop, Expected: True, Actual: {validate_result}\n"
        return validate_result, checker_log

    def __check_app_telemetry_start(self, device_id, dab_request_body):
        request_body = json.loads(dab_request_body)
        appId = request_body['appId']

        validate_result = self.__check_telemetry_metrics(device_id, appId)
        checker_log = f"\napp {appId} telemetry start, Expected: True, Actual: {validate_result}\n"
        self.logger.info(f"Stopping telemetry for app '{appId}' after validation.")
        self.__execute_cmd(device_id, 'app-telemetry/stop', json.dumps({"appId": appId}, indent = 4))
        return validate_result, checker_log

    def __check_app_telemetry_stop(self, device_id, dab_request_body):
        request_body = json.loads(dab_request_body)
        appId = request_body['appId']
        validate_result = not self.__check_telemetry_metrics(device_id, appId)
        checker_log = f"\napp {appId} telemetry stop, Expected: True, Actual: {validate_result}\n"
        return validate_result, checker_log

    def __check_telemetry_metrics(self, device_id, appId = None):
        if appId:
            dab_check_topic = "app-telemetry/metrics/" + appId
            metrics_log = f"app {appId} telemetry metrics"
        else:
            dab_check_topic = "device-telemetry/metrics"
            metrics_log = f"device telemetry metrics"

        self.logger.info(f"Starting {metrics_log} check by subscribing to '{dab_check_topic}'.")
        self.dab_tester.dab_client.subscribe_metrics(device_id, dab_check_topic)
        validate_result = self.dab_tester.dab_client.last_metrics_state()
        self.logger.info(f"Stopping {metrics_log} check by unsubscribing from '{dab_check_topic}'.")
        self.dab_tester.dab_client.unsubscribe_metrics(device_id, dab_check_topic)

        return validate_result

    def __check_logs_chunks(self, device_id, dab_request_body):
        logs = []
        try:
            validate_state = EnforcementManager().verify_logs_chunk(self.dab_tester, logs)
            if validate_state == False:
                "\n".join(logs)
                return validate_state, logs
            return EnforcementManager().verify_logs_structure(logs), "\n".join(logs)
        finally:
            EnforcementManager().delete_logs_collection_files()
