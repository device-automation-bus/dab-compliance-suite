"""Dynamic DAB system settings resolution and capability matching helpers.

This module implements pure, broker-free helpers for interpreting
``system/settings/list`` descriptors (DAB 2.0 and DAB 2.1, including PR #9
``screenSaverTimeout`` range/discrete-value descriptors and deprecated
``screenSaverMinTimeout`` fallback), selecting valid alternative values
different from the device's current ``system/settings/get`` state, and
computing guaranteed-invalid values for negative conformance tests.
"""

import json
import math

DYNAMIC_ALTERNATIVE = "<dynamic>"
DYNAMIC_INVALID = "<dynamic_invalid>"

# Settings that are read-only / OS-managed in practice (cannot be set arbitrarily).
READ_ONLY_SETTINGS = frozenset({"identifierForAdvertising", "screenSaverMinTimeout"})

_META_KEYS = ("status", "statusText", "ts", "error")


def dynamic_setting_body(setting_key: str) -> str:
    """Return a JSON request placeholder for a dynamic positive setting update.

    Args:
        setting_key: System setting property name from DAB ``SystemSettings``.

    Returns:
        JSON string resolved at runtime against ``system/settings/list`` and
        ``system/settings/get``.
    """
    return json.dumps({setting_key: DYNAMIC_ALTERNATIVE})


def dynamic_invalid_setting_body(setting_key: str) -> str:
    """Return a JSON request placeholder for a dynamic negative setting test.

    Args:
        setting_key: System setting property name from DAB ``SystemSettings``.

    Returns:
        JSON string resolved at runtime to an unlisted or out-of-range value.
    """
    return json.dumps({setting_key: DYNAMIC_INVALID})


def is_number(value) -> bool:
    """Return True if ``value`` is a finite int or float (excluding booleans)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _is_integral_number(value) -> bool:
    """Return True if ``value`` is an int or a finite whole-number float."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value) and value.is_integer()


def values_equal(a, b) -> bool:
    """Compare JSON setting values without conflating booleans with integers.

    Numeric types (``int`` and ``float``) are compared directly by numeric value
    so ``60`` equals ``60.0`` without int-to-float precision loss or overflow,
    while ``True`` never equals ``1``.
    """
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if is_number(a) and is_number(b):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(values_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(values_equal(x, y) for x, y in zip(a, b))
    return a == b


def extract_settings_map(supported_settings) -> dict:
    """Extract a shallow copy of setting descriptors without response metadata.

    Args:
        supported_settings: Raw ``system/settings/list`` dict or JSON string.

    Returns:
        New dict mapping setting keys to their capability descriptors.
    """
    data = supported_settings
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return {}
    if not isinstance(data, dict):
        return {}
    inner = data.get("settings")
    source = inner if isinstance(inner, dict) else data
    return {k: v for k, v in source.items() if k not in _META_KEYS}


def _is_legacy_min_only(setting_key: str, source_key) -> bool:
    """Return True when ``screenSaverTimeout`` fell back to deprecated ``screenSaverMinTimeout``."""
    return setting_key == "screenSaverTimeout" and source_key == "screenSaverMinTimeout"


def get_effective_setting_descriptor(settings_map: dict, setting_key: str):
    """Look up the effective descriptor for ``setting_key`` in ``settings_map``.

    Per DAB 2.1 (PR #9), if ``screenSaverTimeout`` is absent and deprecated
    ``screenSaverMinTimeout`` is present as a non-negative number, clients
    should treat it as ``{ min: screenSaverMinTimeout }``.

    Returns:
        Tuple ``(descriptor, source_key)``, or ``(None, None)`` if absent.
    """
    if not isinstance(settings_map, dict):
        return None, None
    if setting_key in settings_map:
        return settings_map[setting_key], setting_key
    if setting_key == "screenSaverTimeout" and "screenSaverMinTimeout" in settings_map:
        min_timeout = settings_map["screenSaverMinTimeout"]
        if is_number(min_timeout) and min_timeout >= 0:
            return {"min": min_timeout}, "screenSaverMinTimeout"
    return None, None


def is_setting_descriptor_supported(settings_map: dict, setting_key: str):
    """Determine whether ``setting_key`` is supported by ``settings_map``.

    Args:
        settings_map: Capability map from :func:`extract_settings_map`.
        setting_key: Name of the setting to evaluate.

    Returns:
        Tuple ``(supported: bool, reason: str)``.
    """
    desc, source_key = get_effective_setting_descriptor(settings_map, setting_key)
    if desc is None:
        return False, f"'{setting_key}' is not advertised in system/settings/list."

    if isinstance(desc, bool):
        if desc:
            return True, f"'{setting_key}' is supported (capability=true)."
        return False, f"'{setting_key}' is not supported (capability=false in system/settings/list)."

    if isinstance(desc, list):
        if not desc:
            return False, f"'{setting_key}' is not supported (empty options list in system/settings/list)."
        return True, f"'{setting_key}' is supported ({len(desc)} option(s) advertised)."

    if isinstance(desc, dict):
        if _is_legacy_min_only(setting_key, source_key):
            return True, f"'screenSaverTimeout' supported via deprecated '{source_key}' (min={desc['min']})."
        if "min" in desc and "max" in desc:
            mn, mx = desc["min"], desc["max"]
            if not (is_number(mn) and is_number(mx)) or mn > mx:
                return False, f"'{setting_key}' has invalid numeric range descriptor {desc!r}."
            if setting_key == "screenSaverTimeout" and mn < 0:
                return False, f"'{setting_key}' has negative minimum timeout ({mn})."
            if setting_key == "screenSaverTimeout" and "values" in desc:
                vals = desc["values"]
                if not isinstance(vals, list) or not vals or not all(is_number(v) and v >= 0 for v in vals):
                    return False, f"'{setting_key}' has invalid discrete values descriptor {desc!r}."
                return True, f"'{setting_key}' is supported with fixed values {vals} (range [{mn}, {mx}])."
            return True, f"'{setting_key}' is supported with numeric range [{mn}, {mx}]."
        return False, f"'{setting_key}' has unrecognized object descriptor {desc!r}."

    if is_number(desc) and setting_key == "screenSaverMinTimeout" and desc >= 0:
        return True, f"'{setting_key}' is advertised in system/settings/list (min={desc})."

    return False, f"'{setting_key}' has unrecognized descriptor type {type(desc).__name__}."


def is_value_supported(settings_map: dict, setting_key: str, value) -> bool:
    """Return True if ``value`` is valid under ``setting_key``'s descriptor."""
    supported, _ = is_setting_descriptor_supported(settings_map, setting_key)
    if not supported:
        return False

    desc, source_key = get_effective_setting_descriptor(settings_map, setting_key)
    if isinstance(desc, bool):
        return isinstance(value, str) if setting_key == "identifierForAdvertising" else isinstance(value, bool)

    if isinstance(desc, list):
        return any(values_equal(value, opt) for opt in desc)

    if isinstance(desc, dict):
        if not is_number(value):
            return False
        if _is_legacy_min_only(setting_key, source_key):
            return value >= desc["min"]
        if setting_key == "screenSaverTimeout" and "values" in desc:
            return any(values_equal(value, opt) for opt in desc["values"])
        return desc["min"] <= value <= desc["max"]

    if is_number(desc) and setting_key == "screenSaverMinTimeout":
        return is_number(value) and value >= 0

    return False


def _pick_from_options(options, current_value, has_current):
    """Return ``(chosen, changed)`` preferring an entry distinct from current."""
    for opt in options:
        if not (has_current and values_equal(opt, current_value)):
            return opt, True
    return options[0], False


def select_alternative_value(settings_map: dict, setting_key: str, current_value=None, has_current: bool = False):
    """Select a supported value for ``setting_key`` different from ``current_value``.

    Args:
        settings_map: Capability map from :func:`extract_settings_map`.
        setting_key: Setting property name to update.
        current_value: Current setting value returned by ``system/settings/get``.
        has_current: Whether ``current_value`` was actually present in ``get``.

    Returns:
        Tuple ``(selected_value, changed_from_current: bool, note: str)``.
        Returns ``(None, False, reason)`` if the setting is unsupported.
    """
    if setting_key in READ_ONLY_SETTINGS:
        return None, False, f"'{setting_key}' is read-only/OS-managed and cannot be set via system/settings/set."

    supported, reason = is_setting_descriptor_supported(settings_map, setting_key)
    if not supported:
        return None, False, reason

    desc, source_key = get_effective_setting_descriptor(settings_map, setting_key)

    if isinstance(desc, bool):
        if has_current and isinstance(current_value, bool):
            alt = not current_value
            return alt, True, f"Toggled '{setting_key}' from {current_value} to alternative {alt}."
        return True, True, f"Current value for '{setting_key}' unavailable; selecting True."

    if isinstance(desc, list):
        chosen, changed = _pick_from_options(desc, current_value, has_current)
        if changed:
            return chosen, True, f"Selected alternative {chosen!r} for '{setting_key}' from {len(desc)} option(s) (current={current_value!r})."
        return chosen, False, f"Only 1 supported option {chosen!r} advertised for '{setting_key}' (already current); testing idempotent set."

    if isinstance(desc, dict):
        if _is_legacy_min_only(setting_key, source_key):
            mn = desc["min"]
            base = int(mn) if _is_integral_number(mn) else mn
            chosen, changed = _pick_from_options([base, base + 60, base + 120], current_value, has_current)
            return chosen, changed, f"Selected alternative '{setting_key}'={chosen} via deprecated '{source_key}' (min={mn}, current={current_value!r})."

        if setting_key == "screenSaverTimeout" and "values" in desc:
            vals = desc["values"]
            chosen, changed = _pick_from_options(vals, current_value, has_current)
            if changed:
                return chosen, True, f"Selected alternative '{setting_key}'={chosen} from fixed values {vals} (current={current_value!r})."
            return chosen, False, f"Only 1 fixed value {chosen} advertised for '{setting_key}' (already current); testing idempotent set."

        mn, mx = desc["min"], desc["max"]
        if values_equal(mn, mx):
            chosen_single = int(mn) if _is_integral_number(mn) else mn
            changed = not (has_current and values_equal(chosen_single, current_value))
            return chosen_single, changed, f"Advertised range [{mn}, {mx}] for '{setting_key}' has a single value {chosen_single}."

        if _is_integral_number(mn) and _is_integral_number(mx):
            i_mn, i_mx = int(mn), int(mx)
            mid = (i_mn + i_mx) // 2
            raw_candidates = [mid, mid + 1, mid - 1, i_mn, i_mx]
        else:
            mid = (float(mn) + float(mx)) / 2.0
            raw_candidates = [mid, (float(mn) + mid) / 2.0, (mid + float(mx)) / 2.0, mn, mx]

        candidates = [c for c in raw_candidates if mn <= c <= mx]
        chosen, changed = _pick_from_options(candidates, current_value, has_current)
        return chosen, changed, f"Selected alternative '{setting_key}'={chosen} within range [{mn}, {mx}] (current={current_value!r})."

    return None, False, f"Cannot auto-select value for '{setting_key}'."


def select_invalid_value(settings_map: dict, setting_key: str):
    """Select a guaranteed-invalid value for negative conformance testing.

    For ``screenSaverTimeout`` with discrete ``values``, prefers an unlisted
    in-range value (per DAB 2.1 PR #9) before falling back to an out-of-range
    value strictly above ``max``.

    Args:
        settings_map: Capability map from :func:`extract_settings_map`.
        setting_key: Setting property name under test.

    Returns:
        Tuple ``(invalid_value, note: str)``, or ``(None, reason)`` if unsupported.
    """
    if setting_key in READ_ONLY_SETTINGS:
        return None, f"'{setting_key}' is read-only/OS-managed and cannot be set via system/settings/set."

    supported, reason = is_setting_descriptor_supported(settings_map, setting_key)
    if not supported:
        return None, reason

    desc, source_key = get_effective_setting_descriptor(settings_map, setting_key)

    if isinstance(desc, dict):
        offset = 60 if setting_key == "screenSaverTimeout" else 20
        if _is_legacy_min_only(setting_key, source_key):
            mn = desc["min"]
            candidate = mn - 1 if mn > 0 else -1
            return candidate, f"Selected below-minimum '{setting_key}'={candidate} (< deprecated '{source_key}'={mn})."

        if setting_key == "screenSaverTimeout" and "values" in desc:
            vals = desc["values"]
            sorted_vals = sorted(vals)
            for v0, v1 in zip(sorted_vals, sorted_vals[1:]):
                if v1 - v0 > 1:
                    if _is_integral_number(v0) and _is_integral_number(v1):
                        i0, i1 = int(v0), int(v1)
                        cand = i0 + 60 if (i0 + 60) < i1 else (i0 + i1) // 2
                    else:
                        cand = (float(v0) + float(v1)) / 2.0
                    if not any(values_equal(cand, existing) for existing in vals):
                        return cand, f"Selected unlisted in-range '{setting_key}'={cand} (not in advertised values {vals})."
            upper = max(desc["max"], sorted_vals[-1])
            cand = upper + offset
            return cand, f"Selected out-of-range '{setting_key}'={cand} (not in advertised values {vals})."

        mx = desc["max"]
        cand = mx + offset
        return cand, f"Selected out-of-range '{setting_key}'={cand} (exceeds advertised max={mx})."

    if isinstance(desc, list):
        return "__dab_invalid_value__", f"Selected unsupported value '__dab_invalid_value__' for '{setting_key}'."

    if isinstance(desc, bool):
        return "invalid", f"Selected invalid string type for boolean setting '{setting_key}'."

    return None, f"Cannot select invalid value for '{setting_key}'."
