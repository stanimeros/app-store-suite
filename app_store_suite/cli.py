from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import ai_titles
from . import backgrounds
from . import creative_assets
from . import devices as devices_mod
from . import ship
from . import titles_store
from .autocapture import run_auto_capture
from .capture import android
from .compose import compose_all
from .config import load_config
from .feature_graphic import generate_feature_graphic
from .frames import fetch as frames_fetch
from .gem_patches import apply_known_patches
from .icons import generate_play_store_icon
from .init import scaffold_project
from . import push as push_mod
from . import store_listing
from .store_listing import fetch_current_listing, generate_store_listing
from .validate import validate_all

DEFAULT_SYSTEM_IMAGE = "system-images;android-37.0;google_apis_playstore_ps16k;arm64-v8a"
DEFAULT_DEVICE_PROFILE = {"phone": "pixel_6", "tablet": "pixel_tablet"}


def cmd_init(args: argparse.Namespace) -> None:
    project_dir = Path(args.project_dir) if args.project_dir else Path.cwd()
    config_path = Path(args.config) if args.config else None
    result = scaffold_project(project_dir, config_path=config_path, app_name=args.name, force=args.force)

    for path in result.created:
        print(f"  created  {path}")
    for path in result.skipped:
        print(f"  skipped  {path} (already exists, use --force to overwrite)")

    print(
        "\nNext steps:\n"
        "  - Fill in app_store_suite.yaml (devices, icon_source, credentials as needed)\n"
        "  - Add flutter_localizations + intl to pubspec.yaml and set `generate: true` "
        "under the flutter: section, if not already there\n"
        "  - Merge pubspec_additions.yaml into pubspec.yaml (Crashlytics/Analytics/"
        "dependency_validator/license_checker), then `flutter pub get`\n"
        "  - Copy .env.example to .env and fill in ARB_TRANSLATE_API_KEY / OPENAI_API_KEY\n"
        "  - Run `fastlane init` inside fastlane/ to wire up real Apple/Google credentials, "
        "then fill in the ship_testflight/ship_internal lanes in fastlane/Fastfile "
        "(validate_deps is ready to go once dependency_validator/license_checker are in "
        "pubspec.yaml)\n"
        "  - For auto-capture: fill in lib/debug/screenshot_router.dart's TODOs (it has full "
        "instructions in its own doc comment, including two gotchas worth reading before you "
        "start: a splash-screen navigation race, and network images not being loaded yet when "
        "a shot is captured), then wire it into MaterialApp and set app.deep_link_scheme + "
        "shots: in app_store_suite.yaml"
    )


def cmd_setup(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)

    print("Checking Android SDK tools...")
    try:
        existing = set(android.list_avds())
        print(f"  found AVDs: {sorted(existing) or '(none)'}")
    except Exception as exc:  # noqa: BLE001
        print(f"  WARNING: could not list AVDs ({exc})")
        existing = set()

    for key, device in cfg.devices.items():
        if device.kind == "android" and device.identifier not in existing:
            profile = DEFAULT_DEVICE_PROFILE[devices_mod.device_class(device)]
            print(f"  creating missing AVD '{device.identifier}' for device '{key}' (profile '{profile}')...")
            android.create_avd(device.identifier, DEFAULT_SYSTEM_IMAGE, profile)
            print(f"  created '{device.identifier}'")

    print("\nPrefetching device frames...")
    needed = set()
    for device in cfg.devices.values():
        spec = devices_mod.resolve_frame(device)
        if spec.frame_file:
            needed.add(spec.frame_file)
        else:
            print(f"  no frameit-frames match for '{device.identifier}'; will use procedural frame")
    fetched = frames_fetch.prefetch(needed)
    print(f"  cache dir: {frames_fetch.cache_dir()}")
    print(f"  newly fetched: {fetched or '(all cached already)'}")

    print("\nApplying known fastlane bug patches (see README's \"Fastlane patches\" notes)...")
    for line in apply_known_patches(cfg.app.flutter_dir):
        print(f"  {line}")

    print("\nSetup complete.")


def cmd_auto_capture(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    run_auto_capture(
        cfg,
        only_device=args.device,
        render_delay=args.render_delay,
        warmup_delay=args.warmup_delay,
        lang=args.lang,
        variant=args.variant,
        device_pause=args.device_pause,
        shot_ids=args.shot.split(",") if args.shot else None,
    )


def cmd_ab_test(args: argparse.Namespace) -> None:
    from . import ab_test

    cfg = load_config(args.config)
    if args.list:
        for exp in ab_test.list_tests(cfg):
            a = exp["attributes"]
            print(f"{a['name']}: {a.get('state')} ({a.get('trafficProportion')}% traffic)")
        return
    if not args.name:
        raise SystemExit("--name is required")
    if args.screenshots:
        langs = args.lang.split(",") if args.lang else cfg.languages
        ab_test.create_test(cfg, args.name, args.treatment, Path(args.screenshots), args.traffic, langs)
    if args.start:
        exp = ab_test.start_test(cfg, args.name)
        print(f"Started '{args.name}': {exp['attributes'].get('state')}")
    elif args.screenshots:
        print(f"Ready. Start it once the version is live: ab-test --name {args.name!r} --start")


def cmd_compose(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    if args.variant:
        cfg.active_variant = cfg.variant(args.variant)
    elif cfg.auto_capture.variants:
        cfg.active_variant = cfg.auto_capture.variants[0]
        print(f"Composing variant '{cfg.active_variant.id}' (the first; pick one with --variant)")
    langs = [args.lang] if args.lang else cfg.languages
    for lang in langs:
        outputs = compose_all(cfg, lang, only_device=args.device)
        print(
            f"\n[{lang}] {len(outputs)} store screenshot(s) written to "
            f"{cfg.ios_screenshots_dir(lang)} and {cfg.android_images_dir(lang)}"
        )


def cmd_generate_bgs(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    device_key = args.device or next(iter(cfg.devices))
    lang = args.lang or cfg.default_language
    shot_ids = args.shot.split(",") if args.shot else None

    written = backgrounds.generate_backgrounds(cfg, device_key, lang, shot_ids)
    print(f"\n{len(written)} background(s) written to set{backgrounds.available_sets(cfg)[-1]}.")
    print("Review them under fastlane/appstoresuite/backgrounds/shots/, then run "
          "'appstoresuite bg-pick' to choose a set per shot.")


def cmd_bg_pick(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)

    if args.list:
        choices = backgrounds.load_choices(cfg)
        sets = backgrounds.available_sets(cfg)
        print(f"Available sets: {', '.join(str(s) for s in sets) or '(none — run generate-bgs first)'}")
        print("Current per-shot choices:")
        if not choices:
            print("  (none — every shot will be skipped by `compose` until one is picked)")
        for shot_id, set_number in sorted(choices.items()):
            print(f"  {shot_id}: set{set_number}")
        return

    if not args.shot:
        raise SystemExit("--shot is required (unless using --list)")

    if args.clear:
        backgrounds.clear_choice(cfg, args.shot)
        print(f"Cleared background choice for '{args.shot}' (compose will skip it until a new one is picked)")
        return

    if args.set is None:
        raise SystemExit("--set is required (unless using --clear or --list)")

    backgrounds.save_choice(cfg, args.shot, args.set)
    print(f"'{args.shot}' will now use background set{args.set} on next compose")


def cmd_store_icon(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    dest = generate_play_store_icon(cfg)
    print(f"Play Store icon (512x512) written to {dest}")


def cmd_feature_graphic(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    lang = args.lang or cfg.default_language
    headline = args.headline or f"{cfg.app.name}"
    # Falls back to the already-drafted Play short description rather than leaving
    # the graphic subtitle-less by default — an empty subtitle is easy to miss
    # (nothing errors, the graphic just renders with one less line of copy) and
    # wastes space on the one asset most likely to be a store's very first
    # impression. Pass --subtitle explicitly to override.
    subtitle = args.subtitle or store_listing.read_field(cfg, lang, "play_short_description")
    if not subtitle:
        print(
            "Warning: no --subtitle given and no play_short_description drafted yet for "
            f"'{lang}' — feature graphic will have no subtitle line."
        )
    bg_image_path = backgrounds.resolve_fg_background_path(cfg)
    if bg_image_path is None:
        print(
            "No AI-generated background picked (run 'appstoresuite generate-fg-bg' then "
            "'appstoresuite fg-bg-pick') — using the plain style.background_color fill."
        )
    dest = generate_feature_graphic(cfg, lang, headline, subtitle, bg_image_path=bg_image_path)
    print(f"Feature graphic written to {dest}")


def _creative_kinds(args: argparse.Namespace) -> list[str]:
    return list(creative_assets.KINDS) if args.kind in (None, "all") else [args.kind]


def cmd_creative_assets(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    langs = args.lang.split(",") if args.lang else cfg.languages
    for kind_name in _creative_kinds(args):
        bg = creative_assets.resolve_bg(cfg, kind_name)
        if bg is None:
            print(f"No {kind_name} background picked (generate-creative-bg + creative-bg-pick) — plain background_color fill.")
        for lang in langs:
            title, subtitle = creative_assets.read_copy(cfg, lang, kind_name)
            dest = creative_assets.render(cfg, lang, kind_name, title, subtitle, bg)
            print(f"{lang} {kind_name} written to {dest}")


def cmd_generate_creative_bg(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    for kind_name in _creative_kinds(args):
        dest = creative_assets.generate_bg(cfg, kind_name)
        print(f"{kind_name} background written to {dest}")
    print("Review, then run 'appstoresuite creative-bg-pick --kind <kind> --set <n>'.")


def cmd_creative_bg_pick(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    for kind_name in _creative_kinds(args):
        if args.list:
            print(f"{kind_name}: sets {creative_assets.bg_sets(cfg, kind_name) or 'none'}, "
                  f"chosen {creative_assets.load_bg_choice(cfg, kind_name)}")
        elif args.clear:
            creative_assets.save_bg_choice(cfg, kind_name, None)
            print(f"{kind_name}: background choice cleared")
        elif args.set is None:
            raise SystemExit("--set is required (unless using --clear or --list)")
        else:
            creative_assets.save_bg_choice(cfg, kind_name, args.set)
            print(f"{kind_name}: will use background set{args.set}")


def cmd_push_creative(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    langs = args.lang.split(",") if args.lang else cfg.languages
    creative_assets.push(cfg, langs, _creative_kinds(args), attach=args.attach)
    if args.attach:
        print("Attached to the editable version: they go to App Review when that version is submitted.")
    else:
        print("Uploaded to the Asset Library only (use --attach to put them on the editable version).")


def cmd_generate_fg_bg(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    dest = backgrounds.generate_feature_graphic_background(cfg)
    print(f"\nFeature graphic background written to {dest}.")
    print("Review it, then run 'appstoresuite fg-bg-pick --set <n>' to use it.")


def cmd_fg_bg_pick(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)

    if args.list:
        sets = backgrounds.fg_available_sets(cfg)
        chosen = backgrounds.load_fg_choice(cfg)
        print(f"Available sets: {', '.join(str(s) for s in sets) or '(none — run generate-fg-bg first)'}")
        print(f"Current choice: set{chosen}" if chosen is not None else "Current choice: (none — feature-graphic will use the plain background_color fill)")
        return

    if args.clear:
        backgrounds.clear_fg_choice(cfg)
        print("Cleared feature graphic background choice (feature-graphic will use the plain background_color fill)")
        return

    if args.set is None:
        raise SystemExit("--set is required (unless using --clear or --list)")

    backgrounds.save_fg_choice(cfg, args.set)
    print(f"Feature graphic will now use background set{args.set} on next 'feature-graphic'")


def cmd_store_listing(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    lang = args.lang or cfg.default_language
    dests = generate_store_listing(cfg, lang)
    print(f"Store listing 'proposed' copy written to {len(dests)} file(s):")
    for path in dests:
        print(f"  {path}")


def cmd_fetch_listing(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    lang = args.lang or cfg.default_language
    dests = fetch_current_listing(cfg, lang)
    print(f"Store listing 'current' copy fetched into {len(dests)} file(s) (committed as baseline):")
    for path in dests:
        print(f"  {path}")


def cmd_translate_titles(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    source_titles = titles_store.load_titles(cfg, args.from_lang)
    if not source_titles:
        print(f"No titles found for '{args.from_lang}' at {cfg.titles_path(args.from_lang)}")
        return

    print(f"Translating {len(source_titles)} shot title(s) from {args.from_lang} -> {args.to_lang}...")
    translated = ai_titles.translate_titles(source_titles, cfg.app.name, args.from_lang, args.to_lang)

    dest = cfg.titles_path(args.to_lang)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(translated, indent=2, ensure_ascii=False))
    print(f"Wrote {len(translated)} translated title(s) to {dest}")


def _resolve_project_dir(args: argparse.Namespace) -> Path:
    """--project-dir wins if given; otherwise derive from --config's flutter_dir;
    otherwise fall back to the current directory (if it looks like a Flutter project)."""
    if args.project_dir:
        return Path(args.project_dir)
    if args.config:
        return load_config(args.config).app.flutter_dir
    cwd = Path.cwd()
    if (cwd / "pubspec.yaml").exists():
        return cwd
    raise SystemExit(
        "Couldn't determine the project directory: pass --project-dir, pass --config, "
        "or run this from a Flutter project root (containing pubspec.yaml)."
    )


def cmd_bump_version(args: argparse.Namespace) -> None:
    old, new = ship.bump_version(_resolve_project_dir(args))
    print(f"Bumped version: {old} -> {new}")


def cmd_ship_ios(args: argparse.Namespace) -> None:
    shipped = ship.ship_ios(_resolve_project_dir(args), lane=args.lane)
    if shipped:
        print("Uploaded to TestFlight.")
    else:
        print(
            "fastlane ran 'ios ship_testflight' successfully, but its build_app/"
            "upload_to_testflight steps are still commented out — nothing was actually "
            "built or uploaded. Fill in fastlane/Fastfile to make this lane do real work."
        )


def cmd_ship_android(args: argparse.Namespace) -> None:
    shipped = ship.ship_android(_resolve_project_dir(args), lane=args.lane)
    if shipped:
        print("Uploaded to Play Store internal testing.")
    else:
        print(
            "fastlane ran 'android ship_internal' successfully, but its gradle/"
            "upload_to_play_store steps are still commented out — nothing was actually "
            "built or uploaded. Fill in fastlane/Fastfile to make this lane do real work."
        )


def cmd_translate_arb(args: argparse.Namespace) -> None:
    ship.translate_arb(_resolve_project_dir(args), activate_source=args.activate_source)
    print("ARB strings translated and l10n classes regenerated.")


_PUSH_FUNCS = {
    ("android", "metadata"): push_mod.push_android_metadata,
    ("android", "screenshots"): push_mod.push_android_screenshots,
    ("android", "images"): push_mod.push_android_images,
    ("ios", "metadata"): push_mod.push_ios_metadata,
    ("ios", "screenshots"): push_mod.push_ios_screenshots,
    # No ("ios", "images") — App Store Connect has no feature-graphic/icon
    # upload slot like Play does; the app icon ships inside the binary and
    # "images" here means Play's separate icon + feature graphic assets.
}


def cmd_validate(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    langs = args.lang.split(",") if args.lang else None
    issues = validate_all(cfg, langs)
    if not issues:
        print("No issues found.")
        return
    for issue in issues:
        print(f"  {'ERROR' if issue.kind == 'limit' else 'WARN '} {issue}")
    limit_issues = [i for i in issues if i.kind == "limit"]
    if limit_issues:
        raise SystemExit(f"{len(limit_issues)} field(s) over their character limit.")


def cmd_push(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    platforms = ["android", "ios"] if args.platform == "both" else [args.platform]
    targets = ["metadata", "screenshots", "images"] if args.what == "all" else [args.what]
    langs = args.lang.split(",") if args.lang else None

    if "metadata" in targets:
        issues = validate_all(cfg, langs)
        limit_issues = [i for i in issues if i.kind == "limit"]
        if limit_issues:
            for issue in limit_issues:
                print(f"  ERROR {issue}")
            raise SystemExit(
                f"{len(limit_issues)} field(s) over their character limit — fix before pushing metadata "
                "(or rerun with --what screenshots,images to skip metadata)."
            )
        for issue in issues:
            if issue.kind == "duplicate":
                print(f"  WARN {issue}")

    for platform in platforms:
        for target in targets:
            func = _PUSH_FUNCS.get((platform, target))
            if func is None:
                continue  # e.g. ("ios", "images") — not applicable, see _PUSH_FUNCS
            print(f"Pushing {platform} {target}...")
            func(cfg, langs=langs)
    print("Done.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="appstoresuite", description="Store-asset automation for Flutter apps")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser(
        "init", help="Scaffold a new project: app_store_suite.yaml, l10n.yaml, .env.example, fastlane skeleton"
    )
    p_init.add_argument("--project-dir", help="Flutter project root to scaffold into (default: current directory)")
    p_init.add_argument("--config", help="Where to write the config (default: <project-dir>/app_store_suite.yaml)")
    p_init.add_argument(
        "--name",
        help="App name to fill into the generated config/ARB template. "
        "Defaults to pubspec.yaml's `name:`, title-cased.",
    )
    p_init.add_argument("--force", action="store_true", help="Overwrite files that already exist")
    p_init.set_defaults(func=cmd_init)

    p_setup = sub.add_parser("setup", help="Verify tooling, create missing Android AVDs, prefetch device frames")
    p_setup.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_setup.set_defaults(func=cmd_setup)

    p_auto = sub.add_parser(
        "auto-capture",
        help="Unattended capture: opens each configured shot's deep link and screenshots it, no navigation needed",
    )
    p_auto.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_auto.add_argument("--device", help="Only capture this device key from the config")
    p_auto.add_argument(
        "--render-delay",
        type=float,
        default=None,
        help="Seconds to wait after opening a deep link before screenshotting (give network "
        "images, animations, and async data time to settle). Defaults to auto_capture.render_delay "
        "in the config (6 if unset).",
    )
    p_auto.add_argument(
        "--warmup-delay",
        type=float,
        default=None,
        help="Seconds to wait after flutter run reports ready, before the first deep link "
        "(splash/bootstrap). Defaults to auto_capture.warmup_delay in the config (0 if unset).",
    )
    p_auto.add_argument(
        "--lang",
        help="For apps whose deep-link routes switch the in-app language per capture (e.g. "
        "shot routes ending in ?lang=el): saves raw screenshots under raw/<lang>/<device>/ "
        "instead of the shared raw/<device>/, and suggested titles against this language "
        "instead of the config's default. Comma-separated for multiple languages in one "
        "run (e.g. --lang en,el) — each device is only booted/launched once and captures "
        "every listed language back-to-back before moving to the next device.",
    )
    p_auto.add_argument(
        "--variant",
        help="Only capture this auto_capture.variants id (default: every variant, one after another "
        "in the same app session)",
    )
    p_auto.add_argument(
        "--device-pause",
        type=float,
        default=None,
        help="Seconds to wait between devices. Defaults to auto_capture.device_pause (0 if unset).",
    )
    p_auto.add_argument("--shot", help="Only these shot ids, comma-separated (e.g. to retake one)")
    p_auto.set_defaults(func=cmd_auto_capture)

    p_ab = sub.add_parser(
        "ab-test",
        help="App Store Product Page Optimization: a test whose treatment uses other screenshots "
        "(e.g. a light set). Play's experiments have no API: use Play Console for those.",
    )
    p_ab.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file")
    p_ab.add_argument("--name", help="Test name (reused while it's still a draft)")
    p_ab.add_argument("--treatment", default="B", help="Treatment name (default B)")
    p_ab.add_argument(
        "--screenshots",
        help="Folder with <lang or locale>/*.png composed iOS screenshots for the treatment "
        "(e.g. fastlane/screenshots-light/ios)",
    )
    p_ab.add_argument("--lang", help="Languages, comma-separated (default: all configured)")
    p_ab.add_argument("--traffic", type=int, default=50, help="Percent of visitors in the test (default 50)")
    p_ab.add_argument("--start", action="store_true", help="Start the test (the version must be live)")
    p_ab.add_argument("--list", action="store_true", help="List the app's tests")
    p_ab.set_defaults(func=cmd_ab_test)

    p_compose = sub.add_parser("compose", help="Frame + brand raw screenshots into store-ready images")
    p_compose.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_compose.add_argument("--device", help="Only compose this device key from the config")
    p_compose.add_argument("--lang", help="Only compose this language (defaults to all configured languages)")
    p_compose.add_argument(
        "--variant",
        help="Compose this auto_capture.variants set (its raw/<variant>/ captures and background_set). "
        "Defaults to the first variant when the config has any.",
    )
    p_compose.set_defaults(func=cmd_compose)

    p_generate_bgs = sub.add_parser(
        "generate-bgs",
        help="Generate AI background images per shot via the OpenAI images API (requires OPENAI_API_KEY)",
    )
    p_generate_bgs.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_generate_bgs.add_argument("--device", help="Device key whose raw screenshots to use as the visual reference (defaults to the first configured device)")
    p_generate_bgs.add_argument("--lang", help="Language whose raw screenshots to use (defaults to the first configured language)")
    p_generate_bgs.add_argument("--shot", help="Comma-separated shot ids to generate (defaults to all shots)")
    p_generate_bgs.set_defaults(func=cmd_generate_bgs)

    p_bg_pick = sub.add_parser(
        "bg-pick",
        help="Choose which generated background set a shot should use on future composes",
    )
    p_bg_pick.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_bg_pick.add_argument("--shot", help="Shot id to set/clear (required unless --list)")
    p_bg_pick.add_argument("--set", type=int, help="Background set number to use for this shot")
    p_bg_pick.add_argument("--clear", action="store_true", help="Remove this shot's background choice (compose will skip it until a new one is picked)")
    p_bg_pick.add_argument("--list", action="store_true", help="List available sets and current per-shot choices")
    p_bg_pick.set_defaults(func=cmd_bg_pick)

    p_icon = sub.add_parser("store-icon", help="Generate the 512x512 Play Store app icon")
    p_icon.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_icon.set_defaults(func=cmd_store_icon)

    p_fg = sub.add_parser("feature-graphic", help="Generate the 1024x500 Play Store feature graphic")
    p_fg.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_fg.add_argument("--lang", help="Language folder to write into (defaults to the first configured language)")
    p_fg.add_argument("--headline", help="Override the headline text (defaults to app name)")
    p_fg.add_argument("--subtitle", help="Optional subtitle text shown below the headline")
    p_fg.set_defaults(func=cmd_feature_graphic)

    p_generate_fg_bg = sub.add_parser(
        "generate-fg-bg",
        help="Generate an AI background image for the feature graphic via the OpenAI images API "
        "(requires OPENAI_API_KEY), using the app icon as the visual reference",
    )
    p_generate_fg_bg.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_generate_fg_bg.set_defaults(func=cmd_generate_fg_bg)

    p_fg_bg_pick = sub.add_parser(
        "fg-bg-pick",
        help="Choose which generated feature graphic background set to use on future 'feature-graphic' runs",
    )
    p_fg_bg_pick.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_fg_bg_pick.add_argument("--set", type=int, help="Background set number to use")
    p_fg_bg_pick.add_argument("--clear", action="store_true", help="Remove the feature graphic background choice (falls back to the plain background_color fill)")
    p_fg_bg_pick.add_argument("--list", action="store_true", help="List available sets and the current choice")
    p_fg_bg_pick.set_defaults(func=cmd_fg_bg_pick)

    p_listing = sub.add_parser(
        "store-listing", help="Draft 'proposed' Google Play / App Store listing copy via the claude CLI"
    )
    p_listing.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_listing.add_argument("--lang", help="Language folder to write into (defaults to the first configured language)")
    p_listing.set_defaults(func=cmd_store_listing)

    p_fetch_listing = sub.add_parser(
        "fetch-listing",
        help="Fetch the currently-live listing copy from App Store Connect / Play Console into 'current'",
    )
    p_fetch_listing.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_fetch_listing.add_argument("--lang", help="Language to fetch (defaults to the first configured language)")
    p_fetch_listing.set_defaults(func=cmd_fetch_listing)

    p_translate = sub.add_parser(
        "translate-titles", help="Translate one language's shot titles/subtitles into another via the claude CLI"
    )
    p_translate.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_translate.add_argument("--from", dest="from_lang", required=True, help="Source language code, e.g. en")
    p_translate.add_argument("--to", dest="to_lang", required=True, help="Target language code, e.g. el")
    p_translate.set_defaults(func=cmd_translate_titles)

    def _add_project_dir_args(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--project-dir",
            help="Flutter project root. Defaults to --config's flutter_dir, or the "
            "current directory if it contains pubspec.yaml.",
        )
        p.add_argument(
            "--config",
            help="Path to app_store_suite.yaml — used only to derive --project-dir from "
            "its flutter_dir if --project-dir isn't passed directly",
        )

    p_bump = sub.add_parser("bump-version", help="Bump pubspec.yaml's PATCH and +BUILD together")
    _add_project_dir_args(p_bump)
    p_bump.set_defaults(func=cmd_bump_version)

    p_ship_ios = sub.add_parser(
        "ship-ios", help="Build the ipa and upload to TestFlight via `fastlane ios <lane>`"
    )
    _add_project_dir_args(p_ship_ios)
    p_ship_ios.add_argument("--lane", default="ship_testflight", help="Fastlane lane name (default: ship_testflight)")
    p_ship_ios.set_defaults(func=cmd_ship_ios)

    p_ship_android = sub.add_parser(
        "ship-android", help="Build the App Bundle and upload to Play Store internal testing via `fastlane android <lane>`"
    )
    _add_project_dir_args(p_ship_android)
    p_ship_android.add_argument("--lane", default="ship_internal", help="Fastlane lane name (default: ship_internal)")
    p_ship_android.set_defaults(func=cmd_ship_android)

    p_translate_arb = sub.add_parser(
        "translate-arb", help="Translate missing Flutter ARB strings (arb_translate) and regenerate l10n classes"
    )
    _add_project_dir_args(p_translate_arb)
    p_translate_arb.add_argument(
        "--activate-source",
        help="Override arb_translate source (absolute, or relative to --project-dir). "
        "Defaults to app-store-suite's own vendored copy if arb_translate isn't already on PATH.",
    )
    p_translate_arb.set_defaults(func=cmd_translate_arb)

    kind_help = "header, search or all (default: all)"
    kind_choices = [*creative_assets.KINDS, "all"]
    config_help = "Path to the app_store_suite.yaml config file (see `appstoresuite init`)"

    p_ca = sub.add_parser(
        "creative-assets",
        help="Render the App Store product page header (3840x1646) and search results (3840x2560) images",
    )
    p_ca.add_argument("--config", required=True, help=config_help)
    p_ca.add_argument("--kind", choices=kind_choices, help=kind_help)
    p_ca.add_argument("--lang", help="Comma-separated language codes (default: all configured)")
    p_ca.set_defaults(func=cmd_creative_assets)

    p_gcb = sub.add_parser(
        "generate-creative-bg",
        help="Generate an AI background for the App Store header / search results images (OpenAI images API)",
    )
    p_gcb.add_argument("--config", required=True, help=config_help)
    p_gcb.add_argument("--kind", choices=kind_choices, help=kind_help)
    p_gcb.set_defaults(func=cmd_generate_creative_bg)

    p_cbp = sub.add_parser("creative-bg-pick", help="Choose the generated background set per creative asset kind")
    p_cbp.add_argument("--config", required=True, help=config_help)
    p_cbp.add_argument("--kind", choices=kind_choices, help=kind_help)
    p_cbp.add_argument("--set", type=int, help="Background set number to use")
    p_cbp.add_argument("--clear", action="store_true", help="Use the plain background_color fill")
    p_cbp.add_argument("--list", action="store_true", help="List sets and the current choice")
    p_cbp.set_defaults(func=cmd_creative_bg_pick)

    p_pc = sub.add_parser(
        "push-creative",
        help="Upload the header / search results images to the App Store Connect Asset Library "
        "(and, with --attach, put them on the editable version's localizations)",
    )
    p_pc.add_argument("--config", required=True, help=config_help)
    p_pc.add_argument("--kind", choices=kind_choices, help=kind_help)
    p_pc.add_argument("--lang", help="Comma-separated language codes (default: all configured)")
    p_pc.add_argument("--attach", action="store_true", help="Also place them on the editable App Store version")
    p_pc.set_defaults(func=cmd_push_creative)

    p_push = sub.add_parser(
        "push",
        help="Push 'proposed' listing copy, composed screenshots, and/or (Play only) the store "
        "icon + feature graphic live to Play Console / App Store Connect — no APK/AAB/IPA build "
        "or binary upload, ever (use ship-android/ship-ios for that)",
    )
    p_push.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_push.add_argument(
        "--platform",
        choices=["android", "ios", "both"],
        default="both",
        help="Which store to push to (default: both)",
    )
    p_push.add_argument(
        "--what",
        choices=["metadata", "screenshots", "images", "all"],
        default="all",
        help="Which asset type to push (default: all). 'images' is Play-only (store icon + "
        "feature graphic) — App Store Connect has no equivalent upload slot, so it's a "
        "no-op for --platform ios",
    )
    p_push.add_argument(
        "--lang", help="Comma-separated language codes to push (defaults to all configured languages)"
    )
    p_push.set_defaults(func=cmd_push)

    p_validate = sub.add_parser(
        "validate",
        help="Check shot titles/subtitles and store listing text for over-limit fields "
        "(error) and near-duplicate copy across fields (warning) — also run "
        "automatically before `push`'s metadata step",
    )
    p_validate.add_argument("--config", required=True, help="Path to the app_store_suite.yaml config file (see `appstoresuite init`)")
    p_validate.add_argument(
        "--lang", help="Comma-separated language codes to check (defaults to all configured languages)"
    )
    p_validate.set_defaults(func=cmd_validate)

    args = parser.parse_args(argv)
    try:
        args.func(args)
    except SystemExit:
        raise
    except (RuntimeError, ValueError, FileNotFoundError, KeyError) as exc:
        # Covers ConfigError, PushError, ShipError, FetchListingError,
        # TitleSuggestionError, AutoCaptureError, AvdNotFound, SimulatorNotFound,
        # FlutterLaunchError, and any missing-key/missing-file mistakes in a
        # config or command invocation — surfaced as a single clean line
        # instead of a Python traceback, since this CLI is also driven by
        # agents that need to parse the failure reason, not a stack trace.
        raise SystemExit(f"Error: {exc}") from None


if __name__ == "__main__":
    sys.exit(main())
