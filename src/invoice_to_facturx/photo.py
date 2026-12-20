"""Photographs a printed invoice: pen notes, stamps, folds, perspective, light, blur, noise.

Four noise levels, from a flat scan to a hurried phone shot:

| Level | Name | What the camera does |
|---|---|---|
| 0 | scan | flat page, upright, sharp, light sensor noise, JPEG quality 92 |
| 1 | careful photo | page on a desk, slight tilt and perspective, soft uneven light, light blur |
| 2 | quick photo | stronger perspective, one fold across the page, shading, blur, JPEG quality 72 |
| 3 | bad photo | steep perspective, two folds, a shadow, motion blur, low contrast, heavy JPEG |

All randomness comes from a generator seeded per invoice, so a photo is the same on every run
with the same library versions (`uv.lock`).
"""

from __future__ import annotations

import hashlib
import io
import random
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from numpy.typing import NDArray
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from invoice_to_facturx.models import Annotation
from invoice_to_facturx.render import FONT_DIR, Box

DPI = 150
SCALE = DPI / 72
HAND_FONT = FONT_DIR / "VeraIt.ttf"
STAMP_FONT = FONT_DIR / "VeraBd.ttf"

type Image3 = NDArray[np.float32]
"""An RGB image, height x width x 3, values in [0, 1]."""


@dataclass(frozen=True)
class Level:
    margin: float
    corner_jitter: float
    tilt: float
    folds: int
    light: float
    shadow: float
    blur: float
    motion: int
    noise: float
    contrast: float
    quality: int
    long_side: int


LEVELS = (
    Level(0.0, 0.0, 0.4, 0, 0.0, 0.0, 0.0, 0, 0.008, 1.0, 92, 1754),
    Level(0.06, 0.015, 2.0, 0, 0.08, 0.0, 0.5, 0, 0.012, 0.97, 85, 1600),
    Level(0.08, 0.04, 4.0, 1, 0.18, 0.0, 0.9, 0, 0.02, 0.92, 72, 1400),
    Level(0.10, 0.07, 7.0, 2, 0.28, 0.35, 0.7, 5, 0.03, 0.82, 55, 1200),
)

BLUE_INK = (0.12, 0.2, 0.55)
BLACK_INK = (0.15, 0.15, 0.2)
STAMP_INKS = ((0.72, 0.12, 0.16), (0.2, 0.3, 0.65))


def seed_for(seed: int, invoice_id: str) -> int:
    """A per-invoice seed that does not depend on Python's hash randomization."""
    digest = hashlib.sha256(f"{seed}:{invoice_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def rasterize(pdf: bytes) -> Image.Image:
    """The first page at 150 dpi, RGB."""
    document = pdfium.PdfDocument(pdf)
    try:
        page = document[0].render(scale=SCALE)  # pyright: ignore[reportArgumentType, reportUnknownMemberType, reportUnknownVariableType]
        return page.to_pil().convert("RGB")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    finally:
        document.close()


def _px(box: Box) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = box
    return (round(x0 * SCALE), round(y0 * SCALE), round(x1 * SCALE), round(y1 * SCALE))


def _handwriting(text: str, size: int, rng: random.Random) -> Image.Image:
    """A mask (L) of `text` written by hand: each letter tilted and shifted a little."""
    font = ImageFont.truetype(str(HAND_FONT), size)
    width = int(size * 0.75 * len(text)) + size * 2
    mask = Image.new("L", (width, size * 3), 0)
    x, baseline = size // 2, size
    drift = rng.uniform(-0.08, 0.08)
    for char in text:
        if char == " ":
            x += int(size * rng.uniform(0.3, 0.45))
            continue
        glyph = Image.new("L", (size * 2, size * 2), 0)
        ImageDraw.Draw(glyph).text((size // 2, size // 3), char, font=font, fill=255)
        glyph = glyph.rotate(rng.uniform(-9, 9), resample=Image.Resampling.BICUBIC)
        dy = int(baseline - size // 3 + drift * x + rng.uniform(-1.5, 1.5))
        mask.paste(glyph, (x - size // 2, dy), glyph)
        advance = font.getlength(char)
        x += int(advance * rng.uniform(0.9, 1.08))
    mask = mask.crop((0, 0, min(width, x + size), size * 3))
    inked = np.asarray(mask.filter(ImageFilter.GaussianBlur(0.5)), dtype=np.float32) * 1.4
    return Image.fromarray(np.minimum(inked, 255).astype(np.uint8), "L")


def _stamp(text: str, size: int, rng: random.Random, np_rng: np.random.Generator) -> Image.Image:
    """A rubber stamp mask (L): double frame, bold capitals, ink gaps, tilted."""
    font = ImageFont.truetype(str(STAMP_FONT), size)
    width = int(font.getlength(text)) + size * 2
    height = size * 3
    mask = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(mask)
    draw.rectangle((4, 4, width - 5, height - 5), outline=255, width=4)
    draw.rectangle((12, 12, width - 13, height - 13), outline=255, width=2)
    draw.text((size, size // 2 + 4), text, font=font, fill=255)
    gaps = (np_rng.random((height, width)) > 0.3).astype(np.float32)
    inked = np.asarray(mask, dtype=np.float32) * gaps
    stamped = Image.fromarray(inked.astype(np.uint8), "L")
    return stamped.rotate(rng.uniform(-18, 18), expand=True, resample=Image.Resampling.BICUBIC)


def _apply_ink(
    page: Image3, mask: Image.Image, at: tuple[int, int], ink: tuple[float, ...]
) -> None:
    """Multiply `ink` into `page` through `mask`, top-left corner at `at`, clipped to the page."""
    height, width = page.shape[:2]
    x, y = at
    m = np.asarray(mask, dtype=np.float32) / 255
    x0, y0 = max(x, 0), max(y, 0)
    x1, y1 = min(x + m.shape[1], width), min(y + m.shape[0], height)
    if x1 <= x0 or y1 <= y0:
        return
    alpha = m[y0 - y : y1 - y, x0 - x : x1 - x, None] * 0.9
    region = page[y0:y1, x0:x1]
    page[y0:y1, x0:x1] = region * (1 - alpha) + region * np.array(ink, np.float32) * alpha


def _place(box: Box, mask: Image.Image, rng: random.Random) -> tuple[int, int]:
    x0, y0, x1, y1 = _px(box)
    free_x = max(0, x1 - x0 - mask.width)
    free_y = max(0, y1 - y0 - mask.height)
    return (x0 + int(rng.uniform(0, free_x)), y0 + int(rng.uniform(0, free_y)))


def annotate(
    page: Image3,
    annotations: tuple[Annotation, ...],
    anchors: dict[str, Box],
    rng: random.Random,
    np_rng: np.random.Generator,
) -> None:
    """Write the pen notes and stamps on the page, where each one's anchor says."""
    for annotation in annotations:
        if annotation.kind == "stamp":
            mask = _stamp(annotation.text, 30, rng, np_rng)
            ink = rng.choice(STAMP_INKS)
            _apply_ink(page, mask, _place(anchors[annotation.anchor], mask, rng), ink)
            continue
        ink = rng.choice((BLUE_INK, BLUE_INK, BLACK_INK))
        if annotation.kind == "correction":
            x0, y0, x1, y1 = _px(anchors["total_due"])
            strike = Image.new("L", (x1 - x0 + 20, y1 - y0 + 20), 0)
            draw = ImageDraw.Draw(strike)
            for offset in (0, 4):
                start = (4, (y1 - y0) // 2 + 14 + offset)
                end = (x1 - x0 + 14, (y1 - y0) // 2 + 4 + offset)
                draw.line((start, end), fill=255, width=3)
            _apply_ink(page, strike, (x0 - 10, y0 - 10), ink)
            mask = _handwriting(annotation.text, 34, rng)
            _apply_ink(page, mask, (x0 - mask.width // 3, y1 + 4), ink)
            continue
        mask = _handwriting(annotation.text, rng.randint(26, 32), rng)
        _apply_ink(page, mask, _place(anchors[annotation.anchor], mask, rng), ink)


def _fold(page: Image3, position: int, *, vertical: bool, strength: float) -> None:
    """A crease: a thin dark line, with one side of the paper a little lighter than the other."""
    size = page.shape[1] if vertical else page.shape[0]
    distance = np.arange(size, dtype=np.float32) - position
    profile = (
        1
        - strength * 0.35 * np.exp(-((distance / 2.5) ** 2))
        + strength * 0.06 * np.tanh(distance / 40)
    )
    if vertical:
        page *= profile[None, :, None]
    else:
        page *= profile[:, None, None]


def _lighting(shape: tuple[int, ...], level: Level, rng: random.Random) -> NDArray[np.float32]:
    """A smooth light field: a linear falloff and, at level 3, the shadow of the phone."""
    height, width = shape[:2]
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
    angle = rng.uniform(0, 2 * np.pi)
    ramp = (np.cos(angle) * xs / width + np.sin(angle) * ys / height + 1) / 2
    field = 1 - level.light * ramp
    if level.shadow:
        cx, cy = rng.uniform(0.2, 0.8) * width, rng.uniform(0.6, 1.1) * height
        rx, ry = width * rng.uniform(0.35, 0.5), height * rng.uniform(0.25, 0.4)
        inside = ((xs - cx) / rx) ** 2 + ((ys - cy) / ry) ** 2
        field *= 1 - level.shadow * (1 / (1 + np.exp((inside - 1) * 6)))
    return field.astype(np.float32)


def _perspective_coefficients(
    target: list[tuple[float, float]], source: list[tuple[float, float]]
) -> tuple[float, ...]:
    """PIL perspective coefficients that map each `target` corner back to its `source` corner."""
    rows: list[list[float]] = []
    values: list[float] = []
    for (x, y), (u, v) in zip(target, source, strict=True):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        values += [u, v]
    solution = np.linalg.solve(np.array(rows), np.array(values))
    return tuple(float(c) for c in solution)


def _desk(width: int, height: int, rng: random.Random, np_rng: np.random.Generator) -> Image3:
    """A plain desk surface: one colour, a little grain."""
    base = np.array(
        rng.choice(((0.42, 0.33, 0.25), (0.55, 0.55, 0.53), (0.25, 0.27, 0.3))), np.float32
    )
    grain = np_rng.normal(0, 0.025, (height, width, 1)).astype(np.float32)
    return np.clip(base[None, None, :] + grain, 0, 1)


def _shoot(page: Image3, level: Level, rng: random.Random, np_rng: np.random.Generator) -> Image3:
    """Put the page on a desk and look at it from an angle."""
    height, width = page.shape[:2]
    margin_x, margin_y = int(width * level.margin), int(height * level.margin)
    canvas_w, canvas_h = width + 2 * margin_x, height + 2 * margin_y
    tilt = np.radians(rng.uniform(-level.tilt, level.tilt))
    cx, cy = canvas_w / 2, canvas_h / 2
    corners = [(0, 0), (width, 0), (width, height), (0, height)]
    target: list[tuple[float, float]] = []
    for x, y in corners:
        dx, dy = x - width / 2, y - height / 2
        rx = dx * np.cos(tilt) - dy * np.sin(tilt)
        ry = dx * np.sin(tilt) + dy * np.cos(tilt)
        jitter = level.corner_jitter
        tx = cx + rx * (1 - level.margin * 0.5) + rng.uniform(-jitter, jitter) * width
        ty = cy + ry * (1 - level.margin * 0.5) + rng.uniform(-jitter, jitter) * height
        target.append((float(tx), float(ty)))
    coefficients = _perspective_coefficients(target, [(float(x), float(y)) for x, y in corners])
    image = Image.fromarray((np.clip(page, 0, 1) * 255).round().astype(np.uint8), "RGB")
    warped = image.transform(
        (canvas_w, canvas_h),
        Image.Transform.PERSPECTIVE,
        coefficients,
        Image.Resampling.BICUBIC,
        fillcolor=(0, 0, 0),
    )
    paper = Image.new("L", (width, height), 255).transform(
        (canvas_w, canvas_h),
        Image.Transform.PERSPECTIVE,
        coefficients,
        Image.Resampling.BILINEAR,
        fillcolor=0,
    )
    alpha = np.asarray(paper, dtype=np.float32)[..., None] / 255
    if level.margin:
        desk = _desk(canvas_w, canvas_h, rng, np_rng)
    else:
        desk = np.ones((canvas_h, canvas_w, 3), np.float32)
    photo = np.asarray(warped, dtype=np.float32) / 255 * alpha + desk * (1 - alpha)
    return photo.astype(np.float32)


def _motion_blur(image: Image3, length: int, rng: random.Random) -> Image3:
    angle = rng.uniform(0, np.pi)
    total = np.zeros_like(image)
    for step in range(length):
        offset = step - length // 2
        dy, dx = round(offset * np.sin(angle)), round(offset * np.cos(angle))
        total += np.roll(image, (dy, dx), axis=(0, 1))
    return (total / length).astype(np.float32)


def photograph(
    pdf: bytes,
    annotations: tuple[Annotation, ...],
    anchors: dict[str, Box],
    noise: int,
    seed: int,
) -> bytes:
    """The JPEG photo of the printed invoice at noise level `noise` (0 to 3)."""
    level = LEVELS[noise]
    rng = random.Random(seed)
    np_rng = np.random.default_rng(seed)
    page = (np.asarray(rasterize(pdf), dtype=np.float32) / 255).astype(np.float32)
    annotate(page, annotations, anchors, rng, np_rng)
    if noise:
        page *= np.array((1.0, 0.99, 0.955), np.float32)
    for index in range(level.folds):
        vertical = index == 1
        size = page.shape[1] if vertical else page.shape[0]
        position = int(size * (0.5 if vertical else rng.choice((1 / 3, 2 / 3))))
        _fold(page, position, vertical=vertical, strength=rng.uniform(0.7, 1.0))
    shot = _shoot(page, level, rng, np_rng)
    shot *= _lighting(shot.shape, level, rng)[..., None]
    if level.motion:
        shot = _motion_blur(shot, level.motion, rng)
    shot = (shot - 0.5) * level.contrast + 0.5 - (1 - level.contrast) * 0.15
    shot += np_rng.normal(0, level.noise, shot.shape).astype(np.float32)
    image = Image.fromarray((np.clip(shot, 0, 1) * 255).round().astype(np.uint8), "RGB")
    if level.blur:
        image = image.filter(ImageFilter.GaussianBlur(level.blur))
    ratio = level.long_side / max(image.size)
    if ratio < 1:
        size = (round(image.width * ratio), round(image.height * ratio))
        image = image.resize(size, Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=level.quality, optimize=False, progressive=False)
    return buffer.getvalue()


def save_preview(images: list[bytes], path: Path) -> None:
    """A contact sheet of photos, for looking at the dataset."""
    thumbs = [Image.open(io.BytesIO(data)).convert("RGB") for data in images]
    for thumb in thumbs:
        thumb.thumbnail((600, 800))
    sheet = Image.new("RGB", (600 * len(thumbs), 800), "white")
    for index, thumb in enumerate(thumbs):
        sheet.paste(thumb, (600 * index, 0))
    sheet.save(path)
