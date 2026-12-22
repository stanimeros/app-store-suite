"""App Store Product Page Optimization (A/B tests) through the App Store Connect
API: fastlane can't do it. Creates the test, one treatment whose screenshots
come from a composed folder (e.g. the light set), and starts it on request.

Apple runs a test only against the live version: create and fill it whenever
you like, `--start` it once the version is on sale (Apple reviews the treatment
screenshots like any others). Google Play's store listing experiments have no
API at all: set those up in Play Console.
"""
from __future__ import annotations

import hashlib
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image

from .asc_api import AscClient, AscError
from .config import StudioConfig

# Pixel size (portrait) -> App Store screenshot display type.
DISPLAY_TYPES = {
    (1320, 2868): "APP_IPHONE_67",
    (1290, 2796): "APP_IPHONE_67",
    (1284, 2778): "APP_IPHONE_65",
    (1242, 2688): "APP_IPHONE_65",
    (1206, 2622): "APP_IPHONE_61",
    (1179, 2556): "APP_IPHONE_61",
    (1242, 2208): "APP_IPHONE_55",
    (2064, 2752): "APP_IPAD_PRO_3GEN_129",
    (2048, 2732): "APP_IPAD_PRO_3GEN_129",
    (1668, 2388): "APP_IPAD_PRO_3GEN_11",
}


def _display_type(path: Path) -> str:
    with Image.open(path) as im:
        w, h = im.size
    kind = DISPLAY_TYPES.get((min(w, h), max(w, h)))
    if not kind:
        raise AscError(f"{path.name}: {w}x{h} isn't an App Store screenshot size")
    return kind


def _order(path: Path) -> tuple[int, str]:
    m = re.match(r"(\d+)_", path.name)
    return (int(m.group(1)) if m else 0, path.name)


def find_test(asc: AscClient, app_id: str, name: str) -> dict | None:
    for exp in asc.get(f"/v1/apps/{app_id}/appStoreVersionExperimentsV2?limit=50")["data"]:
        if exp["attributes"]["name"] == name:
            return exp
    return None


def list_tests(cfg: StudioConfig) -> list[dict]:
    asc = AscClient(cfg.app)
    return asc.get(f"/v1/apps/{asc.app_id()}/appStoreVersionExperimentsV2?limit=50")["data"]


def _upload_screenshot(asc: AscClient, set_id: str, path: Path) -> None:
    content = path.read_bytes()
    shot = asc.request("POST", "/v1/appScreenshots", {"data": {
        "type": "appScreenshots",
        "attributes": {"fileName": path.name, "fileSize": len(content)},
        "relationships": {"appScreenshotSet": {"data": {"type": "appScreenshotSets", "id": set_id}}},
    }})["data"]
    for op in shot["attributes"].get("uploadOperations") or []:
        chunk = content[op["offset"]: op["offset"] + op["length"]]
        headers = {h["name"]: h["value"] for h in op.get("requestHeaders") or []}
        req = urllib.request.Request(op["url"], data=chunk, method=op["method"], headers=headers)
        try:
            urllib.request.urlopen(req, timeout=300).read()
        except urllib.error.HTTPError as exc:
            raise AscError(f"Uploading {path.name} failed ({exc.code})") from None
    asc.request("PATCH", f"/v1/appScreenshots/{shot['id']}", {"data": {
        "type": "appScreenshots", "id": shot["id"],
        "attributes": {"uploaded": True, "sourceFileChecksum": hashlib.md5(content).hexdigest()},
    }})


def _wait_screenshots(asc: AscClient, set_ids: list[str], timeout: float = 600) -> None:
    deadline = time.time() + timeout
    while True:
        pending, failed = 0, []
        for set_id in set_ids:
            for shot in asc.get(f"/v1/appScreenshotSets/{set_id}/appScreenshots?limit=20")["data"]:
                state = (shot["attributes"].get("assetDeliveryState") or {}).get("state")
                if state == "FAILED":
                    failed.append(shot["attributes"]["fileName"])
                elif state != "COMPLETE":
                    pending += 1
        if failed:
            raise AscError(f"Apple rejected: {', '.join(failed)}")
        if not pending:
            return
        if time.time() > deadline:
            raise AscError(f"{pending} screenshot(s) still processing after {int(timeout)} s")
        time.sleep(5)


def create_test(
    cfg: StudioConfig,
    name: str,
    treatment_name: str,
    screenshots_root: Path,
    traffic: int,
    langs: list[str],
) -> dict:
    """Creates test `name` (or reuses it while it's still a draft) with one
    treatment holding the screenshots in screenshots_root/<locale>/ for every
    language; the original product page is the control. Returns the test."""
    asc = AscClient(cfg.app)
    app_id = asc.app_id()

    exp = find_test(asc, app_id, name)
    if exp is None:
        exp = asc.request("POST", "/v2/appStoreVersionExperiments", {"data": {
            "type": "appStoreVersionExperiments",
            "attributes": {"name": name, "platform": "IOS", "trafficProportion": traffic},
            "relationships": {"app": {"data": {"type": "apps", "id": app_id}}},
        }})["data"]
        print(f"Created test '{name}' ({traffic}% of visitors see the treatment)")
    else:
        state = exp["attributes"].get("state")
        if state not in ("PREPARE_FOR_SUBMISSION", "READY_FOR_REVIEW", "REJECTED"):
            raise AscError(f"Test '{name}' is {state}: pick another --name to make a new one")
        print(f"Test '{name}' exists ({state}): filling it again")

    treatments = asc.get(f"/v2/appStoreVersionExperiments/{exp['id']}/appStoreVersionExperimentTreatments")["data"]
    treatment = next((t for t in treatments if t["attributes"]["name"] == treatment_name), None)
    if treatment is None:
        treatment = asc.request("POST", "/v1/appStoreVersionExperimentTreatments", {"data": {
            "type": "appStoreVersionExperimentTreatments",
            "attributes": {"name": treatment_name},
            "relationships": {"appStoreVersionExperimentV2": {
                "data": {"type": "appStoreVersionExperiments", "id": exp["id"]}}},
        }})["data"]

    t_locs = {
        loc["attributes"]["locale"]: loc
        for loc in asc.get(
            f"/v1/appStoreVersionExperimentTreatments/{treatment['id']}/appStoreVersionExperimentTreatmentLocalizations"
        )["data"]
    }
    # The product page's locales (as App Store Connect spells them), each with
    # its language's folder: "en" covers en-US and en-GB.
    version = asc.get(f"/v1/apps/{app_id}/appStoreVersions?filter[platform]=IOS&limit=1")["data"][0]
    page_locales = [
        loc["attributes"]["locale"]
        for loc in asc.get(f"/v1/appStoreVersions/{version['id']}/appStoreVersionLocalizations?limit=50")["data"]
    ]
    targets: list[tuple[str, list[Path]]] = []
    for lang in langs:
        base = lang.split("-")[0]
        folder = next(
            (screenshots_root / n for n in (lang, cfg.store_locales.get(lang, lang))
             if (screenshots_root / n).is_dir()),
            next((d for d in sorted(screenshots_root.iterdir()) if d.name.split("-")[0] == base), None),
        )
        files = sorted(folder.glob("*.png"), key=_order) if folder else []
        if not files:
            raise AscError(f"No screenshots for '{lang}' in {screenshots_root}")
        locales = [loc for loc in page_locales if loc.split("-")[0] == base]
        if not locales:
            raise AscError(f"The product page has no '{lang}' localization (has: {', '.join(page_locales)})")
        targets += [(loc, files) for loc in locales]

    set_ids: list[str] = []
    for locale, files in targets:
        loc = t_locs.get(locale) or asc.request("POST", "/v1/appStoreVersionExperimentTreatmentLocalizations", {"data": {
            "type": "appStoreVersionExperimentTreatmentLocalizations",
            "attributes": {"locale": locale},
            "relationships": {"appStoreVersionExperimentTreatment": {
                "data": {"type": "appStoreVersionExperimentTreatments", "id": treatment["id"]}}},
        }})["data"]
        sets = {
            s["attributes"]["screenshotDisplayType"]: s
            for s in asc.get(f"/v1/appStoreVersionExperimentTreatmentLocalizations/{loc['id']}/appScreenshotSets")["data"]
        }
        by_type: dict[str, list[Path]] = {}
        for f in files:
            by_type.setdefault(_display_type(f), []).append(f)
        for display_type, paths in by_type.items():
            s = sets.get(display_type)
            if s:  # start the set over, so a rerun doesn't double it
                for old in asc.get(f"/v1/appScreenshotSets/{s['id']}/appScreenshots?limit=20")["data"]:
                    asc.request("DELETE", f"/v1/appScreenshots/{old['id']}")
            else:
                s = asc.request("POST", "/v1/appScreenshotSets", {"data": {
                    "type": "appScreenshotSets",
                    "attributes": {"screenshotDisplayType": display_type},
                    "relationships": {"appStoreVersionExperimentTreatmentLocalization": {
                        "data": {"type": "appStoreVersionExperimentTreatmentLocalizations", "id": loc["id"]}}},
                }})["data"]
            for p in paths[:10]:
                _upload_screenshot(asc, s["id"], p)
            set_ids.append(s["id"])
            print(f"  [{locale}] {display_type}: {min(len(paths), 10)} screenshot(s)")
    print("Waiting for Apple to process the screenshots...")
    _wait_screenshots(asc, set_ids)
    return exp


def start_test(cfg: StudioConfig, name: str) -> dict:
    asc = AscClient(cfg.app)
    exp = find_test(asc, asc.app_id(), name)
    if exp is None:
        raise AscError(f"No test named '{name}'")
    return asc.request("PATCH", f"/v2/appStoreVersionExperiments/{exp['id']}", {"data": {
        "type": "appStoreVersionExperiments", "id": exp["id"], "attributes": {"started": True},
    }})["data"]
