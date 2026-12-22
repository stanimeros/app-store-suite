from __future__ import annotations

import time

from . import ai_titles, titles_store
from .capture.orchestrator import device_session
from .capture.settle import capture_settled
from .config import StudioConfig, VariantConfig


class AutoCaptureError(RuntimeError):
    pass


def run_auto_capture(
    cfg: StudioConfig,
    only_device: str | None = None,
    render_delay: float | None = None,
    warmup_delay: float | None = None,
    lang: str | None = None,
    variant: str | None = None,
    device_pause: float | None = None,
    shot_ids: list[str] | None = None,
) -> None:
    """Unattended capture: for every configured shot, opens its deep link and
    screenshots the result — no navigation, no typing a shot name. Requires
    app.deep_link_scheme and a shots: list in the config (see README's
    "Auto-capture requirements" section for what the app itself must expose).

    Pass `lang` for apps that support switching the in-app language via a
    `lang` deep-link query param (the app's own debug router decides what to
    do with it — see README's "Auto-capture requirements"): it's appended to
    every shot's URL as `?lang=<lang>` (or `&lang=<lang>` if the route already
    has a query string), raw screenshots are saved under `raw/<lang>/<device>/`
    instead of the shared `raw/<device>/`, and suggested shot titles are
    saved/read against that same language instead of always `cfg.default_language`.

    `lang` may be a comma-separated list (e.g. `"en,el"`) to capture multiple
    languages per device without rebooting/relaunching in between — each
    device is only booted once, and every configured language's shots run
    back-to-back inside that same app session before moving to the next
    device. This also means any iOS "Open in <App>?" dialog only has to be
    dismissed once per device for the whole run, not once per language.

    With auto_capture.variants (e.g. dark and light themes), every variant's
    query is appended to the routes and each variant is a full set under
    raw/<variant>/<lang>/<device>/ — still one boot and one launch per device.
    `variant` limits the run to one of them, `shot_ids` to some shots (e.g. to
    retake one that came out wrong).

    Each shot is kept once the screen stops changing (auto_capture.settle_timeout)
    and, on Android, after any system dialog over the app has been accepted and
    the shot retaken. Devices run one after another, auto_capture.device_pause
    seconds apart.
    """
    if not cfg.shots:
        raise AutoCaptureError(
            f"No shots: configured in {cfg.config_path} — add at least one {{id, route}} entry"
        )
    if not cfg.app.deep_link_scheme:
        raise AutoCaptureError(
            f"app.deep_link_scheme is not set in {cfg.config_path} — required for auto-capture"
        )

    effective_render_delay = (
        render_delay if render_delay is not None else cfg.auto_capture.render_delay
    )
    effective_warmup_delay = (
        warmup_delay if warmup_delay is not None else cfg.auto_capture.warmup_delay
    )

    devices = {only_device: cfg.devices[only_device]} if only_device else cfg.devices
    langs: list[str | None] = [s.strip() for s in lang.split(",")] if lang else [None]
    variants: list[VariantConfig | None] = (
        [cfg.variant(variant)] if variant else list(cfg.auto_capture.variants) or [None]
    )
    if shot_ids:
        unknown = set(shot_ids) - {s.id for s in cfg.shots}
        if unknown:
            raise AutoCaptureError(f"Unknown shot id(s): {', '.join(sorted(unknown))}")
    pause = device_pause if device_pause is not None else cfg.auto_capture.device_pause
    problems: list[str] = []

    for n, (key, device) in enumerate(devices.items()):
        if n and pause > 0:
            print(f"\n(pausing {pause:.0f}s before the next device)")
            time.sleep(pause)
        print(f"\n=== {key} ({device.identifier}) ===")
        with device_session(
            cfg, key, device, warmup_delay=effective_warmup_delay
        ) as (take_screenshot, open_url, accept_dialog):
            for one_variant in variants:
                cfg.active_variant = one_variant
                try:
                    for one_lang in langs:
                        _capture_set(
                            cfg, key, one_variant, one_lang, take_screenshot, open_url,
                            accept_dialog, effective_render_delay, problems, shot_ids,
                        )
                finally:
                    cfg.active_variant = None

    if problems:
        print("\nCheck these shots by eye:")
        for p in problems:
            print(f"  - {p}")


def _capture_set(cfg, key, variant, one_lang, take_screenshot, open_url, accept_dialog,
                 render_delay, problems, shot_ids=None) -> None:
    titles_lang = one_lang or cfg.default_language
    existing_titles = titles_store.load_titles(cfg, titles_lang)
    raw_base = cfg.raw_dir_for(one_lang)

    for shot in cfg.shots:
        if shot_ids and shot.id not in shot_ids:
            continue
        route = shot.route
        query = [q for q in ((variant.query if variant else ""), f"lang={one_lang}" if one_lang else "") if q]
        for q in query:
            route = f"{route}{'&' if '?' in route else '?'}{q}"
        url = cfg.deep_link(route)
        label = "/".join(x for x in (variant.id if variant else None, one_lang, shot.id) if x)
        print(f"[{key}] {label}: opening {url}")
        open_url(url)
        time.sleep(render_delay)

        dest = raw_base / key / f"{shot.id}.png"
        dest.parent.mkdir(parents=True, exist_ok=True)
        settled = capture_settled(take_screenshot, dest, cfg.auto_capture.settle_timeout)
        for _ in range(3):
            dialog = accept_dialog()
            if not dialog:
                break
            print(f"  a system dialog was up ({dialog}): accepted, taking the shot again")
            open_url(url)
            time.sleep(render_delay)
            settled = capture_settled(take_screenshot, dest, cfg.auto_capture.settle_timeout)
        else:
            problems.append(f"{key} {label}: a system dialog kept coming back")
        if not settled:
            problems.append(f"{key} {label}: still changing after {cfg.auto_capture.settle_timeout:.0f}s")
            print("  note: the screen was still changing (kept the last frame)")
        print(f"  saved {dest}")

        if shot.id in existing_titles:
            continue
        try:
            print("  asking claude for a title...")
            suggestion = ai_titles.suggest_title(dest, cfg.app.name, lang=titles_lang)
            titles_store.save_title(
                cfg, titles_lang, shot.id, suggestion["title"], suggestion.get("subtitle", "")
            )
            existing_titles[shot.id] = suggestion
            print(f"  title: {suggestion['title']!r}  subtitle: {suggestion.get('subtitle', '')!r}")
        except ai_titles.TitleSuggestionError as exc:
            print(f"  WARNING: title suggestion failed ({exc}); edit {cfg.titles_path(titles_lang)} manually")
