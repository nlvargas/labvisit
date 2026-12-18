"""The picture shown when a business link is shared on WhatsApp, Instagram or Facebook: 1200x630, with the
business photo (or its color), logo and headline."""
import hashlib
import io
from pathlib import Path

from django.contrib.staticfiles import finders
from PIL import Image, ImageDraw, ImageFont, ImageOps

SIZE = (1200, 630)
FONTS = Path(__file__).parent / "fonts"
MARGIN = 72


def version(lab):
    """Changes whenever the picture would, so apps that cache previews by URL fetch the new one."""
    parts = [lab.name, lab.headline, lab.vocab.title, lab.brand_color, lab.logo_static, lab.hero_static,
             lab.logo.name if lab.logo else "", lab.service_area]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:8]


def _font(weight, size):
    return ImageFont.truetype(str(FONTS / f"Inter_{weight}.ttf"), size)


def _rgb(hex_color):
    value = (hex_color or "#1f6f5c").lstrip("#")
    value = "".join(c * 2 for c in value) if len(value) == 3 else value
    try:
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return (31, 111, 92)


def _static(path):
    found = finders.find(path) if path else None
    return Image.open(found) if found else None


def _logo(lab):
    if lab.logo:
        try:
            with lab.logo.open("rb") as handle:
                return Image.open(io.BytesIO(handle.read()))
        except (OSError, ValueError):
            pass
    return _static(lab.logo_static)


def _background(lab):
    hero = _static(lab.hero_static)
    if hero is not None:
        canvas = ImageOps.fit(hero.convert("RGB"), SIZE, Image.LANCZOS)
        shade = Image.linear_gradient("L").rotate(90, expand=True).resize(SIZE)
        dark = Image.new("RGB", SIZE, (8, 16, 24))
        return Image.composite(canvas, dark, shade.point(lambda v: 40 + v * 0.75))
    brand = _rgb(lab.brand_color)
    deep = tuple(int(c * 0.5) for c in brand)
    down = Image.linear_gradient("L").resize(SIZE)
    across = Image.linear_gradient("L").rotate(90).resize(SIZE)
    ramp = Image.blend(down, across.transpose(Image.FLIP_LEFT_RIGHT), 0.5)
    return Image.composite(Image.new("RGB", SIZE, deep), Image.new("RGB", SIZE, brand), ramp)


def _wrap(draw, text, font, width, lines):
    words, rows = text.split(), [""]
    for word in words:
        trial = f"{rows[-1]} {word}".strip()
        if draw.textlength(trial, font=font) <= width or not rows[-1]:
            rows[-1] = trial
        else:
            rows.append(word)
    if len(rows) > lines:
        rows = rows[:lines]
        rows[-1] = rows[-1].rstrip(".,") + "…"
    return rows


def texts(lab):
    """Big line and the line under it. A generic title like "Reserva tu hora" gives way to the name."""
    place = lab.service_area if lab.home_visits and lab.service_area else lab.address_line
    if lab.headline:
        return lab.headline, place
    if lab.home_visits or lab.business == lab.Business.LAB:
        return lab.vocab.title, place or lab.name
    return lab.name, " · ".join(part for part in [f"{lab.vocab.title} en línea", place] if part)


def render(lab):
    canvas = _background(lab)
    draw = ImageDraw.Draw(canvas)
    y = MARGIN
    logo = _logo(lab)
    if logo is not None:
        logo = logo.convert("RGBA")
        logo.thumbnail((300, 92), Image.LANCZOS)
        pad = 18
        chip = Image.new("RGBA", (logo.width + pad * 2, logo.height + pad * 2), (0, 0, 0, 0))
        ImageDraw.Draw(chip).rounded_rectangle((0, 0, chip.width - 1, chip.height - 1), radius=18,
                                              fill=(255, 255, 255, 245))
        chip.alpha_composite(logo, (pad, pad))
        canvas.paste(chip, (MARGIN, y), chip)
        y += chip.height + 44
    else:
        name_font = _font("800ExtraBold", 40)
        draw.text((MARGIN, y), lab.name, font=name_font, fill=(255, 255, 255))
        y += 70
    headline, detail = texts(lab)
    title_font = _font("800ExtraBold", 66)
    for row in _wrap(draw, headline, title_font, SIZE[0] - MARGIN * 2 - 120, 3):
        draw.text((MARGIN, y), row, font=title_font, fill=(255, 255, 255))
        y += 78
    if detail:
        detail_font = _font("500Medium", 30)
        rows = _wrap(draw, detail, detail_font, SIZE[0] - MARGIN * 2 - 120, 1)
        draw.text((MARGIN, y + 14), rows[0], font=detail_font, fill=(235, 240, 245))
    badge_font = _font("800ExtraBold", 28)
    label = "Reserva en línea"
    width = int(draw.textlength(label, font=badge_font)) + 56
    top = SIZE[1] - MARGIN - 60
    brand = _rgb(lab.brand_color)
    if lab.hero_static:
        fill, ink = brand, (17, 17, 17) if lab.on_brand_color.lower() == "#111111" else (255, 255, 255)
    else:
        fill, ink = (255, 255, 255), tuple(int(c * 0.8) for c in brand)
    draw.rounded_rectangle((MARGIN, top, MARGIN + width, top + 60), radius=30, fill=fill)
    draw.text((MARGIN + 28, top + 13), label, font=badge_font, fill=ink)
    out = io.BytesIO()
    canvas.convert("RGB").save(out, "JPEG", quality=86, optimize=True, progressive=True)
    return out.getvalue()
