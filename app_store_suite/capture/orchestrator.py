from __future__ import annotations

import time
from contextlib import contextmanager

from ..config import DeviceConfig, StudioConfig
from . import android, flutter_app, ios, prepare


@contextmanager
def device_session(
    cfg: StudioConfig,
    key: str,
    device: DeviceConfig,
    warmup_delay: float = 0.0,
):
    """Boots the device (if needed), prepares it (auto_capture.prepare), launches
    the app, and yields (take_screenshot, open_url, accept_dialog) — tearing both
    down afterward. accept_dialog() taps through a system dialog covering the app
    (Android) and returns its label, or None when the app has the screen. Used by auto-capture, the only capture
    path app-store-suite has (see autocapture.py).
    """
    if device.kind == "ios":
        udid = ios.find_udid(device.identifier)
        was_running = ios.device_state(udid) == "Booted"
        print(
            f"Simulator {device.identifier} already running, reusing it."
            if was_running
            else f"Booting simulator {device.identifier} ({udid})..."
        )
        ios.boot(udid)
        identifier = udid
        take_screenshot = lambda dest: ios.screenshot(udid, dest)  # noqa: E731
        # iOS alerts can't be read from outside the app: prepare.grant keeps
        # them from showing instead.
        accept_dialog = lambda: None  # noqa: E731
        route_file = cfg.auto_capture.ios_route_file
        if route_file:
            if not cfg.app.bundle_id:
                raise ValueError("auto_capture.ios_route_file needs app.bundle_id in the config")
            open_url = lambda url: ios.write_route_file(  # noqa: E731
                udid, cfg.app.bundle_id, route_file, url
            )
        else:
            open_url = lambda url: ios.open_url(udid, url, cfg.app.name)  # noqa: E731
    else:
        existing_serial = android.find_running_serial(device.identifier)
        if existing_serial:
            print(f"Emulator {device.identifier} already running as {existing_serial}, reusing it.")
            identifier = existing_serial
            was_running = True
        else:
            print(f"Booting emulator {device.identifier}...")
            android.boot(device.identifier)
            identifier = android.wait_for_serial()
            print(f"Emulator ready as {identifier}")
            was_running = False
        android.force_portrait(identifier, device.identifier)
        take_screenshot = lambda dest: android.screenshot(identifier, dest)  # noqa: E731
        open_url = lambda url: android.open_url(identifier, url)  # noqa: E731
        package = cfg.app.android_package_name

        def accept_dialog() -> str | None:
            # A window other than the app's has focus: a system dialog.
            focus = prepare.android_focus(identifier)
            if not package or not focus or focus == package:
                return None
            return prepare.accept_android_dialog(identifier) or f"(unknown dialog: {focus})"

    flutter_proc = None
    try:
        prep = cfg.auto_capture.prepare
        if prep.grant or prep.location or prep.status_bar:
            _prepare_device(cfg, device, identifier)
        print(f"Launching {cfg.app.name} (flutter run)... this can take a minute")
        flutter_proc, log_path = flutter_app.launch(cfg.app.flutter_dir, identifier)
        flutter_app.wait_until_ready(log_path)
        if warmup_delay > 0:
            print(
                f"  warming up {warmup_delay:.0f}s after launch "
                "(splash/bootstrap before first shot)..."
            )
            time.sleep(warmup_delay)
        if device.kind == "android":
            android.force_portrait(identifier, device.identifier)
        yield take_screenshot, open_url, accept_dialog
    finally:
        if flutter_proc:
            flutter_app.stop(flutter_proc)
        if was_running:
            print(f"Leaving {device.identifier} running (it was already open).")
        else:
            print(f"Shutting down {device.identifier}...")
            if device.kind == "ios":
                ios.shutdown(identifier)
            else:
                android.kill(identifier)


def _prepare_device(cfg: StudioConfig, device: DeviceConfig, identifier: str) -> None:
    """Grants, location and status bar before the app's first frame. Permissions
    can only be granted to an installed app, so a first run on a fresh device
    installs it with one extra launch."""
    prep = cfg.auto_capture.prepare
    if device.kind == "ios":
        app_id = cfg.app.bundle_id
        installed = lambda: prepare.ios_app_installed(identifier, app_id)  # noqa: E731
    else:
        app_id = cfg.app.android_package_name
        installed = lambda: prepare.android_app_installed(identifier, app_id)  # noqa: E731
    if prep.grant and not app_id:
        print("  WARNING: auto_capture.prepare.grant needs app.bundle_id / app.android_package_name")
    elif prep.grant and not installed():
        print(f"  {cfg.app.name} isn't installed here yet: installing it first, so its permissions can be granted")
        proc, log_path = flutter_app.launch(cfg.app.flutter_dir, identifier)
        try:
            flutter_app.wait_until_ready(log_path)
        finally:
            flutter_app.stop(proc)
    print("  preparing the device (permissions, location, status bar)")
    if device.kind == "ios":
        prepare.prepare_ios(identifier, app_id, prep)
    else:
        prepare.prepare_android(identifier, app_id, prep)
