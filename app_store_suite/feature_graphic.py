from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat

from .compose import _build_background, _font_for_text, _hex_to_rgb, _luminance, _readable_text_color
from .config import StudioConfig

WIDTH, HEIGHT = 1024, 500


def _rounded_icon(icon_path: Path, size: int) -> Image.Image:
    """The whole icon as a home-screen-style rounded square (corner radius
    ~22.5% of the side, close to iOS's), antialiased by drawing the mask at 4x."""
    icon = Image.open(icon_path).convert("RGBA").resize((size, size), Image.LANCZOS)
    big = size * 4
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, big - 1, big - 1), radius=round(big * 0.225), fill=255)
    icon.putalpha(mask.resize((size, size), Image.LANCZOS))
    return icon


def _icon_with_transparency(icon_path: Path) -> Image.Image:
    """Most icon_source assets here are a flat-colored badge (e.g. a circular
    logo) on a solid, fully-opaque background rather than a true transparent
    PNG. Pasting that as-is (or under a plain rounded-rect mask) onto the
    feature graphic's own background leaves the icon's flat fill showing as a
    mismatched box around the badge. If the source already carries real
    transparency, use it untouched; otherwise flood-fill the background color
    from the corner (same approach as compose.py's device-frame silhouette
    mask) so only the badge shape survives compositing."""
    icon = Image.open(icon_path).convert("RGBA")
    alpha = icon.split()[3]
    if alpha.getextrema()[0] < 255:
        return icon

    rgb = icon.convert("RGB")
    ImageDraw.floodfill(rgb, (0, 0), (128, 0, 0), thresh=24)
    mask = rgb.split()[0].point(lambda r: 0 if r == 128 else 255)
    icon.putalpha(_close_outline_gaps(mask))
    return icon


def _dilate(mask: Image.Image, radius: int) -> Image.Image:
    """Round dilation (a blur, then any coverage counts), unlike MaxFilter's square."""
    return mask.filter(ImageFilter.GaussianBlur(radius / 2)).point(lambda v: 255 if v > 8 else 0)


def _close_outline_gaps(mask: Image.Image) -> Image.Image:
    """Keeps the fill of a line-art logo whose outline doesn't fully close (a
    mountain drawn with open strokes at its base): the flood fill from the
    corner leaks through those gaps and turns part of the inside transparent.
    Bridges gaps up to ~1.2% of the icon's size, finds the outside of that
    closed shape, shrinks it back by the same amount, and keeps everything not
    outside. A badge with a closed edge comes out unchanged."""
    radius = max(2, round(max(mask.size) * 0.012))
    closed = _dilate(mask, radius).convert("RGB")
    if closed.getpixel((0, 0))[0]:
        return mask  # the shape reaches the corner; nothing to flood from
    ImageDraw.floodfill(closed, (0, 0), (128, 0, 0), thresh=10)
    outside = _dilate(closed.split()[0].point(lambda r: 255 if r == 128 else 0), radius)
    inside = outside.point(lambda v: 255 - v)
    return ImageChops.lighter(mask, inside).filter(ImageFilter.GaussianBlur(1))


def brand_text_color(canvas: Image.Image, cfg: StudioConfig, icon: Image.Image | None,
                     box: tuple[int, int, int, int]) -> tuple[int, int, int]:
    """Text color for the region `box`: style.title_color when text_color_mode is
    "exact" and it reads well there, otherwise the logo's own ink (or the
    configured color for rounded icons) made readable against the region. So a
    white brand color on a light AI sky turns into the logo's navy instead of
    vanishing."""
    left, top, right, bottom = box
    region = canvas.crop((left, top, max(right, left + 1), max(bottom, top + 1)))
    behind = tuple(round(c) for c in ImageStat.Stat(region).mean[:3])
    configured = _hex_to_rgb(cfg.style.title_color)
    if cfg.style.text_color_mode == "exact" and abs(_luminance(behind) - _luminance(configured)) > 110:
        return configured
    ink = configured
    if icon is not None and cfg.app.icon_shape != "rounded":
        mask = icon.split()[3].point(lambda a: 255 if a > 128 else 0)
        ink = tuple(round(c) for c in ImageStat.Stat(icon.convert("RGB"), mask=mask).mean[:3])
    return _readable_text_color(behind, ink)


def _fit_single_line_font(
    draw: ImageDraw.ImageDraw,
    brand_font_name: str,
    weight: str,
    text: str,
    max_width: int,
    start_size: int,
    min_size: int,
) -> ImageFont.FreeTypeFont:
    """Shrinks from `start_size` down to `min_size` (in steps of 2px) until
    `text` fits on one line at `max_width` — feature graphics are a fixed
    1024x500 canvas with a wide range of possible app names/headlines, so
    wrapping to a second line easily collides with the subtitle below it or
    just looks cramped. A single shrink-to-fit line reads better than a
    wrapped one at this size. Falls back to `min_size` outright (still
    overflowing, in the worst case) rather than shrinking indefinitely.
    """
    size = start_size
    font = _font_for_text(brand_font_name, weight, size, text)
    while size > min_size and draw.textlength(text, font=font) > max_width:
        size -= 2
        font = _font_for_text(brand_font_name, weight, size, text)
    return font


def generate_feature_graphic(
    cfg: StudioConfig, lang: str, headline: str, subtitle: str = "", bg_image_path: Path | None = None
) -> Path:
    """`bg_image_path` is the AI-generated background picked via `fg-bg-pick`, if
    any — falls back to a plain `style.background_color` fill when None."""
    canvas = (
        _build_background(WIDTH, HEIGHT, bg_image_path)
        if bg_image_path
        else Image.new("RGB", (WIDTH, HEIGHT), _hex_to_rgb(cfg.style.background_color))
    )
    draw = ImageDraw.Draw(canvas)

    icon_size = 220
    margin = 64
    gap = 36
    icon = None
    if cfg.app.icon_source.exists():
        if cfg.app.icon_shape == "rounded":
            icon = _rounded_icon(cfg.app.icon_source, icon_size)
        else:
            icon = _icon_with_transparency(cfg.app.icon_source).resize(
                (icon_size, icon_size), Image.LANCZOS
            )

    max_text_width = WIDTH - 2 * margin - (icon_size + gap if icon else 0)

    font = _fit_single_line_font(
        draw, cfg.style.font_bold, "bold", headline, max_text_width, start_size=64, min_size=32
    )
    line_height = font.size + round(font.size * 0.25)
    block_h = line_height
    text_w = draw.textlength(headline, font=font)

    sub_font = None
    sub_line_height = 0
    sub_gap = 0
    if subtitle:
        sub_font = _fit_single_line_font(
            draw, cfg.style.font_regular, "regular", subtitle, max_text_width, start_size=28, min_size=16
        )
        sub_line_height = sub_font.size + round(sub_font.size * 0.3)
        sub_gap = round(sub_font.size * 0.6)
        text_w = max(text_w, draw.textlength(subtitle, font=sub_font))

    # Icon and text centered as one group, the calm middle of a generated
    # background, matching the App Store header / search results images.
    group_w = (icon_size + gap if icon else 0) + round(text_w)
    left = (WIDTH - group_w) // 2
    if icon:
        canvas.paste(icon, (left, (HEIGHT - icon_size) // 2), icon)
    text_left = left + (icon_size + gap if icon else 0)
    text_right = text_left + round(text_w)

    total_h = block_h + (sub_gap + sub_line_height if subtitle else 0)
    top = (HEIGHT - total_h) // 2

    # Picked per block from the region it sits on (see brand_text_color).
    title_color = brand_text_color(canvas, cfg, icon, (text_left, top, text_right, top + block_h))
    draw.text((text_left, top), headline, font=font, fill=title_color)

    if subtitle and sub_font:
        sub_top = top + block_h + sub_gap
        sub_color = brand_text_color(canvas, cfg, icon, (text_left, sub_top, text_right, sub_top + sub_line_height))
        draw.text((text_left, sub_top), subtitle, font=sub_font, fill=sub_color)

    dest = cfg.feature_graphic_path(lang)
    dest.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(dest)
    return dest
