"""Minimal App Store Connect API client, for the parts fastlane doesn't cover yet
(the Asset Library and its header/search results placements, added in 2026).

Uses the same API key the Fastfile ships with (asc_key_id / asc_issuer_id /
asc_key_path in the config). Standard library HTTP; only PyJWT[crypto] for the
ES256 token."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

from .config import AppConfig

BASE = "https://api.appstoreconnect.apple.com"


class AscError(RuntimeError):
    pass


class AscClient:
    def __init__(self, app: AppConfig):
        if not (app.bundle_id and app.asc_key_id and app.asc_issuer_id and app.asc_key_path):
            raise AscError(
                "bundle_id/asc_key_id/asc_issuer_id/asc_key_path not set in the config — "
                "required to talk to App Store Connect"
            )
        self._app = app
        self._token = ""
        self._token_exp = 0.0

    def _auth(self) -> str:
        if time.time() > self._token_exp - 60:
            try:
                import jwt  # deferred: only the ASC commands need it
            except ImportError as exc:
                raise AscError("PyJWT is missing: pip install 'PyJWT[crypto]'") from exc
            now = int(time.time())
            self._token_exp = now + 1100  # Apple allows at most 20 minutes
            self._token = jwt.encode(
                {"iss": self._app.asc_issuer_id, "iat": now, "exp": int(self._token_exp), "aud": "appstoreconnect-v1"},
                Path(self._app.asc_key_path).read_text(),
                algorithm="ES256",
                headers={"kid": self._app.asc_key_id, "typ": "JWT"},
            )
        return self._token

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            BASE + path,
            data=data,
            method=method,
            headers={"Authorization": f"Bearer {self._auth()}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                raw = res.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            try:
                errors = json.loads(detail).get("errors") or []
                detail = "; ".join(f"{e.get('title')}: {e.get('detail')}" for e in errors) or detail
            except ValueError:
                pass
            raise AscError(f"{method} {path} failed ({exc.code}): {detail}") from None
        return json.loads(raw) if raw else {}

    def get(self, path: str) -> dict:
        return self.request("GET", path)

    def app_id(self) -> str:
        data = self.get(f"/v1/apps?filter[bundleId]={self._app.bundle_id}")["data"]
        if not data:
            raise AscError(f"No App Store Connect app with bundle id {self._app.bundle_id}")
        return data[0]["id"]

    # --- Asset Library --------------------------------------------------------

    def upload_library_image(self, app_id: str, path: Path, reference_name: str) -> dict:
        """Uploads `path` to the app's Asset Library as a creative asset and waits
        until Apple has processed it. Returns the appAssetLibraryImages resource."""
        library_id = self.get(f"/v1/apps/{app_id}/assetLibrary")["data"]["id"]
        content = path.read_bytes()
        created = self.request("POST", "/v1/appAssetLibraryImages", {"data": {
            "type": "appAssetLibraryImages",
            "attributes": {
                "category": "CREATIVE_ASSETS",
                "fileName": path.name,
                "fileSize": len(content),
                "referenceName": reference_name,
            },
            "relationships": {"assetLibrary": {"data": {"type": "appAssetLibraries", "id": library_id}}},
        }})["data"]
        for op in created["attributes"].get("uploadOperations") or []:
            chunk = content[op["offset"]: op["offset"] + op["length"]]
            headers = {h["name"]: h["value"] for h in op.get("requestHeaders") or []}
            req = urllib.request.Request(op["url"], data=chunk, method=op["method"], headers=headers)
            try:
                urllib.request.urlopen(req, timeout=300).read()
            except urllib.error.HTTPError as exc:
                raise AscError(f"Uploading {path.name} failed ({exc.code})") from None
        image_id = created["id"]
        self.request("PATCH", f"/v1/appAssetLibraryImages/{image_id}", {"data": {
            "type": "appAssetLibraryImages", "id": image_id, "attributes": {"uploaded": True},
        }})
        return self._wait_processed(image_id, path.name)

    def _wait_processed(self, image_id: str, name: str, timeout: float = 300) -> dict:
        deadline = time.time() + timeout
        while True:
            image = self.get(f"/v1/appAssetLibraryImages/{image_id}")["data"]
            state = image["attributes"]["state"]
            if state == "FAILED":
                codes = ", ".join(d.get("code", "?") for d in image["attributes"].get("stateDetails") or [])
                raise AscError(f"Apple rejected {name} while processing it: {codes or 'no details'}")
            if state not in ("AWAITING_UPLOAD", "UPLOAD_COMPLETE"):
                return image
            if time.time() > deadline:
                raise AscError(f"{name} still processing after {int(timeout)} s (state {state})")
            time.sleep(5)

    # --- Placements on the editable App Store version --------------------------

    EDITABLE_STATES = (
        "PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED", "METADATA_REJECTED", "INVALID_BINARY",
    )

    def editable_version(self, app_id: str) -> dict:
        states = ",".join(self.EDITABLE_STATES)
        data = self.get(
            f"/v1/apps/{app_id}/appStoreVersions?filter[platform]=IOS&filter[appStoreState]={states}"
        )["data"]
        if not data:
            raise AscError(
                "No editable iOS App Store version (create the next version in App Store Connect first)"
            )
        return data[0]

    def version_localizations(self, version_id: str, lang: str, locale: str) -> list[dict]:
        """The version's localizations for `lang`: its exact `locale` plus every
        regional variant of the same language (e.g. "en" covers en-US and en-GB)."""
        locs = self.get(f"/v1/appStoreVersions/{version_id}/appStoreVersionLocalizations?limit=50")["data"]
        base = lang.split("-")[0]
        found = [
            loc for loc in locs
            if loc["attributes"]["locale"] == locale or loc["attributes"]["locale"].split("-")[0] == base
        ]
        if not found:
            have = ", ".join(loc["attributes"]["locale"] for loc in locs)
            raise AscError(f"Version has no '{locale}' localization (has: {have})")
        return found

    def replace_placement(self, localization_id: str, image_id: str, placement_type: str) -> dict:
        """Puts `image_id` in `placement_type` on a version localization, removing
        whatever asset held that slot before (Apple allows one per slot)."""
        existing = self.get(f"/v1/appStoreVersionLocalizations/{localization_id}/placements?limit=50")["data"]
        for placement in existing:
            if placement["attributes"].get("placementType") == placement_type:
                self.request("DELETE", f"/v1/appAssetLibraryPlacements/{placement['id']}")
        return self.request("POST", "/v1/appAssetLibraryPlacements", {"data": {
            "type": "appAssetLibraryPlacements",
            "attributes": {"placementType": placement_type, "placementGroup": "DEFAULT_PROFILE"},
            "relationships": {
                "image": {"data": {"type": "appAssetLibraryImages", "id": image_id}},
                "appStoreVersionLocalization": {"data": {"type": "appStoreVersionLocalizations", "id": localization_id}},
            },
        }})["data"]
