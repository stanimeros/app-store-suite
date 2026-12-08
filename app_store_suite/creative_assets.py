"""App Store creative assets (2026): the product page header and the search
results image, shown on iOS / iPadOS 27 and later.

  header  3840 x 1646 PNG (21:9). Shown full width above the icon and
          screenshots; devices crop it, so only the centered safe area
          1646 x 661 is always visible.
  search  3840 x 2560 PNG (3:2, the largest allowed). Replaces the screenshot
          strip in search results, shown small, so the safe area 2168 x 1030
          holds only a big logo, the name and one short line.

Specs from App Store Connect's own /v1/appAssetLibraryRefData. Apple shows the
header and search results only on a version's localizations, one asset per slot.

Layout per kind: the icon (cut out of its flat background, see
feature_graphic._icon_with_transparency) left, the title and subtitle right,
the whole group centered in the safe area. Copy per language lives in
<output_dir>/<lang>/creative_assets.json:
  {"header": {"title": "...", "subtitle": "..."}, "search": {...}}
A missing title falls back to the app name.

Backgrounds: an AI image per kind (generate-creative-bg, then
creative-bg-pick), cover-cropped to the canvas, or the plain
style.background_color fill when none is picked. Image only, no video (Apple
also takes 5 to 30 s videos, not generated here)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw

from . import backgrounds
from .compose import _build_background, _hex_to_rgb
from .config import StudioConfig
from .feature_graphic import _fit_single_line_font, _icon_with_transparency, _rounded_icon, brand_text_color


@dataclass(frozen=True)
class Kind:
    name: str
    width: int
    height: int
    safe: tuple[int, int, int, int]  # left, top, width, height
    placement_type: str
    prompt: str
    # Content size relative to the safe area's height. Search results show the
    # image small, so its logo and text fill more of the safe area.
    scale: float = 1.0


_PROMPT_COMMON = (
    "Soft illustration only: no text, no letters, no logos, no UI elements, no "
    "screenshots, no devices. An app logo and a short headline will be placed in "
    "the middle, so keep the center calm, open and low contrast; put the visual "
    "interest towards the edges."
)

KINDS: dict[str, Kind] = {
    "header": Kind(
        "header", 3840, 1646, (1097, 493, 1646, 661), "PRODUCT_PAGE_HEADER_ASSET",
        "Generate a very wide panoramic banner background inspired by the colors and "
        "mood of this app icon. It will be cropped to an ultra wide 21:9 strip through "
        "the middle of the image, so keep everything important in the central "
        "horizontal band. " + _PROMPT_COMMON,
    ),
    "search": Kind(
        "search", 3840, 2560, (836, 765, 2168, 1030), "APP_STORE_SEARCH_RESULTS_ASSET",
        "Generate a landscape 3:2 background image inspired by the colors and mood of "
        "this app icon, for the App Store search results card. " + _PROMPT_COMMON,
        scale=1.3,
    ),
}


def kind(name: str) -> Kind:
    if name not in KINDS:
        raise ValueError(f"Unknown creative asset kind '{name}' (use: {', '.join(KINDS)})")
    return KINDS[name]


def copy_path(cfg: StudioConfig, lang: str) -> Path:
    return cfg.lang_dir(lang) / "creative_assets.json"


def asset_path(cfg: StudioConfig, lang: str, kind_name: str) -> Path:
    return cfg.lang_dir(lang) / "creative" / f"{kind_name}.png"


def read_copy(cfg: StudioConfig, lang: str, kind_name: str) -> tuple[str, str]:
    path = copy_path(cfg, lang)
    data = json.loads(path.read_text()) if path.exists() else {}
    entry = data.get(kind_name) or {}
    return entry.get("title") or cfg.app.name, entry.get("subtitle") or ""


# --- Backgrounds (same numbered set / choice scheme as the feature graphic) ---


def bg_dir(cfg: StudioConfig, kind_name: str) -> Path:
    return backgrounds.backgrounds_dir(cfg).parent / "creative" / kind_name


def bg_sets(cfg: StudioConfig, kind_name: str) -> list[int]:
    root = bg_dir(cfg, kind_name)
    if not root.is_dir():
        return []
    return sorted(
        int(d.name[3:]) for d in root.iterdir()
        if d.name.startswith("set") and d.name[3:].isdigit() and (d / "background.png").exists()
    )


def load_bg_choice(cfg: StudioConfig, kind_name: str) -> int | None:
    path = bg_dir(cfg, kind_name) / "choice.json"
    return json.loads(path.read_text()).get("set") if path.exists() else None


def save_bg_choice(cfg: StudioConfig, kind_name: str, set_number: int | None) -> None:
    path = bg_dir(cfg, kind_name) / "choice.json"
    if set_number is None:
        path.unlink(missing_ok=True)
        return
    if not (bg_dir(cfg, kind_name) / f"set{set_number}" / "background.png").exists():
        raise ValueError(f"No {kind_name} background set{set_number} (have: {bg_sets(cfg, kind_name)})")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"set": set_number}, indent=2))


def resolve_bg(cfg: StudioConfig, kind_name: str) -> Path | None:
    set_number = load_bg_choice(cfg, kind_name)
    if set_number is None:
        return None
    path = bg_dir(cfg, kind_name) / f"set{set_number}" / "background.png"
    return path if path.exists() else None


def generate_bg(cfg: StudioConfig, kind_name: str) -> Path:
    """One new numbered background for `kind_name` via the OpenAI images API, with
    the app icon as the reference. Landscape 1536 x 1024 (the widest the model
    makes), upscaled when rendered; the art is soft, so the upscale doesn't show."""
    k = kind(kind_name)
    api_key = backgrounds._env_value(cfg, "OPENAI_API_KEY")
    if not api_key:
        raise backgrounds.BackgroundGenerationError("OPENAI_API_KEY is not set (add it to .env or export it)")
    if not cfg.app.icon_source.exists():
        raise backgrounds.BackgroundGenerationError(f"icon_source not found: {cfg.app.icon_source}")
    existing = bg_sets(cfg, kind_name)
    set_number = (max(existing) + 1) if existing else 1
    dest = bg_dir(cfg, kind_name) / f"set{set_number}" / "background.png"
    prompt = k.prompt
    if cfg.style.background_guide:
        prompt += f" Art direction: {cfg.style.background_guide.strip()}"
    print(f"  generating {kind_name} background set{set_number}...")
    png = backgrounds._generate_one(api_key, cfg.app.icon_source, prompt, size="1536x1024")
    # Only after a successful call, so a failed one leaves no empty set behind.
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(png)
    return dest


# --- Rendering ----------------------------------------------------------------


def _trimmed_icon(cfg: StudioConfig) -> Image.Image:
    """The icon without its flat background, cropped to what's left, so a line-art
    logo with wide margins still fills the space it's given."""
    if cfg.app.icon_shape == "rounded":
        return _rounded_icon(cfg.app.icon_source, 1024)
    icon = _icon_with_transparency(cfg.app.icon_source)
    bbox = icon.split()[3].getbbox()
    return icon.crop(bbox) if bbox else icon



def render(cfg: StudioConfig, lang: str, kind_name: str, title: str, subtitle: str,
           bg_image_path: Path | None) -> Path:
    k = kind(kind_name)
    canvas = (
        _build_background(k.width, k.height, bg_image_path)
        if bg_image_path
        else Image.new("RGB", (k.width, k.height), _hex_to_rgb(cfg.style.background_color))
    )
    draw = ImageDraw.Draw(canvas)
    sx, sy, sw, sh = k.safe
    pad = round(sh * 0.06)
    unit = sh * k.scale  # content sizes below scale with this

    icon = _trimmed_icon(cfg) if cfg.app.icon_source.exists() else None
    icon_h = min(round(unit * 0.62), sh - 2 * pad)
    icon_w = round(icon.width * icon_h / icon.height) if icon else 0
    if icon_w > sw * 0.42:  # very wide logos
        icon_w = round(sw * 0.42)
        icon_h = round(icon.height * icon_w / icon.width)
    gap = round(unit * 0.08) if icon else 0
    text_max = sw - 2 * pad - icon_w - gap

    title_font = _fit_single_line_font(
        draw, cfg.style.font_bold, "bold", title, text_max, start_size=round(unit * 0.30), min_size=round(unit * 0.12)
    )
    sub_font = None
    if subtitle:
        sub_font = _fit_single_line_font(
            draw, cfg.style.font_regular, "regular", subtitle, text_max,
            start_size=round(unit * 0.13), min_size=round(unit * 0.07),
        )
    title_box = draw.textbbox((0, 0), title, font=title_font)
    sub_box = draw.textbbox((0, 0), subtitle, font=sub_font) if sub_font else (0, 0, 0, 0)
    sub_gap = round(unit * 0.05) if sub_font else 0
    text_w = max(title_box[2], sub_box[2])
    text_h = (title_box[3] - title_box[1]) + sub_gap + (sub_box[3] - sub_box[1])

    group_w = icon_w + gap + text_w
    left = sx + (sw - group_w) // 2
    if icon:
        icon_img = icon.resize((icon_w, icon_h), Image.LANCZOS)
        canvas.paste(icon_img, (left, sy + (sh - icon_h) // 2), icon_img)
    text_left = left + icon_w + gap
    top = sy + (sh - text_h) // 2

    color = brand_text_color(canvas, cfg, icon, (text_left, top, text_left + text_w, top + text_h))

    draw.text((text_left, top - title_box[1]), title, font=title_font, fill=color)
    if sub_font:
        sub_top = top + (title_box[3] - title_box[1]) + sub_gap
        draw.text((text_left, sub_top - sub_box[1]), subtitle, font=sub_font, fill=color)

    dest = asset_path(cfg, lang, kind_name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(dest)  # no alpha: Apple rejects transparency
    return dest


# --- Upload -----------------------------------------------------------------


def push(cfg: StudioConfig, langs: list[str], kinds: list[str], attach: bool) -> list[str]:
    """Uploads each rendered asset to the Asset Library and, with `attach`, puts it
    in its slot on the editable App Store version, per language. Attached assets
    go to App Review with that version; nothing is submitted here."""
    from .asc_api import AscClient

    client = AscClient(cfg.app)
    app_id = client.app_id()
    version = client.editable_version(app_id) if attach else None
    done: list[str] = []
    for lang in langs:
        locale = cfg.ios_locale(lang)
        # Configured languages take their own locales first; a regional variant
        # (en-GB) goes to the language that covers it only if no other configured
        # language claims that exact locale.
        claimed = {cfg.ios_locale(other) for other in cfg.languages if other != lang}
        locs = [
            loc for loc in client.version_localizations(version["id"], lang, locale)
            if loc["attributes"]["locale"] not in claimed
        ] if version else []
        for kind_name in kinds:
            path = asset_path(cfg, lang, kind_name)
            if not path.exists():
                raise FileNotFoundError(f"{path} not rendered yet (run 'appstoresuite creative-assets')")
            image = client.upload_library_image(app_id, path, f"{cfg.app.name} {kind_name} {lang}")
            line = f"{lang} {kind_name}: uploaded ({image['attributes']['state']})"
            for loc in locs:
                client.replace_placement(loc["id"], image["id"], kind(kind_name).placement_type)
            if locs:
                where = ", ".join(loc["attributes"]["locale"] for loc in locs)
                line += f", attached to version {version['attributes']['versionString']} ({where})"
            print(f"  {line}")
            done.append(line)
    return done
