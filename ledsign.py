"""Minimal driver for a CoolLEDX Bluetooth LE LED sign.

Protocol notes (from the reverse-engineered coolledx-driver project):
  * GATT service 0xFFF0, characteristic 0xFFF1 (write + notify).
  * Each command is framed:  0x01 | escape(len16_be + payload) | 0x03
    where escape maps 0x01->02 05, 0x02->02 06, 0x03->02 07.
  * Simple commands are 2 bytes: <cmd> <value>.
  * Bulk data (text/image) is split into 128-byte chunks, each:
        <cmd> 00 <total_len16> <chunk_idx16> <chunk_len8> <data...> <xor>
  * Pixels are packed column by column, top pixel = MSB, one bit-plane per
    colour (all R bytes, then all G, then all B) -> 7 colours + black.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
import logging
import os
from pathlib import Path

from bleak import BleakClient, BleakScanner
from PIL import Image, ImageDraw, ImageFont

CONFIG_PATH = Path(__file__).resolve().parent / "data" / "config.json"
CHAR_UUID = "0000fff1-0000-1000-8000-00805f9b34fb"

WIDTH, HEIGHT = 96, 16
# Bitmap fonts bundled in fonts/ (see fonts/README.md for sources and licences).
# key -> (menu label, file name without .pil/.pbm)
FONTS_DIR = Path(__file__).resolve().parent / "fonts"
FONTS = {
    "light": ("Light", "ark-pixel-12"),
    "light-alt": ("Light (alt)", "cozette"),
    "small": ("Small", "spleen-6x12"),
    "bold": ("Bold", "spleen-8x16"),
}
DEFAULT_FONT = "bold"
LETTER_GAP = 1   # blank LED columns between letters
SPACE_WIDTH = 4  # minimum blank LED columns for a space between words
SPACE_SCALE = 0.75  # word space, as a share of the font's own space width
# Pillow's bitmap fonts only hold Latin-1, so swap common "smart" punctuation
# for plain equivalents, which match the font better than a fallback glyph.
_PLAIN = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"',
                        "–": "-", "—": "-", "…": "..."})
# Other characters the bitmap fonts lack (→, €, Greek, ★…) are drawn from this
# TrueType font, scaled to the bitmap font's capital height. Characters it lacks
# too, such as colour emoji, are left as a gap.
FALLBACK_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",       # Debian/Ubuntu
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",     # Fedora
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",                   # Arch
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",       # macOS
    "C:/Windows/Fonts/seguisym.ttf",                              # Windows
]
FALLBACK_FONT = os.environ.get("LEDSIGN_FALLBACK_FONT") or next(
    (f for f in FALLBACK_CANDIDATES if Path(f).exists()), None)

def default_address() -> str | None:
    """Sign address from $LEDSIGN_ADDRESS, else "address" in data/config.json."""
    if os.environ.get("LEDSIGN_ADDRESS"):
        return os.environ["LEDSIGN_ADDRESS"]
    try:
        return json.loads(CONFIG_PATH.read_text()).get("address") or None
    except (OSError, ValueError):
        return None

CMD_TEXT = 0x02
CMD_IMAGE = 0x03
CMD_ANIMATION = 0x04
CMD_MODE = 0x06
CMD_SPEED = 0x07
CMD_BRIGHTNESS = 0x08
CMD_SWITCH = 0x09

MODES = {"static": 1, "left": 2, "right": 3, "up": 4, "down": 5,
         "snow": 6, "picture": 7, "laser": 8}
COLORS = {"red": (255, 0, 0), "green": (0, 255, 0), "blue": (0, 0, 255),
          "yellow": (255, 255, 0), "cyan": (0, 255, 255),
          "magenta": (255, 0, 255), "white": (255, 255, 255),
          "black": (0, 0, 0)}

log = logging.getLogger("ledsign")


# ---------------------------------------------------------------- encoding

def _escape(data: bytes) -> bytes:
    out = bytearray()
    for b in data:
        if b in (0x01, 0x02, 0x03):
            out += bytes([0x02, b + 0x04])
        else:
            out.append(b)
    return bytes(out)


def frame(payload: bytes) -> bytes:
    return b"\x01" + _escape(len(payload).to_bytes(2, "big") + payload) + b"\x03"


def chunk_data(data: bytes, cmd: int) -> list[bytes]:
    chunks = []
    for idx, start in enumerate(range(0, len(data), 128)):
        part = data[start:start + 128]
        body = (b"\x00" + len(data).to_bytes(2, "big") + idx.to_bytes(2, "big")
                + bytes([len(part)]) + part)
        xor = 0
        for b in body:
            xor ^= b
        chunks.append(bytes([cmd]) + body + bytes([xor]))
    return chunks


@functools.lru_cache(maxsize=None)
def _font(key: str) -> tuple[ImageFont.ImageFont, int]:
    """Load a bundled font and the y offset that centres it vertically.

    The offset centres tall letters plus descenders ("Hdlgjy"), and is the
    same for every letter so they share a baseline. It moves down only if a
    lowercase accent (é, ü, ñ) would run off the top. Accented capitals
    (Å, É) may lose their top row or two: keeping room for them would push
    every ordinary message off-centre.
    """
    if key not in FONTS:
        raise ValueError(f"unknown font {key!r}; choose from {', '.join(FONTS)}")
    font = ImageFont.load(str(FONTS_DIR / f"{FONTS[key][1]}.pil"))

    def lit_rows(s: str) -> tuple[int, int]:
        # measured on drawn dots, not the font's cell size, which includes blank rows
        img = Image.new("1", (200, 3 * HEIGHT), 0)
        ImageDraw.Draw(img).text((0, HEIGHT), s, font=font, fill=1)
        _, top, _, bottom = img.getbbox()
        return top - HEIGHT, bottom - HEIGHT

    top, bottom = lit_rows("Hdlgjy")
    y = (HEIGHT - (bottom - top)) // 2 - top
    accent_top = lit_rows("éüñ")[0] + y
    return font, y - min(0, accent_top)


def _draw_glyph(ch: str, font: ImageFont.ImageFont | ImageFont.FreeTypeFont,
                y: int) -> Image.Image | None:
    """`ch` as a HEIGHT-tall mask cropped to its lit columns, or None if it lights nothing."""
    img = Image.new("1", (40, HEIGHT), 0)
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"  # no anti-aliasing: each LED is on or off
    draw.text((10, y), ch, font=font, fill=1)
    box = img.getbbox()
    return None if box is None else img.crop((box[0], 0, box[2], HEIGHT))


def _fit_glyph(ch: str, font: ImageFont.FreeTypeFont, y: int) -> Image.Image | None:
    """Like _draw_glyph, for the fallback font. A symbol that would run off the
    top or bottom of the panel (😀 is taller than a capital) is moved just far
    enough to fit; one taller than the panel is first shrunk until it fits."""
    while True:
        img = Image.new("1", (60, 3 * HEIGHT), 0)  # room above and below the panel
        draw = ImageDraw.Draw(img)
        draw.fontmode = "1"
        draw.text((10, HEIGHT + y), ch, font=font, fill=1)
        box = img.getbbox()
        if box is None:
            return None
        left, top, right, bottom = box
        if bottom - top <= HEIGHT or font.size <= 6:
            break
        font = font.font_variant(size=font.size - 1)
    if top < HEIGHT:              # sticks out above: top row of the panel
        window = top
    elif bottom > 2 * HEIGHT:     # sticks out below: bottom row of the panel
        window = bottom - HEIGHT
    else:                         # fits where it is
        window = HEIGHT
    return img.crop((left, window, right, window + HEIGHT))


@functools.lru_cache(maxsize=None)
def _fallback(key: str) -> tuple[ImageFont.FreeTypeFont, int, bytes | None] | None:
    """FALLBACK_FONT sized so its capital "H" is as tall as the bitmap font's,
    with the y offset that puts both on the same baseline. Also returns the
    font's "missing character" box, to tell missing characters apart."""
    if not FALLBACK_FONT:
        return None
    _, cap_top, _, base = _glyph("H", key).getbbox()
    for size in range(6, 2 * HEIGHT):
        font = ImageFont.truetype(FALLBACK_FONT, size)
        _, top, _, bottom = font.getbbox("H")
        if bottom - top >= base - cap_top:
            break
    y = base - bottom
    missing = _fit_glyph("\U0010FFFD", font, y)  # private-use: in no font
    return font, y, None if missing is None else missing.tobytes()


@functools.lru_cache(maxsize=4096)
def _glyph(ch: str, key: str) -> Image.Image | None:
    """One character as a HEIGHT-tall mask cropped to its lit columns
    (None if it lights nothing, e.g. a space or a character no font has).

    Characters the bitmap font lacks come from FALLBACK_FONT. Pillow's bitmap
    fonts can't take anything outside Latin-1, so those never reach it."""
    if ch.isspace():
        return None
    if ord(ch) < 256:
        g = _draw_glyph(ch, *_font(key))
        if g is not None:
            return g
    fb = _fallback(key)
    if fb is None:
        return None
    font, y, missing = fb
    g = _fit_glyph(ch, font, y)
    return None if g is None or g.tobytes() == missing else g


@functools.lru_cache(maxsize=None)
def _space(key: str) -> int:
    """Blank columns for a space: wider fonts get wider spaces. Less than the
    font's own space, because letters are packed tighter than the font packs them."""
    return max(SPACE_WIDTH, round(SPACE_SCALE * _font(key)[0].getlength(" ")))


def _layout(text: str, font: str) -> tuple[list[tuple[int, int, Image.Image]], int]:
    """Place letters with exactly LETTER_GAP blank columns between them.

    Returns ([(x, character index, mask), ...], total width). The font's own
    spacing is ignored: it rounds unevenly at this size.
    """
    placed, x, prev_letter = [], 0, False
    for i, ch in enumerate(text.translate(_PLAIN)):
        g = _glyph(ch, font)
        if g is None:
            x += _space(font)
            prev_letter = False
            continue
        if prev_letter:
            x += LETTER_GAP
        placed.append((x, i, g))
        x += g.width
        prev_letter = True
    return placed, (placed[-1][0] + placed[-1][2].width if placed else 0)


def render_text(text: str, color: str | list[str] = "red", center: bool = True,
                font: str = DEFAULT_FONT) -> Image.Image:
    """Render text to a 1-bit-per-channel RGB image HEIGHT px tall.

    `color` is one colour name, or a list cycled across the characters.
    `font` is a key of FONTS.
    """
    colors = [color] if isinstance(color, str) else color
    placed, text_w = _layout(text, font)
    width = max(WIDTH, text_w) if center else max(1, text_w)
    img = Image.new("RGB", (width, HEIGHT), COLORS["black"])
    x0 = (width - text_w) // 2
    for x, i, mask in placed:
        img.paste(COLORS[colors[i % len(colors)]], (x0 + x, 0, x0 + x + mask.width, HEIGHT), mask)
    return img


def text_width(text: str, font: str = DEFAULT_FONT) -> int:
    return _layout(text, font)[1]


def pack_pixels(img: Image.Image) -> bytes:
    w, h = img.size
    assert h % 8 == 0
    planes = [bytearray(), bytearray(), bytearray()]
    px = img.load()
    for x in range(w):
        for y0 in range(0, h, 8):
            acc = [0, 0, 0]
            for y in range(y0, y0 + 8):
                p = px[x, y]
                for c in range(3):
                    acc[c] = (acc[c] << 1) | (1 if p[c] > 127 else 0)
            for c in range(3):
                planes[c].append(acc[c])
    return bytes(planes[0] + planes[1] + planes[2])


def text_payload(text: str, img: Image.Image) -> bytes:
    pix = pack_pixels(img)
    n = min(len(text), 80)
    meta = bytes([0x30] * n) + bytes(80 - n)
    return bytes(24) + bytes([n]) + meta + len(pix).to_bytes(2, "big") + pix


def animation_payload(frames: list[Image.Image], speed: int) -> bytes:
    """Frames must be exactly WIDTH x HEIGHT. Layout: 24 zero bytes, frame
    count, speed (16-bit BE), then R planes of all frames, G of all, B of all."""
    planes = [bytearray(), bytearray(), bytearray()]
    plane_len = WIDTH * HEIGHT // 8
    for f in frames:
        assert f.size == (WIDTH, HEIGHT), f.size
        packed = pack_pixels(f.convert("RGB"))
        for c in range(3):
            planes[c] += packed[c * plane_len:(c + 1) * plane_len]
    return (bytes(24) + bytes([len(frames)]) + speed.to_bytes(2, "big")
            + bytes(planes[0] + planes[1] + planes[2]))


RAINBOW = ["red", "yellow", "green", "cyan", "blue", "magenta"]


def _border(img: Image.Image, phase: int, color: str, spacing: int = 4) -> None:
    """Light every `spacing`-th pixel around the edge, shifted by phase."""
    w, h = img.size
    ring = ([(x, 0) for x in range(w)] + [(w - 1, y) for y in range(1, h)]
            + [(x, h - 1) for x in range(w - 2, -1, -1)]
            + [(0, y) for y in range(h - 2, 0, -1)])
    for i, p in enumerate(ring):
        if (i - phase) % spacing == 0:
            img.putpixel(p, COLORS[color])


def effect_frames(text: str, effect: str, color: str = "red",
                  font: str = DEFAULT_FONT) -> list[Image.Image]:
    if effect == "blink":
        return [render_text(text, color, font=font), Image.new("RGB", (WIDTH, HEIGHT))]
    if effect == "rainbow":   # colours march through the letters
        return [render_text(text, RAINBOW[f:] + RAINBOW[:f], font=font) for f in range(len(RAINBOW))]
    if effect == "cycle":     # whole word changes colour
        return [render_text(text, c, font=font) for c in RAINBOW]
    if effect == "marquee":   # chasing lights around the word
        frames = []
        for f in range(4):
            img = render_text(text, color, font=font)
            _border(img, f, "yellow" if color != "yellow" else "white")
            frames.append(img)
        return frames
    if effect == "terminal":  # "$ " prompt, then the text types out
        return typing_frames(text, color)
    if effect == "typing":    # the same without the prompt
        return typing_frames(text, color, prompt="")
    raise ValueError(f"unknown effect {effect}")


EFFECTS = ["blink", "rainbow", "cycle", "marquee", "terminal", "typing"]

TYPE_FONT = "bold"     # monospaced (Spleen 8x16), so letters line up in cells
TYPE_CELL = 8          # px per character: 12 characters fit across the panel
MAX_ANIM_FRAMES = 120


def typing_frames(text: str, color: str = "white", prompt: str = "$ ",
                  lead: int = 8, hold: int = 24, blink: int = 4) -> list[Image.Image]:
    """A terminal line: a prompt, then `text` typed one character per frame
    behind a block cursor. Once the line is wider than the panel, the view
    slides along to keep the cursor in sight. The cursor blinks before
    typing starts and after it ends. Long text types several characters per
    frame so the animation stays under MAX_ANIM_FRAMES."""
    prompt_color = "cyan" if color == "green" else "green"
    cursor_color = "white" if color != "white" else "yellow"
    text = text.translate(_PLAIN)
    line = [(ch, prompt_color) for ch in prompt] + [(ch, color) for ch in text]
    # block cursor: the height of a capital letter, plus a row either side
    _, top, _, bottom = _glyph("H", TYPE_FONT).getbbox()
    cur_top, cur_bot = max(0, top - 1), min(HEIGHT - 1, bottom)

    canvas = Image.new("RGB", ((len(line) + 2) * TYPE_CELL, HEIGHT))
    for i, (ch, c) in enumerate(line):
        g = _glyph(ch, TYPE_FONT)
        if g is not None:   # centred in its cell
            x = i * TYPE_CELL + (TYPE_CELL - g.width) // 2
            canvas.paste(COLORS[c], (x, 0, x + g.width, HEIGHT), g)

    def frame(n_chars: int, cursor: bool) -> Image.Image:
        """Show the prompt plus the first n_chars of text."""
        pos = len(prompt) + n_chars           # cursor cell
        cx = pos * TYPE_CELL
        offset = max(0, cx + TYPE_CELL - WIDTH)
        f = Image.new("RGB", (WIDTH, HEIGHT))
        if cx > offset:   # only the characters typed so far
            f.paste(canvas.crop((offset, 0, cx, HEIGHT)), (0, 0))
        if cursor:
            ImageDraw.Draw(f).rectangle((cx - offset + 1, cur_top, cx - offset + TYPE_CELL - 2, cur_bot),
                                        fill=COLORS[cursor_color])
        return f

    frames = []
    for i in range(lead):                         # cursor blinks at the empty prompt
        frames.append(frame(0, (i // blink) % 2 == 0))
    budget = MAX_ANIM_FRAMES - lead - hold
    step = max(1, -(-len(text) // budget))        # characters per frame
    for n in range(step, len(text) + step, step):
        frames.append(frame(min(n, len(text)), True))
    for i in range(hold):                         # then blinks after the last character
        frames.append(frame(len(text), (i // blink) % 2 == 1))
    return frames


def gif_frames(path: str) -> list[Image.Image]:
    """Load an animated GIF, composite frames, fit them into WIDTH x HEIGHT."""
    src = Image.open(path)
    out, canvas = [], None
    for i in range(getattr(src, "n_frames", 1)):
        src.seek(i)
        layer = src.convert("RGBA")
        canvas = layer if canvas is None else Image.alpha_composite(canvas, layer)
        fr = canvas.convert("RGB")
        fr.thumbnail((WIDTH, HEIGHT))
        bg = Image.new("RGB", (WIDTH, HEIGHT))
        bg.paste(fr, ((WIDTH - fr.width) // 2, (HEIGHT - fr.height) // 2))
        out.append(bg)
    return out


# ---------------------------------------------------------------- device

class Sign:
    def __init__(self, address: str, on_disconnect=None):
        self.address = address
        self.client: BleakClient | None = None
        self._ack: asyncio.Event = asyncio.Event()
        self._on_disconnect = on_disconnect

    @property
    def is_connected(self) -> bool:
        return bool(self.client and self.client.is_connected)

    async def __aenter__(self) -> "Sign":
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.disconnect()

    async def connect(self) -> None:
        cb = (lambda _c: self._on_disconnect()) if self._on_disconnect else None
        self.client = BleakClient(self.address, timeout=20, disconnected_callback=cb)
        await self.client.connect()
        await self.client.start_notify(CHAR_UUID, self._on_notify)
        log.info("connected to %s (mtu %d)", self.address, self.client.mtu_size)

    async def disconnect(self) -> None:
        if self.client and self.client.is_connected:
            await self.client.disconnect()

    def _on_notify(self, _sender, data: bytearray) -> None:
        log.debug("notify: %s", data.hex())
        self._ack.set()

    async def _write(self, payload: bytes, wait_ack: bool) -> None:
        assert self.client is not None
        self._ack.clear()
        # FFF1 only supports write-without-response, so split each frame into
        # packets that fit the negotiated MTU; the sign reassembles using the
        # 0x01 ... 0x03 framing.
        data = frame(payload)
        step = max(20, self.client.mtu_size - 3)
        for i in range(0, len(data), step):
            await self.client.write_gatt_char(CHAR_UUID, data[i:i + step], response=False)
            await asyncio.sleep(0.02)
        if wait_ack:
            try:
                await asyncio.wait_for(self._ack.wait(), timeout=5)
            except asyncio.TimeoutError:
                log.warning("no ack for %s", payload[:8].hex())

    async def simple(self, cmd: int, value: int) -> None:
        await self._write(bytes([cmd, value & 0xFF]), wait_ack=False)

    async def set_mode(self, mode: str) -> None:
        await self.simple(CMD_MODE, MODES[mode])

    async def set_brightness(self, level: int) -> None:
        await self.simple(CMD_BRIGHTNESS, level)

    async def set_speed(self, speed: int) -> None:
        await self.simple(CMD_SPEED, speed)

    async def power(self, on: bool) -> None:
        await self.simple(CMD_SWITCH, 1 if on else 0)

    async def show_text(self, text: str, color: str = "red",
                        mode: str = "static", font: str = DEFAULT_FONT) -> None:
        await self.show_image(render_text(text, color, center=True, font=font), mode, label=text)

    async def show_image(self, img: Image.Image, mode: str = "static",
                         label: str = "image") -> None:
        """Send a HEIGHT-px-tall picture (any width) using the text command:
        the sign displays the pixels and ignores the character metadata."""
        for chunk in chunk_data(text_payload(label, img), CMD_TEXT):
            await self._write(chunk, wait_ack=True)
        await self.set_mode(mode)

    async def show_animation(self, frames: list[Image.Image], speed: int = 512) -> None:
        payload = animation_payload(frames, speed)
        log.info("animation: %d frames, %d bytes", len(frames), len(payload))
        for chunk in chunk_data(payload, CMD_ANIMATION):
            await self._write(chunk, wait_ack=True)


# ---------------------------------------------------------------- CLI

async def scan(timeout: float = 10.0) -> list[dict]:
    """Find nearby CoolLED-family signs and decode their advertised size."""
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    signs = []
    for dev, adv in found.values():
        name = adv.local_name or dev.name or ""
        if not name.startswith("CoolLED"):
            continue
        info = {"address": dev.address, "name": name, "rssi": adv.rssi}
        for data in adv.manufacturer_data.values():
            # observed layout: 6 bytes MAC, height, width (16-bit BE), colour mode, firmware
            if len(data) >= 11:
                info.update(height=data[6], width=int.from_bytes(data[7:9], "big"),
                            color_mode={0: "mono", 1: "7-colour", 2: "full RGB"}.get(data[9], data[9]),
                            firmware=data[10])
        signs.append(info)
    return sorted(signs, key=lambda s: -(s["rssi"] or -999))


async def _services(address: str) -> None:
    async with BleakClient(address, timeout=20) as c:
        for s in c.services:
            print(f"service {s.uuid}")
            for ch in s.characteristics:
                print(f"   char {ch.uuid}  {','.join(ch.properties)}")


async def _main() -> None:
    ap = argparse.ArgumentParser(description="Control the CoolLEDX door sign")
    ap.add_argument("--address", default=default_address(),
                    help="sign BLE address (default: $LEDSIGN_ADDRESS or data/config.json)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan", help="find nearby CoolLED signs (read-only)")
    sub.add_parser("services", help="list GATT services (read-only)")
    t = sub.add_parser("text", help="show text")
    t.add_argument("text")
    t.add_argument("--color", default="red", choices=[c for c in COLORS if c != "black"])
    t.add_argument("--mode", default="static", choices=list(MODES))
    t.add_argument("--font", default=DEFAULT_FONT, choices=list(FONTS))
    an = sub.add_parser("anim", help="animated text effect")
    an.add_argument("text")
    an.add_argument("--effect", default="rainbow", choices=EFFECTS)
    an.add_argument("--color", default="red", choices=[c for c in COLORS if c != "black"])
    an.add_argument("--font", default=DEFAULT_FONT, choices=list(FONTS))
    an.add_argument("--speed", type=int, default=512, help="frame delay (larger = slower)")
    an.add_argument("--preview", metavar="PNG", help="save frames to an image instead of sending")
    g = sub.add_parser("gif", help="play an animated GIF")
    g.add_argument("path")
    g.add_argument("--speed", type=int, default=512)
    b = sub.add_parser("brightness")
    b.add_argument("level", type=int)
    sp = sub.add_parser("speed")
    sp.add_argument("speed", type=int)
    sub.add_parser("on")
    sub.add_parser("off")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(levelname)s %(message)s")
    if a.cmd == "scan":
        signs = await scan()
        if not signs:
            print("No CoolLED signs found. Is the phone app disconnected? (Signs stop advertising while connected.)")
        for s_ in signs:
            print(f"{s_['address']}  {s_['name']:<10} rssi {s_['rssi']:>4}  "
                  f"{s_.get('width', '?')}x{s_.get('height', '?')} {s_.get('color_mode', '')}")
        print("\nTip: unplug your sign and scan again; the address that disappears is yours.")
        return
    if not a.address:
        ap.error("no sign address: run 'scan', then set LEDSIGN_ADDRESS or pass --address")
    if a.cmd == "services":
        await _services(a.address)
        return
    frames = None
    if a.cmd == "anim":
        frames = effect_frames(a.text, a.effect, a.color, a.font)
        if a.preview:  # stack frames vertically, scaled up, for a quick look
            sheet = Image.new("RGB", (WIDTH, HEIGHT * len(frames) + len(frames) - 1), (40, 40, 40))
            for i, f in enumerate(frames):
                sheet.paste(f, (0, i * (HEIGHT + 1)))
            sheet.resize((sheet.width * 6, sheet.height * 6), Image.NEAREST).save(a.preview)
            return
    elif a.cmd == "gif":
        frames = gif_frames(a.path)
    async with Sign(a.address) as s:
        if frames is not None:
            await s.show_animation(frames, a.speed)
        elif a.cmd == "text":
            await s.show_text(a.text, a.color, a.mode, a.font)
        elif a.cmd == "brightness":
            await s.set_brightness(a.level)
        elif a.cmd == "speed":
            await s.set_speed(a.speed)
        else:
            await s.power(a.cmd == "on")


if __name__ == "__main__":
    asyncio.run(_main())
