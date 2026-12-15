"""Build the "code rain decodes </>, then CODING types out" animation.

Original pixel art for the 96x16 sign. Run with the service up:

    .venv/bin/python make_coding.py              # build + save as a message
    .venv/bin/python make_coding.py --preview coding.gif

Green code rain falls across the panel; wherever a drop's white head passes
over the </> icon, that pixel stays lit. Then "CODING" types out in a
terminal font with a blinking cursor.

Tweak the glyph grids below; '.' is an LED that's off.
"""

from __future__ import annotations

import argparse
import random
import sys

from PIL import Image

import video
from ledsign import HEIGHT, WIDTH
from make_professor import MEDIA_DIR, api

GREEN = (0, 255, 0)
WHITE = (255, 255, 255)
CYAN = (0, 255, 255)
MAGENTA = (255, 0, 255)

# 10-row glyphs, 2 px strokes.
GLYPHS = {
    "<": ["....XX", "...XX.", "..XX..", ".XX...", "XX....",
          "XX....", ".XX...", "..XX..", "...XX.", "....XX"],
    ">": ["XX....", ".XX...", "..XX..", "...XX.", "....XX",
          "....XX", "...XX.", "..XX..", ".XX...", "XX...."],
    "/": ["....XX", "....XX", "...XX.", "...XX.", "..XX..",
          "..XX..", ".XX...", ".XX...", "XX....", "XX...."],
    "C": [".XXXX.", "XX..XX", "XX....", "XX....", "XX....",
          "XX....", "XX....", "XX....", "XX..XX", ".XXXX."],
    "O": [".XXXX.", "XX..XX", "XX..XX", "XX..XX", "XX..XX",
          "XX..XX", "XX..XX", "XX..XX", "XX..XX", ".XXXX."],
    "D": ["XXXXX.", "XX..XX", "XX..XX", "XX..XX", "XX..XX",
          "XX..XX", "XX..XX", "XX..XX", "XX..XX", "XXXXX."],
    "I": ["XXXX", ".XX.", ".XX.", ".XX.", ".XX.",
          ".XX.", ".XX.", ".XX.", ".XX.", "XXXX"],
    "N": ["XX..XX", "XXX.XX", "XXX.XX", "XXXXXX", "XXXXXX",
          "XX.XXX", "XX.XXX", "XX..XX", "XX..XX", "XX..XX"],
    "G": [".XXXX.", "XX..XX", "XX....", "XX....", "XX.XXX",
          "XX.XXX", "XX..XX", "XX..XX", "XX..XX", ".XXXX."],
}
TOP = 3          # glyph rows 3..12
GAP = 2          # px between letters
CURSOR_W = 5


def draw_glyph(px, ch: str, x0: int, color) -> int:
    """Draw one glyph; return its width."""
    rows = GLYPHS[ch]
    for y, row in enumerate(rows):
        for dx, c in enumerate(row):
            if c == "X" and 0 <= x0 + dx < WIDTH:
                px[x0 + dx, TOP + y] = color
    return len(rows[0])


def icon_layer() -> Image.Image:
    img = Image.new("RGB", (WIDTH, HEIGHT))
    px = img.load()
    x = 2
    for ch, col in (("<", CYAN), ("/", MAGENTA), (">", CYAN)):
        x += draw_glyph(px, ch, x, col) + 1
    return img


ICON_RIGHT = 2 + 3 * 7          # where the icon ends
WORD = "CODING"
WORD_W = sum(len(GLYPHS[c][0]) for c in WORD) + GAP * len(WORD) + CURSOR_W
WORD_X = ICON_RIGHT + (WIDTH - ICON_RIGHT - WORD_W) // 2 + 2


def typed(base: Image.Image, n: int, cursor: bool) -> Image.Image:
    f = base.copy()
    px = f.load()
    x = WORD_X
    for ch in WORD[:n]:
        x += draw_glyph(px, ch, x, GREEN) + GAP
    if cursor:
        for cx in range(x, x + CURSOR_W):
            for cy in range(TOP, TOP + 10):
                px[cx, cy] = WHITE
    return f


def rain(icon: Image.Image, seed: int = 7) -> list[Image.Image]:
    """Code rain that leaves the icon behind wherever a drop head passes."""
    rnd = random.Random(seed)
    ipx = icon.load()
    drops = []  # (column, start frame, speed px/frame, tail length)
    for x in range(WIDTH):
        n = 2 if x < ICON_RIGHT + 2 else rnd.choice((1, 1, 2))
        for _ in range(n):
            drops.append((x, rnd.randint(0, 14), rnd.choice((1, 2, 2)), rnd.randint(3, 6)))
    last = max(s + (HEIGHT + t) // v + 1 for _, s, v, t in drops)

    decoded = Image.new("RGB", (WIDTH, HEIGHT))
    dpx = decoded.load()
    frames = []
    for t in range(last + 1):
        f = decoded.copy()
        px = f.load()
        for x, start, speed, tail in drops:
            head = (t - start) * speed
            if head < 0:
                continue
            for y in range(max(0, head - tail), min(HEIGHT, head)):
                px[x, y] = GREEN
            # light every icon pixel the head moved over this frame
            for y in range(max(0, head - speed + 1), min(HEIGHT, head + 1)):
                if ipx[x, y] != (0, 0, 0):
                    dpx[x, y] = ipx[x, y]
            if 0 <= head < HEIGHT:
                px[x, head] = WHITE
        frames.append(f)
    # the decoded layer can lag one frame behind; end on the full icon
    frames.append(icon.copy())
    return frames


def build(type_frames: int = 2, blinks: int = 4) -> list[Image.Image]:
    icon = icon_layer()
    frames = rain(icon)
    frames += [icon.copy()] * 3
    for n in range(1, len(WORD) + 1):
        frames += [typed(icon, n, cursor=True)] * type_frames
    for _ in range(blinks):
        frames += [typed(icon, len(WORD), cursor=False)] * 4
        frames += [typed(icon, len(WORD), cursor=True)] * 4
    return frames


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", metavar="GIF", help="also write an enlarged preview GIF here")
    ap.add_argument("--delay", type=int, default=90, help="frame delay sent to the sign")
    ap.add_argument("--no-save", action="store_true", help="don't save it to the service")
    a = ap.parse_args()

    frames = build()
    if len(frames) > video.MAX_FRAMES:
        sys.exit(f"{len(frames)} frames exceeds {video.MAX_FRAMES}")
    print(f"{len(frames)} frames, {27 + len(frames) * WIDTH * HEIGHT * 3 // 8} bytes")

    if a.preview:
        big = [f.resize((WIDTH * 6, HEIGHT * 6), Image.NEAREST) for f in frames]
        big[0].save(a.preview, save_all=True, append_images=big[1:],
                    duration=a.delay, loop=0, disposal=2)
        print("preview:", a.preview)
    if a.no_save:
        return

    media = video.new_id()
    video.save_frames(frames, MEDIA_DIR / f"{media}.png")
    state = api("GET", "/api/state")
    presets = [p for p in state["presets"] if p["id"] != "coding"]
    presets.append({"id": "coding", "name": "Coding", "text": "",
                    "color": "white", "effect": "video", "mode": "static",
                    "speed": a.delay, "media": media})
    res = api("PUT", "/api/presets", presets)
    if "error" in res:
        sys.exit(res["error"])
    print(f"saved as message 'Coding' (media {media})")


if __name__ == "__main__":
    main()
