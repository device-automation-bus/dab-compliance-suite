import json
import re
import zoneinfo
from jsonschema import validate, ValidationError
import jsons
from packaging.version import Version, InvalidVersion
from logger import LOGGER
from util.settings_resolver import is_number

# DabRequest
dab_request_schema = {
    "type": "object",
    "properties": {},
    "required": []
}

# DabResponse
dab_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"}
    },
    "required": ["status"]
}

# Operation: operations/list
# OperationsListRequest
operations_list_request_schema = dab_request_schema

# ListSupportedOperationResponse
list_supported_operation_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"},
        "operations": {
            "type": "array",
            "items": {"type": "string"}
        }
    },
    "required": ["status", "operations"]
}

# Operation: applications/list
# ApplicationListRequest
application_list_request_schema = dab_request_schema

# Application
application_schema = {
    "type": "object",
    "properties": {
        "appId": {"type": "string"},
        "friendlyName": {"type": "string"},
        "version": {"type": "string"}
    },
    "required": ["appId"]
}

# ListApplicationsResponse
list_applications_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"},
        "applications": {
            "type": "array",
            "items": application_schema
        }
    },
    "required": ["status", "applications"]
}

# Operation: applications/launch
# LaunchApplicationRequest
launch_application_request_schema = {
    "type": "object",
    "properties": {
        "appId": {"type": "string"},
        "parameters": {
            "type": "array",
            "items": {"type": "string"}
        }
    },
    "required": ["appId"]
}

# LaunchApplicationResponse
launch_application_response_schema = dab_response_schema

# Operation: applications/launch_with_content
# LaunchApplicationWithContentRequest
launch_application_with_content_request_schema = {
    "type": "object",
    "properties": {
        "appId": {"type": "string"},
        "contentId": {"type": "string"},
        "parameters": {
            "type": "array",
            "items": {"type": "string"}
        }
    },
    "required": ["appId", "contentId"]
}

# LaunchApplicationWithContentResponse
launch_application_with_content_response_schema = dab_response_schema

# Operation: applications/get_state
# GetApplicationStateRequest
get_application_state_request_schema = {
    "type": "object",
    "properties": {
        "appId": {"type": "string"}
    },
    "required": ["appId"]
}

# GetApplicationStateResponse
get_application_state_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"},
        "state": {"type": "string"}
    },
    "required": ["status", "state"]
}

# Operation: applications/exit
# ExitApplicationRequest
exit_application_request_schema = {
    "type": "object",
    "properties": {
        "appId": {"type": "string"},
        "force": {"type": "boolean"}
    },
    "required": ["appId"]
}

# ExitApplicationResponse
exit_application_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"},
        "state": {"type": "string"}
    },
    "required": ["status", "state"]
}
# InstallApplicationRequest
install_application_request_schema = {
    "type": "object",
    "properties": {
        "appId": {"type": "string"},
        "force": {"type": "boolean"}
    },
    "required": ["appId"]
}
# InstallApplicationResponse
install_application_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"},
        "message": {"type": "string"},
        "details": {"type": "object"},
    },
    "required": ["status"],
}

# UninstallApplicationRequest
uninstall_application_request_schema = {
    "type": "object",
    "properties": {
        "appId": {"type": "string"},
        "force": {"type": "boolean"}
    },
    "required": ["appId"]
}
# UnnstallApplicationResponse
uninstall_application_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"},
        "message": {"type": "string"},
        "details": {"type": "object"},
    },
    "required": ["status"],
}
# Clear_dataApplicationRequest
clear_data_application_request_schema = {
    "type": "object",
    "properties": {
        "appId": {"type": "string"},
        "force": {"type": "boolean"}
    },
    "required": ["appId"]
}
# clear_dataApplicationResponse
clear_data_application_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"},
        "message": {"type": "string"},
        "details": {"type": "object"},
    },
    "required": ["status"],
}
# InstallFromAppstoreApplicationRequest
install_from_appstore_application_request_schema = {
    "type": "object",
    "properties": {
        "appId": {"type": "string"},
        "force": {"type": "boolean"}
    },
    "required": ["appId"]
}
# InstallFromAppstoreApplicationResponse
install_from_appstore_application_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"},
        "message": {"type": "string"},
        "details": {"type": "object"},
    },
    "required": ["status"],
}

# Operation: device/info
# DeviceInfoRequest
device_info_request_schema = dab_request_schema

# NetworkInterfaceType and DisplayType
# These are enums and can be represented as strings in a JSON schema.

# NetworkInterface
network_interface_schema = {
    "type": "object",
    "properties": {
        "connected": {"type": "boolean"},
        "macAddress": {"type": "string"},
        "ipAddress": {"type": ["string", "null"]},
        "dns": {
            "type": ["array", "null"],
            "items": {"type": "string"}
        },
        "type": {"type": "string"}
    },
    "required": ["connected", "macAddress", "type"]
}

# DeviceInformation
device_information_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
        "manufacturer": {"type": "string"},
        "model": {"type": "string"},
        "serialNumber": {"type": "string"},
        "chipset": {"type": "string"},
        "firmwareVersion": {"type": "string"},
        "firmwareBuild": {"type": "string"},
        "networkInterfaces": {
            "type": "array",
            "items": network_interface_schema
        },
        "displayType": {"type": "string"},
        "screenWidthPixels": {"type": "integer"},
        "screenHeightPixels": {"type": "integer"},
        "uptimeSince": {"type": ["string", "integer"]},
        "deviceId": {"type": "string"}
    },
    "required": ["status", "manufacturer", "model", "serialNumber", "chipset", 
                 "firmwareVersion", "firmwareBuild", "networkInterfaces", "displayType", 
                 "screenWidthPixels", "screenHeightPixels", "uptimeSince", "deviceId"]
}

# Operation: system/restart
# RestartRequest and RestartResponse
restart_request_schema = dab_request_schema
restart_response_schema = dab_response_schema

# Operation: system/settings/list
# SettingsListRequest
settings_list_request_schema = dab_request_schema

# OutputResolution
output_resolution_schema = {
    "type": "object",
    "properties": {
        "width": {"type": "integer", "exclusiveMinimum": 0},
        "height": {"type": "integer", "exclusiveMinimum": 0},
        "frequency": {"type": "number", "exclusiveMinimum": 0}
    },
    "required": ["width", "height", "frequency"],
    "additionalProperties": False
}

# DAB 2.0 / 2.1 System Settings Enums
MATCH_CONTENT_FRAME_RATE_VALUES = ["EnabledAlways", "EnabledSeamlessOnly", "Disabled"]
HDR_OUTPUT_MODE_VALUES = ["AlwaysHdr", "HdrOnPlayback", "DisableHdr"]
PICTURE_MODE_VALUES = ["Standard", "Dynamic", "Movie", "Sports", "FilmMaker", "Game", "Auto"]
AUDIO_OUTPUT_MODE_VALUES = ["Stereo", "MultichannelPcm", "PassThrough", "Auto"]
AUDIO_OUTPUT_SOURCE_VALUES = [
    "NativeSpeaker", "Arc", "EArc", "Optical", "Aux", "WirelessSpeakers", "Auto", "HDMI"
]
VIDEO_INPUT_SOURCE_VALUES = [
    "Tuner", "HDMI1", "HDMI2", "HDMI3", "HDMI4", "Composite", "Component", "USB", "Home", "Cast"
]

KNOWN_SYSTEM_SETTINGS_20 = (
    "language", "outputResolution", "memc", "cec", "lowLatencyMode",
    "matchContentFrameRate", "hdrOutputMode", "pictureMode", "audioOutputMode",
    "audioOutputSource", "videoInputSource", "audioVolume", "mute", "textToSpeech",
)

KNOWN_SYSTEM_SETTINGS_21 = KNOWN_SYSTEM_SETTINGS_20 + (
    "brightness", "contrast", "timeZone", "screenSaver",
    "screenSaverTimeout", "personalizedAds", "highContrastText",
    "identifierForAdvertising",
)

_numeric_range_schema = {
    "type": "object",
    "properties": {"min": {"type": "number"}, "max": {"type": "number"}},
    "required": ["min", "max"],
    "additionalProperties": False,
}

_screensaver_timeout_list_schema = {
    "type": "object",
    "properties": {
        "min": {"type": "number", "minimum": 0},
        "max": {"type": "number", "minimum": 0},
        "values": {
            "type": "array",
            "items": {"type": "number", "minimum": 0},
            "minItems": 1,
        },
    },
    "required": ["min", "max"],
    "additionalProperties": False,
}

_list_system_settings_properties_20 = {
    "status": {"type": "integer"},
    "error": {"type": ["string", "null"]},
    "language": {"type": "array", "items": {"type": "string", "minLength": 1}},
    "outputResolution": {"type": "array", "items": output_resolution_schema},
    "memc": {"type": "boolean"},
    "cec": {"type": "boolean"},
    "lowLatencyMode": {"type": "boolean"},
    "matchContentFrameRate": {"type": "array", "items": {"type": "string", "enum": MATCH_CONTENT_FRAME_RATE_VALUES}},
    "hdrOutputMode": {"type": "array", "items": {"type": "string", "enum": HDR_OUTPUT_MODE_VALUES}},
    "pictureMode": {"type": "array", "items": {"type": "string", "enum": PICTURE_MODE_VALUES}},
    "audioOutputMode": {"type": "array", "items": {"type": "string", "enum": AUDIO_OUTPUT_MODE_VALUES}},
    "audioOutputSource": {"type": "array", "items": {"type": "string", "enum": AUDIO_OUTPUT_SOURCE_VALUES}},
    "videoInputSource": {"type": "array", "items": {"type": "string", "enum": VIDEO_INPUT_SOURCE_VALUES}},
    "audioVolume": _numeric_range_schema,
    "mute": {"type": "boolean"},
    "textToSpeech": {"type": "boolean"},
}

_list_system_settings_properties_21 = {
    **_list_system_settings_properties_20,
    "brightness": _numeric_range_schema,
    "contrast": _numeric_range_schema,
    "timeZone": {"type": "array", "items": {"type": "string", "minLength": 1}},
    "screenSaver": {"type": "boolean"},
    # Deprecated in DAB 2.1 (PR #9); retained as optional for backward compatibility.
    "screenSaverMinTimeout": {"type": "number", "minimum": 0},
    "screenSaverTimeout": _screensaver_timeout_list_schema,
    "personalizedAds": {"type": "boolean"},
    "highContrastText": {"type": "boolean"},
    "identifierForAdvertising": {"type": "boolean"},
}


def _build_settings_list_schema(properties, allow_additional=True):
    """Build a JSON Schema for ``system/settings/list`` responses.

    Unsupported optional settings may be omitted on status 200 per DAB spec.
    """
    then_branch = {"properties": properties}
    schema_obj = {
        "type": "object",
        "properties": {"status": {"type": "integer"}},
        "required": ["status"],
        "if": {"properties": {"status": {"const": 200}}},
        "then": then_branch,
        "else": {
            "properties": {"error": {"type": ["string", "null"]}},
            "required": ["error"],
        },
    }
    if not allow_additional:
        then_branch["additionalProperties"] = False
        schema_obj["unevaluatedProperties"] = False
    return schema_obj


# ListSystemSettings
list_system_settings_schema = {
    "type": "object",
    "properties": _list_system_settings_properties_20,
}

list_system_settings_schema_20 = _build_settings_list_schema(
    _list_system_settings_properties_20, allow_additional=True
)

list_system_settings_schema_21 = _build_settings_list_schema(
    _list_system_settings_properties_21, allow_additional=False
)

system_settings_schema = {
    "status": {"type": "integer"},
    "language": {"type": "string", "minLength": 1},
    "outputResolution": output_resolution_schema,
    "memc": {"type": "boolean"},
    "cec": {"type": "boolean"},
    "lowLatencyMode": {"type": "boolean"},
    "matchContentFrameRate": {"type": "string", "enum": MATCH_CONTENT_FRAME_RATE_VALUES},
    "hdrOutputMode": {"type": "string", "enum": HDR_OUTPUT_MODE_VALUES},
    "pictureMode": {"type": "string", "enum": PICTURE_MODE_VALUES},
    "audioOutputMode": {"type": "string", "enum": AUDIO_OUTPUT_MODE_VALUES},
    "audioOutputSource": {"type": "string", "enum": AUDIO_OUTPUT_SOURCE_VALUES},
    "videoInputSource": {"type": "string", "enum": VIDEO_INPUT_SOURCE_VALUES},
    "audioVolume": {"type": "number"},
    "mute": {"type": "boolean"},
    "textToSpeech": {"type": "boolean"},
    "brightness": {"type": "number"},
    "contrast": {"type": "number"},
    "timeZone": {"type": "string", "minLength": 1},
    "screenSaver": {"type": "boolean"},
    "screenSaverTimeout": {"type": "number", "minimum": 0},
    "personalizedAds": {"type": "boolean"},
    "highContrastText": {"type": "boolean"},
    "identifierForAdvertising": {"type": "string"},
}

# Lightweight BCP 47 / RFC 5646 tag syntax check: primary language + 2..8 char
# subtags and non-dangling singleton extensions, plus grandfathered/private i-/x- tags.
_RFC5646_RE = re.compile(
    r"^(?:[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*(?:-[A-Za-z](?:-[A-Za-z0-9]{2,8})+)*|[ix](?:-[A-Za-z0-9]{1,8})+)\Z"
)
_IANA_TZ_FALLBACK_RE = re.compile(
    r"^(?:UTC|GMT0?|CET|EST|MST|HST|EET|MET|WET|EST5EDT|CST6CDT|MST7MDT|PST8PDT"
    r"|Etc/[A-Za-z0-9_+-]+|[A-Za-z_]+(?:/[A-Za-z0-9_+-]+){1,2})\Z"
)
_AVAILABLE_TIMEZONES = None
_TZ_FALLBACK_WARNED = False


def _reject_non_finite_constant(token):
    """Reject RFC 8259-invalid ``NaN``/``Infinity`` tokens during strict JSON parsing."""
    raise ValidationError(f"Non-standard JSON numeric constant {token!r} is not allowed.")


def _loads_strict_json(response):
    """Parse JSON strictly, rejecting ``NaN``, ``Infinity``, and ``-Infinity``."""
    if isinstance(response, str):
        return json.loads(response, parse_constant=_reject_non_finite_constant)
    return response


def _get_available_timezones():
    """Return cached IANA timezone names from stdlib ``zoneinfo`` (backed by ``tzdata``)."""
    global _AVAILABLE_TIMEZONES
    if _AVAILABLE_TIMEZONES is None:
        try:
            _AVAILABLE_TIMEZONES = frozenset(zoneinfo.available_timezones())
        except Exception:
            _AVAILABLE_TIMEZONES = frozenset()
    return _AVAILABLE_TIMEZONES


def _validate_language_tag(tag, field_name="language"):
    """Raise ValidationError if ``tag`` fails lightweight RFC 5646 syntax validation."""
    if not isinstance(tag, str) or not _RFC5646_RE.match(tag):
        raise ValidationError(
            f"Invalid RFC 5646 language tag {tag!r} in '{field_name}'."
        )


def _validate_timezone(tz, field_name="timeZone"):
    """Raise ValidationError if ``tz`` is not a valid IANA time zone identifier."""
    global _TZ_FALLBACK_WARNED
    if not isinstance(tz, str) or not tz:
        raise ValidationError(f"Invalid IANA timeZone {tz!r} in '{field_name}'.")
    available = _get_available_timezones()
    if available:
        if tz not in available:
            raise ValidationError(f"Unknown IANA timeZone {tz!r} in '{field_name}'.")
    else:
        if not _TZ_FALLBACK_WARNED:
            _TZ_FALLBACK_WARNED = True
            LOGGER.warn(
                "zoneinfo has no IANA timezone database on this host; falling back to regex validation. "
                "Install 'tzdata' (from requirements.txt) for exact IANA timezone validation."
            )
        if not _IANA_TZ_FALLBACK_RE.match(tz):
            raise ValidationError(f"Invalid IANA timeZone format {tz!r} in '{field_name}'.")


def _validate_output_resolution(res, field_name="outputResolution"):
    """Validate finite positive ``width``, ``height``, and ``frequency`` on a resolution dict."""
    if not isinstance(res, dict):
        raise ValidationError(f"'{field_name}' entries must be objects.")
    for dim in ("width", "height"):
        val = res.get(dim)
        if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
            raise ValidationError(f"'{field_name}.{dim}' must be a positive integer (got {val!r}).")
    freq = res.get("frequency")
    if not is_number(freq) or freq <= 0:
        raise ValidationError(f"'{field_name}.frequency' must be a positive finite number (got {freq!r}).")


def is_dab_20(dab_version):
    """Return True when ``dab_version`` is strictly older than DAB 2.1."""
    try:
        return Version(str(dab_version)) < Version("2.1")
    except InvalidVersion:
        return str(dab_version).startswith("2.0")


def validate_list_system_settings_semantics(data, dab_version=None):
    """Validate DAB 2.0/2.1 semantic constraints on ``system/settings/list``.

    Checks finite numeric bounds (``min <= max``), positive finite
    ``outputResolution`` fields, PR #9 ``screenSaverTimeout`` fixed-option
    ordering and boundary equality, consistency between deprecated
    ``screenSaverMinTimeout`` and ``screenSaverTimeout.min``, RFC 5646 language
    tags, and IANA time zones.

    Args:
        data: Parsed ``system/settings/list`` JSON response dictionary.
        dab_version: Optional DAB version string; when strictly ``< 2.1``,
            only DAB 2.0 semantic constraints are enforced.

    Raises:
        jsonschema.ValidationError: If any semantic invariant is violated.
    """
    if not isinstance(data, dict) or data.get("status") != 200:
        return

    dab_20_only = dab_version is not None and is_dab_20(dab_version)

    if "outputResolution" in data and isinstance(data["outputResolution"], list):
        for entry in data["outputResolution"]:
            _validate_output_resolution(entry, "outputResolution")

    range_keys = ("audioVolume",) if dab_20_only else ("audioVolume", "brightness", "contrast", "screenSaverTimeout")
    for key in range_keys:
        if key in data:
            desc = data[key]
            if not isinstance(desc, dict):
                raise ValidationError(f"'{key}' must be an object with 'min' and 'max'.")
            mn, mx = desc.get("min"), desc.get("max")
            if not (is_number(mn) and is_number(mx)):
                raise ValidationError(f"'{key}' must have finite numeric 'min' and 'max'.")
            if mn > mx:
                raise ValidationError(f"'{key}' has invalid range: min ({mn}) > max ({mx}).")

    if "language" in data and isinstance(data["language"], list):
        for tag in data["language"]:
            _validate_language_tag(tag, "language")

    if dab_20_only:
        return

    if "screenSaverTimeout" in data:
        sst = data["screenSaverTimeout"]
        if sst["min"] < 0 or sst["max"] < 0:
            raise ValidationError("'screenSaverTimeout' min and max must be non-negative.")
        if "values" in sst:
            vals = sst["values"]
            if not isinstance(vals, list) or not vals or not all(is_number(v) and v >= 0 for v in vals):
                raise ValidationError("'screenSaverTimeout.values' must be a non-empty array of non-negative finite numbers.")
            for i in range(len(vals) - 1):
                if vals[i] >= vals[i + 1]:
                    raise ValidationError(
                        f"'screenSaverTimeout.values' must be sorted strictly ascending: {vals!r}."
                    )
            if vals[0] != sst["min"]:
                raise ValidationError(
                    f"'screenSaverTimeout.min' ({sst['min']}) must equal first entry of 'values' ({vals[0]})."
                )
            if vals[-1] != sst["max"]:
                raise ValidationError(
                    f"'screenSaverTimeout.max' ({sst['max']}) must equal last entry of 'values' ({vals[-1]})."
                )

    if "screenSaverMinTimeout" in data:
        min_timeout = data["screenSaverMinTimeout"]
        if not is_number(min_timeout) or min_timeout < 0:
            raise ValidationError("'screenSaverMinTimeout' must be a non-negative finite number.")

    if "screenSaverMinTimeout" in data and "screenSaverTimeout" in data:
        min_timeout = data["screenSaverMinTimeout"]
        sst_min = data["screenSaverTimeout"]["min"]
        if min_timeout != sst_min:
            raise ValidationError(
                f"Deprecated 'screenSaverMinTimeout' ({min_timeout}) must equal 'screenSaverTimeout.min' ({sst_min})."
            )

    if "timeZone" in data and isinstance(data["timeZone"], list):
        for tz in data["timeZone"]:
            _validate_timezone(tz, "timeZone")


def validate_system_settings_semantics(data):
    """Validate semantic constraints on ``system/settings/get`` and ``set`` responses.

    Args:
        data: Parsed response dictionary.

    Raises:
        jsonschema.ValidationError: If language, timeZone, outputResolution, or
            numeric fields are invalid.
    """
    if not isinstance(data, dict) or data.get("status") != 200:
        return
    if "outputResolution" in data:
        _validate_output_resolution(data["outputResolution"], "outputResolution")
    for key in ("audioVolume", "brightness", "contrast", "screenSaverTimeout"):
        if key in data and not is_number(data[key]):
            raise ValidationError(f"'{key}' must be a finite number.")
    if "screenSaverTimeout" in data and data["screenSaverTimeout"] < 0:
        raise ValidationError("'screenSaverTimeout' must be non-negative.")
    if "language" in data:
        _validate_language_tag(data["language"], "language")
    if "timeZone" in data:
        _validate_timezone(data["timeZone"], "timeZone")

# Operation: system/settings/get
# GetSystemSettingsResponse
get_system_settings_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"}
    },
    "required": ["status"],

    "if": {
        "properties": {
            "status": { "const": 200 }
        }
    },
    "then": {
        "properties": system_settings_schema,
        "additionalProperties": False
    },
    "else": {
        "properties": {
            "error": {"type": ["string", "null"]}
        },
        "required": ["error"]
    },

    "unevaluatedProperties": False
}

# SetSystemSettingsResponse
set_system_settings_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"}
    },
    "required": ["status"],

    "if": {
        "properties": {
            "status": { "const": 200 }
        }
    },
    "then": {
        "properties": system_settings_schema,
        "additionalProperties": False
    },
    "else": {
        "properties": {
            "error": {"type": ["string", "null"]}
        },
        "required": ["error"]
    },

    "unevaluatedProperties": False
}

# Operation: input/key/list
# KeyList
key_list_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
        "keyCodes": {
            "type": "array",
            "items": {"type": "string"}
        },
    },
    "required": ["status", "keyCodes"]
}

# Operation: input/key_press
# KeyPressRequest and LongKeyPressRequest
key_press_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "keyCode": {"type": "string"},
    },
    "required": ["id", "keyCode"]
}

# Operation: input/long_key_press
# LongKeyPressRequest
long_key_press_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "keyCode": {"type": "string"},
        "durationMs": {"type": "integer"},
    },
    "required": ["id", "keyCode", "durationMs"]
}

# KeyPressResponse
key_press_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
    },
    "required": ["status"]
}

# Operation: output/image
# OutputImageRequest and OutputImageResponse
output_image_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "outputLocation": {"type": "string"},
    },
    "required": ["id", "outputLocation"]
}

output_image_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
        "outputImage": {"type": "string"},
    },
    "required": ["status", "outputImage"]
}

# Operation: device_telemetry/start
# StartDeviceTelemetryRequest and StartDeviceTelemetryResponse
start_device_telemetry_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "duration": {"type": "number"},
    },
    "required": ["id", "duration"]
}

start_device_telemetry_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
        "duration": {"type": "number"},
    },
    "required": ["status", "duration"]
}

# Operation: device_telemetry/stop
# StopDeviceTelemetryRequest and StopDeviceTelemetryResponse
stop_device_telemetry_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
    },
    "required": ["id"]
}

stop_device_telemetry_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
    },
    "required": ["status"]
}

# Operation: app_telemetry/start
# StartApplicationTelemetryRequest and StartApplicationTelemetryResponse
start_app_telemetry_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "appId": {"type": "string"},
        "duration": {"type": "number"},
    },
    "required": ["id", "appId", "duration"]
}

start_app_telemetry_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
        "duration": {"type": "number"},
    },
    "required": ["status", "duration"]
}

# Operation: app_telemetry/stop
# StopApplicationTelemetryRequest and StopApplicationTelemetryResponse
stop_app_telemetry_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "appId": {"type": "string"},
    },
    "required": ["id", "appId"]
}

stop_app_telemetry_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
    },
    "required": ["status"]
}

# Operation: health_check/get
# HealthCheckRequest and HealthCheckResponse
health_check_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
    },
    "required": ["id"]
}

health_check_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
        "healthy": {"type": "boolean"},
        "message": {"type": ["string", "null"]},
    },
    "required": ["status", "healthy"]
}

# Operation: voice/list
# VoiceListRequest and ListVoiceResponse
voice_list_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
    },
    "required": ["id"]
}

list_voice_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
        "voiceSystems": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "enabled": {"type": "boolean"},
                },
                "required": ["name", "enabled"]
            }
        },
    },
    "required": ["status", "voiceSystems"]
}

# Operation: voice/set
# SetVoiceSystemRequest and SetVoiceSystemResponse
set_voice_system_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "voiceSystem": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "enabled": {"type": "boolean"},
            },
            "required": ["name", "enabled"]
        },
    },
    "required": ["id", "voiceSystem"]
}

set_voice_system_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
        "voiceSystem": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "enabled": {"type": "boolean"},
            },
            "required": ["name", "enabled"]
        },
    },
    "required": ["status", "voiceSystem"]
}

# Operation: voice/send_audio
# SendAudioRequest and VoiceRequestResponse
send_audio_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "fileLocation": {"type": "string"},
        "voiceSystem": {"type": ["string", "null"]},
    },
    "required": ["id", "fileLocation"]
}

voice_request_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
    },
    "required": ["status"]
}

# Operation: voice/send_text
# SendTextRequest and VoiceTextRequestResponse
send_text_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "requestText": {"type": "string"},
        "voiceSystem": {"type": "string"},
    },
    "required": ["id", "requestText", "voiceSystem"]
}

voice_text_request_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
    },
    "required": ["status"]
}

# Operation: discovery
# DiscoveryRequest and DiscoveryResponse
discovery_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
    },
    "required": ["id"]
}

discovery_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
        "ip": {"type": "string"},
        "deviceId": {"type": "string"},
    },
    "required": ["status", "ip", "deviceId"]
}

# Operation: version
# VersionRequest and VersionResponse
version_request_schema = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
    },
    "required": ["id"]
}

version_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
        "versions": {
            "type": "array",
            "items": {
                "type": "string"
            }
        },
    },
    "required": ["status", "versions"]
}

#StartLogCollectionRequest
start_log_collection_request_schema = dab_request_schema

#StartLogCollectionResponce
start_log_collection_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"}
    },
    "required": ["status"]
}

#StopLogCollectionRequest
stop_log_collection_request_schema = dab_request_schema

#StopLogCollectionResponse
stop_log_collection_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"},
        "logArchive": {"type": "string"},
        "remainingChunks": {"type": "integer"}
    },
    "required": ["status", "logArchive", "remainingChunks"]
}

# Operation: system/power-mode/get
# GetPowerModeRequest
power_mode_get_request_schema = dab_request_schema

# GetPowerModeResponse
power_mode_get_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"},
        "powerMode": {"type": "string"}
    },
    "required": ["status", "powerMode"]
}

# Operation: system/power-mode/set
# SetPowerModeRequest
power_mode_set_request_schema = {
    "type": "object",
    "properties": {
        "powerMode": {"type": "string"}
    },
    "required": ["powerMode"]
}

# SetPowerModeResponse
power_mode_set_response_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": "string"},
        "powerMode": {"type": "string"}
    },
    "required": ["status", "powerMode"]
}

# Operation: content/open
# ContentOpenRequest
content_open_request_schema = {
    "type": "object",
    "properties": {
        "entryId": {"type": "string"}
    },
    "required": ["entryId"]
}

# ContentOpenResponse
content_open_response_schema = dab_response_schema

content_entries_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "integer"},
        "error": {"type": ["string", "null"]},
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "entryId": {"type": "string"},
                    "title": {"type": "string"},
                    "appId": {"type": "string"},
                    "poster": {"type": "string"},
                    "categories": {
                        "type": "array",
                        "items": {"type": "string"}
                    }
                },
                "required": ["entryId", "title", "appId", "poster", "categories"]
            }
        },
    },
    "required": ["status", "entries"]
}

# Operation: content/recommendations
# ContentRecommendationsRequest
content_recommendations_request_schema = dab_request_schema
# ContentRecommendationsResponse
content_recommendations_response_schema = content_entries_schema

# Operation: content/search
# ContentSearchRequest
content_search_request_schema = {
    "type": "object",
    "properties": {
        "searchText": {"type": "string"}
    },
    "required": ["searchText"]
}
# ContentSearchResponse
content_search_response_schema = content_entries_schema

class dab_response_validator(object):
    def __init__(self):
        pass

    @staticmethod
    def validate_dab_response_schema(response):
        validate(instance=jsons.loads(response), schema=dab_response_schema)

    @staticmethod
    def validate_list_supported_operation_response_schema(response):
        validate(instance=jsons.loads(response), schema=list_supported_operation_response_schema)

    @staticmethod
    def validate_list_applications_response_schema(response):
        validate(instance=jsons.loads(response), schema=list_applications_response_schema)

    @staticmethod
    def validate_launch_application_response_schema(response):
        validate(instance=jsons.loads(response), schema=launch_application_response_schema)

    @staticmethod
    def validate_launch_application_with_content_response_schema(response):
        validate(instance=jsons.loads(response), schema=launch_application_with_content_response_schema)

    @staticmethod
    def validate_get_application_state_response_schema(response):
        validate(instance=jsons.loads(response), schema=get_application_state_response_schema)

    @staticmethod
    def validate_exit_application_response_schema(response):
        validate(instance=jsons.loads(response), schema=exit_application_response_schema)

    @staticmethod
    def validate_install_application_response_schema(response):
        validate(instance=jsons.loads(response), schema=install_application_response_schema)

    @staticmethod
    def validate_uninstall_application_response_schema(response):
        validate(instance=jsons.loads(response), schema=uninstall_application_response_schema)

    @staticmethod
    def validate_clear_data_application_response_schema(response):
        validate(instance=jsons.loads(response), schema=clear_data_application_response_schema)
    
    @staticmethod
    def validate_install_from_appstore_application_response_schema(response):
        validate(instance=jsons.loads(response), schema=install_from_appstore_application_response_schema)

    @staticmethod
    def validate_device_information_schema(response):
        validate(instance=jsons.loads(response), schema=device_information_schema)

    @staticmethod
    def validate_restart_response_schema(response):
        validate(instance=jsons.loads(response), schema=restart_response_schema)

    @staticmethod
    def validate_list_system_settings_schema(response):
        """Validate ``system/settings/list`` JSON schema and DAB 2.0/2.1 semantics."""
        import dab_tester  # Lazy import avoids circular schema <-> dab_tester load.

        dab_version = dab_tester.DAB_VERSION or "2.0"
        data = _loads_strict_json(response)
        schema = list_system_settings_schema_20 if is_dab_20(dab_version) else list_system_settings_schema_21
        validate(instance=data, schema=schema)
        validate_list_system_settings_semantics(data, dab_version=dab_version)

    @staticmethod
    def validate_get_system_settings_response_schema(response):
        """Validate ``system/settings/get`` JSON schema and semantic constraints."""
        data = _loads_strict_json(response)
        validate(instance=data, schema=get_system_settings_response_schema)
        validate_system_settings_semantics(data)

    @staticmethod
    def validate_set_system_settings_response_schema(response):
        """Validate ``system/settings/set`` JSON schema and semantic constraints."""
        data = _loads_strict_json(response)
        validate(instance=data, schema=set_system_settings_response_schema)
        validate_system_settings_semantics(data)

    @staticmethod
    def validate_key_list_schema(response):
        validate(instance=jsons.loads(response), schema=key_list_schema)

    @staticmethod
    def validate_output_image_response_schema(response):
        validate(instance=jsons.loads(response), schema=output_image_response_schema)

    @staticmethod
    def validate_start_device_telemetry_response_schema(response):
        validate(instance=jsons.loads(response), schema=start_device_telemetry_response_schema)

    @staticmethod
    def validate_stop_device_telemetry_response_schema(response):
        validate(instance=jsons.loads(response), schema=stop_device_telemetry_response_schema)

    @staticmethod
    def validate_start_app_telemetry_response_schema(response):
        validate(instance=jsons.loads(response), schema=start_app_telemetry_response_schema)

    @staticmethod
    def validate_stop_app_telemetry_response_schema(response):
        validate(instance=jsons.loads(response), schema=stop_app_telemetry_response_schema)

    @staticmethod
    def validate_health_check_response_schema(response):
        validate(instance=jsons.loads(response), schema=health_check_response_schema)

    @staticmethod
    def validate_list_voice_response_schema(response):
        validate(instance=jsons.loads(response), schema=list_voice_response_schema)

    @staticmethod
    def validate_set_voice_system_response_schema(response):
        validate(instance=jsons.loads(response), schema=set_voice_system_response_schema)

    @staticmethod
    def validate_discovery_response_schema(response):
        validate(instance=jsons.loads(response), schema=discovery_response_schema)

    @staticmethod
    def validate_version_response_schema(response):
        validate(instance=jsons.loads(response), schema=version_response_schema)

    @staticmethod
    def validate_stop_log_collection_response_schema(response):
        validate(instance=jsons.loads(response), schema=stop_log_collection_response_schema)

    @staticmethod
    def validate_start_log_collection_response_schema(response):
        validate(instance=jsons.loads(response), schema=start_log_collection_response_schema)

    @staticmethod
    def validate_power_mode_set_response_schema(response):
        validate(instance=jsons.loads(response), schema=power_mode_set_response_schema)

    @staticmethod
    def validate_power_mode_get_response_schema(response):
        validate(instance=jsons.loads(response), schema=power_mode_get_response_schema)

    @staticmethod
    def validate_content_recommendations_response_schema(response):
        validate(instance=jsons.loads(response), schema=content_recommendations_response_schema)

    @staticmethod
    def validate_content_search_response_schema(response):
        validate(instance=jsons.loads(response), schema=content_search_response_schema)

    @staticmethod
    def validate_content_open_response_schema(response):
        validate(instance=jsons.loads(response), schema=content_open_response_schema)
