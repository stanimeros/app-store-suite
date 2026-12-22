"""Device preparation for auto-capture: permissions granted, a fixed location and
a clean status bar before the app's first frame, and (Android) system dialogs
found and accepted while capturing. Everything here is best effort: a step that
fails prints a warning and the capture goes on."""

from __future__ import annotations

import re
import subprocess

from ..config import PrepareConfig
from . import android

# simctl privacy services for our permission names.
_IOS_SERVICES = {
    "location": ["location-always"],
    "notifications": [],  # simctl can't grant notifications; the app shouldn't ask at launch
    "camera": ["camera"],
    "photos": ["photos"],
    "contacts": ["contacts"],
    "microphone": ["microphone"],
}

_ANDROID_PERMISSIONS = {
    "location": ["ACCESS_FINE_LOCATION", "ACCESS_COARSE_LOCATION"],
    "notifications": ["POST_NOTIFICATIONS"],
    "camera": ["CAMERA"],
    "photos": ["READ_MEDIA_IMAGES"],
    "contacts": ["READ_CONTACTS"],
    "microphone": ["RECORD_AUDIO"],
}

# Buttons that accept the system dialogs a screenshot run meets (permission
# prompts, Google Location Accuracy), in the order to try them.
ACCEPT_LABELS = (
    "While using the app",
    "Only this time",
    "Allow",
    "Turn on",
    "OK",
)


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


def _warn(step: str, result: subprocess.CompletedProcess) -> None:
    if result.returncode != 0:
        msg = (result.stderr or result.stdout).strip().splitlines()
        print(f"  WARNING: {step} failed{': ' + msg[-1] if msg else ''}")


# --- iOS -------------------------------------------------------------------


def ios_app_installed(udid: str, bundle_id: str) -> bool:
    return _run(["xcrun", "simctl", "get_app_container", udid, bundle_id]).returncode == 0


def prepare_ios(udid: str, bundle_id: str | None, prep: PrepareConfig) -> None:
    if prep.grant and bundle_id:
        for name in prep.grant:
            for service in _IOS_SERVICES[name]:
                _warn(f"granting {name}", _run(["xcrun", "simctl", "privacy", udid, "grant", service, bundle_id]))
    if prep.location:
        _warn("setting the location", _run(["xcrun", "simctl", "location", udid, "set", prep.location]))
    if prep.status_bar:
        _warn("overriding the status bar", _run([
            "xcrun", "simctl", "status_bar", udid, "override", "--time", "9:41",
            "--dataNetwork", "wifi", "--wifiMode", "active", "--wifiBars", "3",
            "--cellularMode", "active", "--cellularBars", "4",
            "--batteryState", "charged", "--batteryLevel", "100",
        ]))


# --- Android ---------------------------------------------------------------


def _adb(serial: str, *args: str) -> subprocess.CompletedProcess:
    return _run([android._adb(), "-s", serial, *args])


def android_app_installed(serial: str, package: str) -> bool:
    return f"package:{package}" in _adb(serial, "shell", "pm", "list", "packages", package).stdout


def prepare_android(serial: str, package: str | None, prep: PrepareConfig) -> None:
    if prep.grant and package:
        for name in prep.grant:
            for perm in _ANDROID_PERMISSIONS[name]:
                # Unknown on older API levels (e.g. POST_NOTIFICATIONS): ignored.
                _adb(serial, "shell", "pm", "grant", package, f"android.permission.{perm}")
    if prep.location:
        lat, lng = prep.location.split(",")
        _adb(serial, "shell", "cmd", "location", "set-location-enabled", "true")
        # Google Location Accuracy on: without it an app asking for a precise
        # fix gets Google's "Turn on" dialog over its screen.
        _adb(serial, "shell", "settings", "put", "global", "network_location_opt_in", "1")
        # `emu geo fix` only feeds the gps provider, which apps using the fused
        # provider never see: mock all three instead.
        _adb(serial, "shell", "appops", "set", "com.android.shell", "android:mock_location", "allow")
        for provider in ("gps", "network", "fused"):
            _adb(serial, "shell", "cmd", "location", "providers", "add-test-provider", provider)
            _adb(serial, "shell", "cmd", "location", "providers", "set-test-provider-enabled", provider, "true")
            _warn(
                f"mocking the {provider} location",
                _adb(serial, "shell", "cmd", "location", "providers", "set-test-provider-location",
                     provider, "--location", f"{lat},{lng}", "--accuracy", "5"),
            )
    if prep.status_bar:
        _adb(serial, "shell", "settings", "put", "global", "sysui_demo_allowed", "1")
        for extras in (
            ["enter"],
            ["clock", "-e", "hhmm", "0941"],
            ["battery", "-e", "level", "100", "-e", "plugged", "false"],
            ["network", "-e", "wifi", "show", "-e", "level", "4", "-e", "fully", "true"],
            ["network", "-e", "mobile", "hide"],
            ["notifications", "-e", "visible", "false"],
        ):
            _adb(serial, "shell", "am", "broadcast", "-a", "com.android.systemui.demo", "-e", "command", *extras)


def android_focus(serial: str) -> str:
    """The package of the window that has focus (a system dialog's when one is up)."""
    out = _adb(serial, "shell", "dumpsys", "window").stdout
    match = re.search(r"mCurrentFocus=Window\{\S+ \S+ ([^/}\s]+)", out)
    return match.group(1) if match else ""


def accept_android_dialog(serial: str) -> str | None:
    """Taps the accepting button of the system dialog on screen, if any; returns its label."""
    _adb(serial, "shell", "uiautomator", "dump", "/sdcard/appstoresuite_ui.xml")
    xml = _adb(serial, "shell", "cat", "/sdcard/appstoresuite_ui.xml").stdout
    for label in ACCEPT_LABELS:
        match = re.search(
            rf'text="{re.escape(label)}"[^>]*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml, re.IGNORECASE
        )
        if match:
            x1, y1, x2, y2 = map(int, match.groups())
            _adb(serial, "shell", "input", "tap", str((x1 + x2) // 2), str((y1 + y2) // 2))
            return label
    return None
