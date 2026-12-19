from singleton_decorator import singleton
from typing import List, Dict
from enum import Enum
import base64
import tarfile
import json
import os
import shutil
import time
from util.settings_resolver import (
    extract_settings_map,
    is_setting_descriptor_supported,
    is_value_supported,
)

class Resolution:
    width: int
    height: int
    frequency: int

class Settings:
    status: int
    language: List[str]
    outputResolution: List[Resolution]
    memc: bool
    cec: bool
    lowLatencyMode: bool
    matchContentFrameRate: List[str]
    hdrOutputMode: List[str]
    pictureMode: List[str]
    audioOutputMode: List[str]
    audioOutputSource: List[str]
    videoInputSource: List[str]
    audioVolume: bool
    mute: bool
    textToSpeech: bool

class ValidateCode(Enum):
    SUPPORT = 0
    UNSUPPORT = 1
    UNCERTAIN = 2

LOGS_COLLECTION_CATEGORIES = {"system", "application", "crash"}
LOGS_COLLECTION_FOLDER = "logs"
LOGS_COLLECTION_PACKAGE = f"{LOGS_COLLECTION_FOLDER}.tar.gz"

@singleton
class EnforcementManager:
    def __init__(self):
        self.supported_operations = set()
        self.supported_keys = set()
        self.supported_voice_assistants = set()
        self.supported_settings = None
        self.has_checked_settings = False
        self.supported_applications = set()
        self.available_content_entries = []

    def add_supported_operation(self, operation):
        self.supported_operations.add(operation)

    def is_operation_supported(self, operation):
        return not self.supported_operations or operation in self.supported_operations

    def add_supported_operations(self, operations):
        normalized = set()

        for op in operations if isinstance(operations, (list, set, tuple)) else ():
            if isinstance(op, str):
                op = op.strip()
                if op:
                    normalized.add(op)
            elif isinstance(op, dict):
                name = (
                    op.get("operation")
                    or op.get("name")
                    or op.get("topic")
                    or op.get("path")
                )
                if isinstance(name, str) and name.strip():
                    normalized.add(name.strip())

        self.supported_operations = normalized

    def get_supported_operations(self):
        return self.supported_operations
    
    def add_supported_key(self, key):
        self.supported_keys.add(key)

    def is_key_supported(self, key):
        return not self.supported_keys or key in self.supported_keys

    def add_supported_keys(self, keys):
        self.supported_keys = keys

    def get_supported_keys(self):
        return self.supported_keys
    
    def get_supported_voice_assistants(self, voice_assistant = None):
        if not voice_assistant:
            return self.supported_voice_assistants

        for voice_system in self.supported_voice_assistants:
            if voice_assistant == voice_system["name"]:
                return voice_system
        return None

    def set_supported_voice_assistants(self, voice_assistants):
        self.supported_voice_assistants = voice_assistants

    def get_voice_assistant(self, voice_assistant):
        return "AmazonAlexa" if len(self.supported_voice_assistants) == 0 else self.supported_voice_assistants[0]

    def check_supported_settings(self):
        return self.has_checked_settings

    def set_supported_settings(self, settings):
        self.supported_settings = settings
        self.has_checked_settings = True

    def get_supported_settings(self):
        return self.supported_settings

    def is_setting_supported(self, setting, value = None):
        """
        Checks if a setting (and optionally a specific value) is supported by the target.

        Args:
            setting: The name of the setting.
            value: Optional value to verify against the advertised descriptor.

        Returns:
            ValidateCode.SUPPORT, target supports the setting.
            ValidateCode.UNSUPPORT, target doesn't support the setting.
            ValidateCode.UNCERTAIN, uncertain whether the target support the setting.
        """
        raw = self.supported_settings
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                return ValidateCode.UNCERTAIN

        if not isinstance(raw, dict) or not raw:
            return ValidateCode.UNCERTAIN

        if "status" in raw and raw.get("status") != 200:
            return ValidateCode.UNCERTAIN

        settings_map = extract_settings_map(raw)
        if not settings_map and raw.get("status") != 200:
            return ValidateCode.UNCERTAIN

        supported, _ = is_setting_descriptor_supported(settings_map, setting)
        if not supported:
            return ValidateCode.UNSUPPORT

        if value is not None:
            return ValidateCode.SUPPORT if is_value_supported(settings_map, setting, value) else ValidateCode.UNSUPPORT

        return ValidateCode.SUPPORT

    def add_supported_application(self, application):
        self.supported_applications.add(application)

    def is_application_supported(self, application):
        return not self.supported_applications or application in self.supported_applications

    def add_available_content_entries(self, entries):
        if not isinstance(entries, list):
            return
        seen = {
            e.get("entryId").strip()
            for e in self.available_content_entries
            if isinstance(e, dict) and isinstance(e.get("entryId"), str) and e.get("entryId").strip()
        }
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            eid = entry.get("entryId")
            if not isinstance(eid, str):
                continue
            normalized_eid = eid.strip()
            if normalized_eid and normalized_eid not in seen:
                seen.add(normalized_eid)
                app_id = entry.get("appId")
                title = entry.get("title")
                categories = entry.get("categories")
                self.available_content_entries.append({
                    "entryId": normalized_eid,
                    "appId": app_id.strip() if isinstance(app_id, str) else "",
                    "title": title.strip() if isinstance(title, str) else "",
                    "categories": categories if isinstance(categories, list) else [],
                })

    def get_available_content_entries(self):
        return list(self.available_content_entries)

    def clear_available_content_entries(self):
        self.available_content_entries = []

    def verify_logs_chunk(self, tester, logs):
        previous_remainingChunks = -1
        all_logArchives = bytearray()
        validate_state = True

        startTime = time.time()
        while True:
            chunkData = tester.dab_client.get_response_chunk()
            currentTime = time.time()
            if not chunkData:
                if currentTime - startTime > 90:
                    validate_state = False
                    print(f"More than 90s without receiving logs chunk. Timeout!")
                    logs.append(f"[FAILED] More than 90s without receiving logs chunk. Timeout!.")
                    break
                else:
                    continue

            startTime = currentTime
            remainingChunks = chunkData["remainingChunks"]
            if previous_remainingChunks != -1 and remainingChunks != previous_remainingChunks - 1:
                validate_state = False
                print(f"Lost the logs chunk with 'remainingChunks':{previous_remainingChunks - 1}.")
                logs.append(f"[FAILED] Lost the logs chunk with 'remainingChunks':{previous_remainingChunks - 1}.")
                break
            if remainingChunks != previous_remainingChunks:
                print(chunkData)
                all_logArchives.extend(base64.b64decode(chunkData["logArchive"]))
                logs.append(json.dumps(chunkData))
                previous_remainingChunks = remainingChunks
                if remainingChunks == 0:
                    validate_state = True
                    break

        if validate_state == True:
            try:
                with open(LOGS_COLLECTION_PACKAGE, 'wb') as f:
                    f.write(all_logArchives)
                    print(f"Received all log chunks, and combined into log.tar.gz file.")
                    logs.append(f"Received all log chunks, and combined into log.tar.gz file.")
            except Exception as e:
                validate_state = False
                print(f"[Error] Combine chunks failed: {str(e)}")
                logs.append(f"[FAILED] Combine chunks failed: {str(e)}")

        return validate_state

    def verify_logs_structure(self, logs):
        logs_structure = set()
        try:
            with tarfile.open(LOGS_COLLECTION_PACKAGE, 'r:gz') as tar:
                tar.extractall(LOGS_COLLECTION_FOLDER)
        except Exception as e:
            print(f"[Error] Uncompress {LOGS_COLLECTION_PACKAGE}: {str(e)}")
            logs.append(f"[FAILED] Verify {LOGS_COLLECTION_PACKAGE} failed: {str(e)}")
            return False

        entries = os.listdir(LOGS_COLLECTION_FOLDER)
        for entry in entries:
            full_path = os.path.join(LOGS_COLLECTION_FOLDER, entry)
            if os.path.isdir(full_path):
                logs_structure.add(entry)

        if logs_structure == LOGS_COLLECTION_CATEGORIES:
            logs.append(f"The logs structure follow DAB requirement, include folder {LOGS_COLLECTION_CATEGORIES}")
            validate_state = True
        else:
            validate_state = False
            print(f"The logs structure doesn't follows DAB requirement.")
            logs.append(f"[FAILED] The logs structure doesn't follows DAB requirement.")

        return validate_state

    def delete_logs_collection_files(self):
        if os.path.exists(LOGS_COLLECTION_FOLDER):
            try:
                shutil.rmtree(LOGS_COLLECTION_FOLDER)
                print(f"Delete logs collection folder '{LOGS_COLLECTION_FOLDER}'.")
            except Exception as e:
                print(f"{str(e)}. Please delete logs collection folder {LOGS_COLLECTION_FOLDER} manually.")

        if os.path.exists(LOGS_COLLECTION_PACKAGE):
            try:
                os.remove(LOGS_COLLECTION_PACKAGE)
                print(f"Delete logs collection package '{LOGS_COLLECTION_PACKAGE}'.")
            except Exception as e:
                print(f"{str(e)}, Please delete logs collection package '{LOGS_COLLECTION_PACKAGE}' manually.")
