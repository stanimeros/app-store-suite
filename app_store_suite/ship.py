from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .config import parse_dotenv


class ShipError(RuntimeError):
    pass


def _require(cmd: str, hint: str = "") -> None:
    if shutil.which(cmd) is None:
        raise ShipError(f"'{cmd}' not found on PATH" + (f" ({hint})" if hint else ""))


def _require_on(env: dict, cmd: str, hint: str = "") -> None:
    if shutil.which(cmd, path=env.get("PATH")) is None:
        raise ShipError(f"'{cmd}' not found on PATH" + (f" ({hint})" if hint else ""))


def _run(cmd: list[str], cwd: Path, env: dict | None = None) -> None:
    result = subprocess.run(cmd, cwd=cwd, env=env)
    if result.returncode != 0:
        raise ShipError(f"command failed ({result.returncode}): {' '.join(cmd)}")


_VERSION_RE = re.compile(r"^version:\s*(\d+)\.(\d+)\.(\d+)\+(\d+)\s*$")


def bump_version(project_dir: Path) -> tuple[str, str]:
    """Bumps pubspec.yaml's PATCH and +BUILD together, e.g. 1.0.6+9 -> 1.0.7+10."""
    pubspec = project_dir / "pubspec.yaml"
    if not pubspec.exists():
        raise ShipError(f"no pubspec.yaml at {pubspec}")

    lines = pubspec.read_text().splitlines(keepends=True)
    for i, line in enumerate(lines):
        m = _VERSION_RE.match(line.rstrip("\n"))
        if m:
            major, minor, patch, build = (int(x) for x in m.groups())
            old = f"{major}.{minor}.{patch}+{build}"
            new = f"{major}.{minor}.{patch + 1}+{build + 1}"
            lines[i] = f"version: {new}\n"
            pubspec.write_text("".join(lines))
            return old, new

    raise ShipError(f"could not find a 'version: X.Y.Z+B' line in {pubspec}")


# Action calls the `init`-generated Fastfile ships commented out. If a lane still
# contains these verbatim, `fastlane` will run it and exit 0 without having built or
# uploaded anything — so callers can't tell a real ship from a no-op stub by the
# fastlane exit code alone.
_STUB_MARKERS = {
    "ios": ('build_app(scheme: "Runner")', "upload_to_testflight"),
    "android": ('gradle(task: "bundle", build_type: "Release")', 'upload_to_play_store(track: "internal")'),
}


def _lane_is_stub(project_dir: Path, platform: str) -> bool:
    fastfile = project_dir / "fastlane" / "Fastfile"
    if not fastfile.exists():
        return False
    text = fastfile.read_text()
    return any(f"# {marker}" in text for marker in _STUB_MARKERS.get(platform, ()))


# Placeholder values `init`-generated Fastfiles ship in place of real credentials.
# If these are still present, fastlane will run for real and fail deep inside a
# Play/App Store Connect API call instead of at a clean, obvious checkpoint.
_PLACEHOLDER_CREDENTIAL_MARKERS = (
    "your-service-account.json",
    "TODO_ASC_KEY_ID",
    "TODO_ASC_ISSUER_ID",
)


def _missing_credentials(project_dir: Path) -> list[str]:
    fastfile = project_dir / "fastlane" / "Fastfile"
    if not fastfile.exists():
        return []
    text = fastfile.read_text()
    return [marker for marker in _PLACEHOLDER_CREDENTIAL_MARKERS if marker in text]


# macOS still ships Ruby 2.6 at /usr/bin, which can't run current fastlane or
# the bundler a modern Gemfile.lock asks for. A login shell (`bash -lc`) or an
# agent's shell often has only that one on PATH even when Homebrew's Ruby is
# installed, so `bundle install` fails before anything is built.
_SYSTEM_RUBY_BINS = {"/usr/bin", "/System/Library/Frameworks/Ruby.framework/Versions/Current/usr/bin"}
_HOMEBREW_RUBY_BINS = ("/opt/homebrew/opt/ruby/bin", "/usr/local/opt/ruby/bin")


def _ruby_env() -> dict:
    """The environment for bundle/fastlane: Homebrew's Ruby (and its gem bin dir)
    first on PATH when the only `bundle` found is the macOS system one."""
    env = os.environ.copy()
    bundle = shutil.which("bundle", path=env.get("PATH"))
    if bundle and str(Path(bundle).parent) not in _SYSTEM_RUBY_BINS:
        return env
    for ruby_bin in _HOMEBREW_RUBY_BINS:
        ruby = Path(ruby_bin) / "ruby"
        if not ruby.exists():
            continue
        dirs = [ruby_bin]
        try:
            gem_bin = subprocess.run(
                [str(ruby), "-e", "print Gem.bindir"], capture_output=True, text=True, check=True
            ).stdout.strip()
            if gem_bin:
                dirs.append(gem_bin)
        except (OSError, subprocess.CalledProcessError):
            pass
        env["PATH"] = os.pathsep.join(dirs + [env.get("PATH", "")])
        print(f"Using Homebrew Ruby at {ruby_bin} (the system Ruby can't run fastlane)", file=sys.stderr)
        return env
    return env


def _run_tee(cmd: list[str], cwd: Path, env: dict) -> tuple[int, str]:
    """Runs cmd with its output shown live as usual, and also returns it."""
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", bufsize=1,
    )
    lines = []
    assert proc.stdout is not None
    for line in proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        lines.append(line)
    return proc.wait(), "".join(lines)


# altool's own verdict on a TestFlight upload. fastlane counts any "ERROR:"
# line altool prints as a failure, and altool (Xcode 26+) regularly logs a
# harmless "ERROR: [ContentDelivery.Uploader...] Failed to create URL for
# 'CDUploaderStateInfoResumeFilePath'" right before reporting this — so the
# lane exits 1 although the build reached App Store Connect.
_ALTOOL_SUCCESS = "UPLOAD SUCCEEDED with no errors"
_ALTOOL_ERROR = re.compile(r"\[altool\].*?ERROR:\s*(.+)")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class UploadedWithErrors(ShipError):
    """fastlane failed, but altool had already reported the upload as succeeded."""

    def __init__(self, noise: list[str]):
        self.noise = noise
        super().__init__("uploaded, but fastlane failed on altool's log lines")


def _fastlane(project_dir: Path, platform: str, lane: str) -> None:
    env = _ruby_env()
    _require_on(env, "bundle", "gem install bundler")
    if not (project_dir / "Gemfile").exists():
        raise ShipError(
            f"no Gemfile at {project_dir} — run `appstoresuite init` to scaffold one, "
            "or add one yourself with `gem \"fastlane\"` in it"
        )
    missing = _missing_credentials(project_dir)
    if missing:
        raise ShipError(
            "fastlane/Fastfile still has placeholder credentials ("
            + ", ".join(missing)
            + ") — fill in ANDROID_PACKAGE_NAME/IOS_BUNDLE_ID/PLAY_JSON_KEY/ASC_KEY_ID/"
            "ASC_ISSUER_ID/ASC_KEY_PATH at the top of fastlane/Fastfile before shipping"
        )
    check = subprocess.run(["bundle", "check"], cwd=project_dir, env=env, capture_output=True)
    if check.returncode != 0:
        _run(["bundle", "install"], cwd=project_dir, env=env)
    cmd = ["bundle", "exec", "fastlane", platform, lane]
    code, output = _run_tee(cmd, cwd=project_dir, env=env)
    if code == 0:
        return
    plain = _ANSI.sub("", output)
    if platform == "ios" and _ALTOOL_SUCCESS in plain:
        raise UploadedWithErrors(sorted({m.group(1).strip() for m in _ALTOOL_ERROR.finditer(plain)}))
    raise ShipError(f"command failed ({code}): {' '.join(cmd)}")


# Default App Store Connect locale `deliver`/`pilot` fall back to — matches
# StudioConfig.ios_locale's own "en" -> "en-US" default.
_DEFAULT_IOS_LOCALE = "en-US"


def _require_release_notes(project_dir: Path) -> None:
    """TestFlight builds need "what's new" copy for testers — require it to already
    be filled in at fastlane/metadata/ios/<locale>/release_notes.txt (the same file
    `deliver` uploads for App Store release notes) rather than shipping a build
    testers see with stale or blank notes."""
    release_notes = (
        project_dir / "fastlane" / "metadata" / "ios" / _DEFAULT_IOS_LOCALE / "release_notes.txt"
    )
    if not release_notes.exists() or not release_notes.read_text().strip():
        raise ShipError(
            f"{release_notes} is missing or empty — fill in what's new for this build "
            "before shipping to TestFlight"
        )


def ship_ios(project_dir: Path, lane: str = "ship_testflight") -> bool:
    """Builds the ipa and uploads it to TestFlight via `fastlane ios <lane>`.

    Returns False if the lane still looks like the unfilled `init` stub (fastlane
    ran and exited 0, but the build/upload steps are commented out and nothing
    was actually shipped).
    """
    _require("flutter")
    _require_release_notes(project_dir)
    try:
        _fastlane(project_dir, "ios", lane)
    except UploadedWithErrors as exc:
        print(
            "\nfastlane exited with an error, but altool reported "
            f"'{_ALTOOL_SUCCESS}', so the build is on App Store Connect. "
            "Any steps after the upload in the lane did not run. "
            "altool's error lines (harmless here):",
            file=sys.stderr,
        )
        for line in exc.noise or ["(none captured)"]:
            print(f"  {line}", file=sys.stderr)
    return not _lane_is_stub(project_dir, "ios")


def ship_android(project_dir: Path, lane: str = "ship_internal") -> bool:
    """Builds the App Bundle and uploads it to internal testing via `fastlane android <lane>`.

    Returns False if the lane still looks like the unfilled `init` stub (fastlane
    ran and exited 0, but the build/upload steps are commented out and nothing
    was actually shipped).
    """
    _require("flutter")
    _fastlane(project_dir, "android", lane)
    return not _lane_is_stub(project_dir, "android")


VENDORED_ARB_TRANSLATE = Path(__file__).parent.parent / "vendor" / "arb_translate"


def translate_arb(project_dir: Path, activate_source: str | Path | None = None) -> None:
    """Translates missing ARB strings with arb_translate, then regenerates l10n classes.

    Requires ARB_TRANSLATE_API_KEY in the environment or a .env file in project_dir.
    arb_translate itself is vendored with app-store-suite (vendor/arb_translate) and
    activated automatically the first time it's needed — pass activate_source to use
    a different fork instead (an absolute path, or one relative to project_dir).
    """
    import os

    env = os.environ.copy()
    env["PATH"] = f"{env.get('PATH', '')}:{Path.home() / '.pub-cache' / 'bin'}"

    for key, value in parse_dotenv(project_dir / ".env").items():
        env.setdefault(key, value)

    if not env.get("ARB_TRANSLATE_API_KEY"):
        raise ShipError("ARB_TRANSLATE_API_KEY is not set (add it to .env or export it)")

    if shutil.which("arb_translate") is None:
        source = Path(activate_source) if activate_source else VENDORED_ARB_TRANSLATE
        if not source.is_absolute():
            source = project_dir / source
        if not source.exists():
            raise ShipError(f"arb_translate source not found at {source}")
        _run(
            ["dart", "pub", "global", "activate", "--source", "path", str(source)],
            cwd=project_dir, env=env,
        )

    _run(["arb_translate"], cwd=project_dir, env=env)
    _run(["flutter", "pub", "get"], cwd=project_dir, env=env)
    _run(["flutter", "gen-l10n"], cwd=project_dir, env=env)
