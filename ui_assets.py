"""Rendered visuals for the UI: background, cards, buttons, the AI orb.

Tk cannot draw rounded corners, gradients or soft light, so these are drawn
once with PIL/numpy and shown as Canvas images. Nothing here runs per frame:
cards are rendered per size (cached), the orb per state as a short loop of
frames that the UI just cycles through.
"""

from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

# ── Design tokens ────────────────────────────────────────────────────────────
BG_TOP = (11, 20, 36)          # background gradient, top
BG_BOTTOM = (6, 10, 18)        # background gradient, bottom
CARD = (13, 22, 40)            # card surface (widgets sit on this flat colour)
CARD_RAISED = (19, 31, 54)
CARD_BORDER = (255, 255, 255, 20)


def hex_rgb(value: str) -> tuple[int, int, int]:
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))  # type: ignore[return-value]


def rgb_hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(int(c) for c in rgb[:3])


# ── Background & surfaces ────────────────────────────────────────────────────

def background(w: int, h: int) -> Image.Image:
    """Graphite-navy field with a soft blue light near the top centre."""
    w, h = max(1, w), max(1, h)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    t = (yy / h)[..., None]
    base = np.array(BG_TOP, np.float32) * (1 - t) + np.array(BG_BOTTOM, np.float32) * t
    d = np.sqrt(((xx - w * 0.55) / (w * 0.55)) ** 2 + ((yy - h * 0.05) / (h * 0.55)) ** 2)
    light = np.clip(1 - d, 0, 1)[..., None] ** 2 * np.array((16, 40, 84), np.float32)
    return Image.fromarray(np.clip(base + light, 0, 255).astype(np.uint8), "RGB")


def card(w: int, h: int, radius: int = 22, fill=CARD, border=CARD_BORDER,
         top_glow: int = 0, shadow: bool = True) -> Image.Image:
    """Rounded surface (RGBA, anti-aliased) with an optional soft top light."""
    s = 2                                            # supersample for smooth corners
    pad = 18 if shadow else 0
    W, H = (w + 2 * pad) * s, (h + 2 * pad) * s
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if shadow:
        sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle(
            (pad * s, (pad + 6) * s, (pad + w) * s, (pad + h + 6) * s), radius * s,
            fill=(0, 0, 0, 110))
        img = Image.alpha_composite(img, sh.filter(ImageFilter.GaussianBlur(12 * s)))
    body = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    box = (pad * s, pad * s, (pad + w) * s - 1, (pad + h) * s - 1)
    ImageDraw.Draw(body).rounded_rectangle(box, radius * s, fill=tuple(fill) + (255,),
                                           outline=border, width=s)
    if top_glow:
        # Light falls on the top of the card only; widgets live below it.
        glow = np.zeros((H, W, 4), np.uint8)
        g = np.clip(1 - np.arange(H, dtype=np.float32) / (top_glow * s), 0, 1) ** 1.6
        glow[..., 0], glow[..., 1], glow[..., 2] = 40, 90, 170
        glow[..., 3] = (g[:, None] * 70).astype(np.uint8)
        mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(mask).rounded_rectangle(box, radius * s, fill=255)
        glow_img = Image.fromarray(glow, "RGBA")
        glow_img.putalpha(Image.fromarray(np.minimum(glow[..., 3], np.array(mask)), "L"))
        body = Image.alpha_composite(body, glow_img)
    img = Image.alpha_composite(img, body)
    return img.resize((w + 2 * pad, h + 2 * pad), Image.LANCZOS)


@lru_cache(maxsize=64)
def circle_button(d: int, fill_top: tuple, fill_bottom: tuple, ring: tuple | None = None) -> Image.Image:
    s = 3
    D = d * s
    yy = np.linspace(0, 1, D, dtype=np.float32)[:, None]
    grad = np.array(fill_top, np.float32) * (1 - yy[..., None]) + np.array(fill_bottom, np.float32) * yy[..., None]
    grad = np.repeat(grad, D, axis=1)
    img = Image.fromarray(np.clip(grad, 0, 255).astype(np.uint8), "RGB").convert("RGBA")
    mask = Image.new("L", (D, D), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, D - 1, D - 1), fill=255)
    img.putalpha(mask)
    if ring:
        ImageDraw.Draw(img).ellipse((s, s, D - s - 1, D - s - 1), outline=ring, width=s)
    return img.resize((d, d), Image.LANCZOS)


@lru_cache(maxsize=64)
def pill(w: int, h: int, fill: tuple, border: tuple | None = None) -> Image.Image:
    s = 3
    img = Image.new("RGBA", (w * s, h * s), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle((0, 0, w * s - 1, h * s - 1), h * s // 2,
                                          fill=fill, outline=border, width=s if border else 0)
    return img.resize((w, h), Image.LANCZOS)


# ── The orb ──────────────────────────────────────────────────────────────────
# Each state: three gradient stops, brightness, how fast the inner bands move,
# how strongly the sphere breathes. Calm states move little — motion means
# the assistant is doing something.
ORB_STATES = {
    "IDLE":      dict(c=("#3a8fb0", "#2f5bc4", "#5946b8"), lum=0.70, bands=0.6, pulse=0.015),
    "LISTENING": dict(c=("#19e3ff", "#1f8bff", "#6a5cff"), lum=1.00, bands=1.0, pulse=0.025),
    "THINKING":  dict(c=("#4f8dff", "#7a5cff", "#c06bff"), lum=0.95, bands=2.2, pulse=0.02),
    "SPEAKING":  dict(c=("#16f2d0", "#14b4ff", "#3d6bff"), lum=1.08, bands=1.4, pulse=0.06),
    "ERROR":     dict(c=("#ff7a8a", "#e0335c", "#7a2050"), lum=0.90, bands=0.5, pulse=0.02),
    "PAUSED":    dict(c=("#4d6075", "#3c4d66", "#4b4a6a"), lum=0.55, bands=0.25, pulse=0.0),
}
ORB_FRAMES = 20


def _smooth(edge0, edge1, x):
    t = np.clip((x - edge0) / (edge1 - edge0), 0, 1)
    return t * t * (3 - 2 * t)


_HOLLOW = np.array((8, 13, 26), np.float32)        # inside of the sphere


def orb_frame(size: int, state: str, phase: float) -> Image.Image:
    """One frame of the orb, RGBA: it sits on gradients, so no fixed background."""
    spec = ORB_STATES.get(state, ORB_STATES["IDLE"])
    c1, c2, c3 = (np.array(hex_rgb(c), np.float32) for c in spec["c"])
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    u = (xx + 0.5) / size * 2 - 1
    v = (yy + 0.5) / size * 2 - 1
    r = np.sqrt(u * u + v * v)
    R = 0.70 * (1 + spec["pulse"] * math.sin(2 * math.pi * phase * 2))

    # Colour flows around the rim and slowly rotates.
    ang = np.arctan2(v, u) - 2 * math.pi * phase
    t3 = ((np.cos(ang) + 1) / 2)[..., None]
    rim = np.where(t3 < 0.5, c1 * (1 - t3 * 2) + c2 * (t3 * 2), c2 * (2 - t3 * 2) + c3 * (t3 * 2 - 1))
    light = 0.62 + 0.38 * np.clip(1 - ((u + 0.45) ** 2 + (v + 0.5) ** 2) / 2.2, 0, 1)
    rim = rim * light[..., None] * spec["lum"]

    # Hollow inner sphere, offset like a lens, with luminous latitude bands.
    cx, ri = 0.10 * R / 0.70, R * 0.80
    ru = np.sqrt((u - cx) ** 2 + v ** 2)
    hollow = _smooth(ri + 0.05, ri - 0.05, ru)[..., None]
    span = np.sqrt(np.clip(1 - ((u - cx) / ri) ** 2, 0, 1)) * ri
    # Band colour runs left→right (cyan → violet). Taking it from the rim's
    # angle produced a hard seam through the centre, where the angle jumps.
    h = np.clip((u + 1) / 2, 0, 1)[..., None]
    band_col = np.where(h < 0.5, c1 * (1 - h * 2) + c2 * (h * 2), c2 * (2 - h * 2) + c3 * (h * 2 - 1))
    bands = np.zeros_like(u)
    for k in range(4):
        lat = -0.66 + k * 0.34 + 0.09 * math.sin(2 * math.pi * (phase * spec["bands"] + k * 0.27))
        d = (v - lat * span) / (0.045 + 0.018 * k)
        fade = np.clip(1.25 - (u - cx + ri) / (2 * ri), 0, 1) ** 1.3
        bands += np.exp(-d * d) * fade * (0.55 + 0.45 * (1 - k / 4))
    # Light entering the hollow from its left edge gives the sphere depth.
    entry = np.exp(-((u - (cx - ri)) / 0.38) ** 2)
    inner = (_HOLLOW
             + band_col * np.clip(bands, 0, 1.3)[..., None] * 0.9 * spec["lum"]
             + band_col * entry[..., None] * 0.28 * spec["lum"])
    sphere = rim * (1 - hollow) + inner * hollow

    disc = _smooth(R + 0.012, R - 0.012, r)
    halo = np.exp(-((r - R) / 0.10) ** 2) * (r > R) * 0.55 * spec["lum"]
    glow_col = (c1 + c2) / 2
    alpha = np.clip(disc + halo * (1 - disc), 0, 1)
    rgb = (sphere * disc[..., None] + glow_col * (halo * (1 - disc))[..., None]) / np.maximum(alpha, 1e-4)[..., None]
    out = np.dstack([np.clip(rgb, 0, 255), alpha * 255]).astype(np.uint8)
    return Image.fromarray(out, "RGBA")


def orb_frames(size: int, state: str) -> list[Image.Image]:
    return [orb_frame(size, state, i / ORB_FRAMES) for i in range(ORB_FRAMES)]
