import base64
from time import sleep
from dab_tester import YesNoQuestion, Default_Validations, log
import jsons
from schema import dab_response_validator
from util.enforcement_manager import EnforcementManager

VALID_CONTENT_CATEGORIES = {
    "ContinueWatching",
    "Movies",
    "TvShows",
    "LiveEvents",
    "LinearTv",
    "Video",
    "Trending",
    "Others",
}

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_DATA_URL_PREFIX = "data:image/png;base64,"


def _validate_poster_png(poster):
    if not isinstance(poster, str) or not poster.strip():
        return False, "poster is empty"
    if not poster.startswith(PNG_DATA_URL_PREFIX):
        prefix = poster.split(",", 1)[0] if "," in poster else poster[:40]
        return False, f"poster must start with '{PNG_DATA_URL_PREFIX}', got '{prefix}'"
    b64_data = "".join(poster[len(PNG_DATA_URL_PREFIX):].split())
    if not b64_data:
        return False, "poster base64 payload is empty"
    try:
        raw = base64.b64decode(b64_data, validate=True)
    except Exception as exc:
        return False, f"poster base64 decode failed: {exc}"
    if not raw.startswith(PNG_SIGNATURE):
        return False, "poster decoded bytes are not a valid PNG image"
    return True, ""


def _validate_and_cache_entries(test_result, response, topic_name):
    entries = response.get("entries")
    if not isinstance(entries, list):
        log(test_result, f"{topic_name} FAILED — 'entries' must be a list.")
        return False

    seen_ids = set()
    valid_entries = []
    errors = []

    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"entries[{idx}]: not an object")
            continue

        eid = entry.get("entryId")
        title = entry.get("title")
        app_id = entry.get("appId")
        categories = entry.get("categories")
        poster = entry.get("poster")

        entry_ok = True
        if not isinstance(eid, str) or not eid.strip():
            errors.append(f"entries[{idx}]: entryId must be a non-empty string")
            entry_ok = False
        elif eid in seen_ids:
            errors.append(f"entries[{idx}]: duplicate entryId '{eid}'")
            entry_ok = False
        else:
            seen_ids.add(eid)

        if not isinstance(title, str) or not title.strip():
            errors.append(f"entries[{idx}]: title must be a non-empty string")
            entry_ok = False

        if not isinstance(app_id, str) or not app_id.strip():
            errors.append(f"entries[{idx}]: appId must be a non-empty string")
            entry_ok = False

        if not isinstance(categories, list) or len(categories) == 0:
            errors.append(f"entries[{idx}] ({title!r}): categories must be a non-empty list")
            entry_ok = False
        else:
            invalid_cats = [c for c in categories if c not in VALID_CONTENT_CATEGORIES]
            if invalid_cats:
                errors.append(
                    f"entries[{idx}] ({title!r}): invalid ContentCategory value(s) {invalid_cats}"
                )
                entry_ok = False

        png_ok, png_err = _validate_poster_png(poster)
        if not png_ok:
            errors.append(f"entries[{idx}] ({title!r}): {png_err}")
            entry_ok = False

        if isinstance(eid, str) and eid.strip():
            valid_entries.append({
                "entryId": eid.strip(),
                "appId": app_id.strip() if isinstance(app_id, str) else "",
                "title": title.strip() if isinstance(title, str) else "",
                "categories": categories if isinstance(categories, list) else [],
            })

    if valid_entries:
        EnforcementManager().add_available_content_entries(valid_entries)

    log(
        test_result,
        f"{topic_name}: received {len(entries)} entry/entries; cached {len(valid_entries)} entryId(s) for content/open.",
    )
    for sample in valid_entries[:3]:
        log(
            test_result,
            f"  sample entry: entryId={sample['entryId']!r}, appId={sample['appId']!r}, "
            f"title={sample['title']!r}, categories={sample['categories']}",
        )

    if errors:
        log(test_result, f"{topic_name} FAILED — {len(errors)} ContentEntry validation error(s):")
        for err in errors[:10]:
            log(test_result, f"  - {err}")
        if len(errors) > 10:
            log(test_result, f"  ... and {len(errors) - 10} more error(s).")
        return False

    return True


def open(test_result, durationInMs=0, expectedLatencyMs=0):
    try:
        dab_response_validator.validate_content_open_response_schema(test_result.response)
    except Exception as error:
        print("Schema error:", error)
        log(test_result, f"content/open FAILED — Schema validation error: {error}")
        return False
    response = jsons.loads(test_result.response)
    if response['status'] != 200:
        return False
    sleep(0.1)
    return Default_Validations(test_result, durationInMs, expectedLatencyMs)


def search(test_result, durationInMs=0, expectedLatencyMs=0):
    try:
        dab_response_validator.validate_content_search_response_schema(test_result.response)
    except Exception as error:
        print("Schema error:", error)
        log(test_result, f"content/search FAILED — Schema validation error: {error}")
        return False
    response = jsons.loads(test_result.response)
    if response['status'] != 200:
        return False
    entries_ok = _validate_and_cache_entries(test_result, response, "content/search")
    sleep(0.1)
    latency_ok = Default_Validations(test_result, durationInMs, expectedLatencyMs)
    return entries_ok and latency_ok


def recommendations(test_result, durationInMs=0, expectedLatencyMs=0):
    try:
        dab_response_validator.validate_content_recommendations_response_schema(test_result.response)
    except Exception as error:
        print("Schema error:", error)
        log(test_result, f"content/recommendations FAILED — Schema validation error: {error}")
        return False
    response = jsons.loads(test_result.response)
    if response['status'] != 200:
        return False
    entries_ok = _validate_and_cache_entries(test_result, response, "content/recommendations")
    sleep(0.1)
    latency_ok = Default_Validations(test_result, durationInMs, expectedLatencyMs)
    return entries_ok and latency_ok
