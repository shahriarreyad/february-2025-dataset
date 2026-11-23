"""Permanent, shared numbering of area names.

Every new collection gets the next number for its area name, e.g. three
collections named "Bhawal Forest Gazipur" become Bhawal_Forest_Gazipur_1,
_2 and _3 -- whoever collects them and whenever. Names are compared
ignoring case and punctuation ("bhawal forest, gazipur" is the same area).

Where the counters live:
  * Server / anyone with the service-account key (EE_SERVICE_ACCOUNT_KEY or
    GOOGLE_APPLICATION_CREDENTIALS): Google Firestore in the Google Cloud
    project, collection "area_counters". Firestore increments atomically,
    so two people starting the same area at the same moment still get
    different numbers, and the counters survive restarts and redeploys.
    If Firestore cannot be reached the collection is refused rather than
    risking a repeated number.
  * Personal PC without a key: a local file (numbers unique on that PC only).
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Optional

import requests

COLLECTION = "area_counters"
_SCOPES = ["https://www.googleapis.com/auth/datastore"]

_lock = threading.Lock()
_credentials = None
_project: Optional[str] = None


def _service_account_info() -> Optional[dict]:
    key_json = os.environ.get("EE_SERVICE_ACCOUNT_KEY", "").strip()
    key_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if not key_json and key_path and Path(key_path).exists():
        key_json = Path(key_path).read_text(encoding="utf-8")
    return json.loads(key_json) if key_json else None


def uses_shared_counter() -> bool:
    return _service_account_info() is not None


def _access_token() -> tuple[str, str]:
    global _credentials, _project
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    with _lock:
        if _credentials is None:
            info = _service_account_info()
            _credentials = service_account.Credentials.from_service_account_info(info, scopes=_SCOPES)
            _project = (
                os.environ.get("FIRESTORE_PROJECT_ID", "").strip()
                or os.environ.get("EARTH_ENGINE_PROJECT_ID", "").strip()
                or info.get("project_id")
            )
        if not _credentials.valid:
            _credentials.refresh(Request())
        return _credentials.token, _project


def _next_firestore(key: str, display_name: str) -> int:
    token, project = _access_token()
    database = f"projects/{project}/databases/(default)"
    response = requests.post(
        f"https://firestore.googleapis.com/v1/{database}/documents:commit",
        headers={"Authorization": f"Bearer {token}"},
        json={"writes": [{
            "update": {
                "name": f"{database}/documents/{COLLECTION}/{key}",
                "fields": {"last_name": {"stringValue": display_name}},
            },
            "updateMask": {"fieldPaths": ["last_name"]},
            "updateTransforms": [
                {"fieldPath": "count", "increment": {"integerValue": "1"}},
                {"fieldPath": "updated_at", "setToServerValue": "REQUEST_TIME"},
            ],
        }]},
        timeout=20,
    )
    if response.status_code != 200:
        try:
            detail = response.json()["error"]["message"]
        except Exception:
            detail = response.text[:300]
        raise RuntimeError(f"Firestore {response.status_code}: {detail}")
    return int(response.json()["writeResults"][0]["transformResults"][0]["integerValue"])


def _next_local(key: str, counter_file: Path) -> int:
    with _lock:
        try:
            counters = json.loads(counter_file.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            counters = {}
        counters[key] = int(counters.get(key, 0)) + 1
        temp = counter_file.with_name(counter_file.name + ".part")
        temp.write_text(json.dumps(counters, indent=2, sort_keys=True), encoding="utf-8")
        temp.replace(counter_file)
        return counters[key]


def next_number(safe_area_name: str, display_name: str, local_counter_file: Path) -> int:
    """Reserve and return the next number (1, 2, 3, ...) for this area name.
    Raises ValueError with a readable message if the shared counter fails."""
    key = safe_area_name.lower()
    if not uses_shared_counter():
        return _next_local(key, local_counter_file)
    try:
        return _next_firestore(key, display_name)
    except Exception as error:
        print("Area number counter (Firestore) failed:", error)
        raise ValueError(
            "Could not get a unique number for this area name from the shared counter, so the "
            f"collection was not started (to avoid a repeated name). Details: {error}"
        ) from error
