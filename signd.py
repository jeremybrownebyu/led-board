"""Door-sign daemon: holds the BLE connection, runs the schedule, serves a web UI.

    .venv/bin/python signd.py            # then open http://127.0.0.1:8765

Priority for what the sign shows:  override  >  weekly rules (top wins)  >  default.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from aiohttp import web
from PIL import Image, ImageDraw

import ledsign
import video
from ledsign import COLORS, DEFAULT_FONT, EFFECTS, FONTS, HEIGHT, MODES, WIDTH, Sign

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "data" / "config.json"
MEDIA_DIR = HERE / "data" / "media"      # rendered video animations (PNG strips)
UPLOAD_DIR = HERE / "data" / "uploads"   # raw uploaded videos, swept after a day
MAX_UPLOAD = 300 * 1024 * 1024
# The sign's "speed" unit for animations is not known yet; previews assume
# milliseconds per frame. Recalibrate here once measured on the real sign.
SPEED_MS = 1.0
HOST, PORT = "127.0.0.1", int(os.environ.get("SIGND_PORT", "8765"))
# Added to preview URLs by the web page. Browsers cache previews for an hour,
# so a new value on each restart makes them fetch fresh ones after code changes.
RENDER_VERSION = str(int(datetime.now().timestamp()))
TICK_SECONDS = 15
RESTART_AFTER = 3   # connect failures in a row before signd restarts itself
STUCK_SECONDS = 180  # restart if not connected and no attempt has finished in this long
OFF = "__off__"        # pseudo-preset: turn the display off
CUSTOM = "__custom__"  # pseudo-preset: one-off text stored inside the override

log = logging.getLogger("signd")

DEFAULT_CONFIG = {
    "address": None,           # sign BLE address; find it with `ledsign.py scan`
    "presets": [
        {"id": "available", "name": "Available", "text": "Come In", "color": "green", "effect": "none", "mode": "static", "speed": 512},
        {"id": "knock", "name": "Please Knock", "text": "Please Knock", "color": "yellow", "effect": "none", "mode": "static", "speed": 512},
        {"id": "busy", "name": "Busy", "text": "Busy", "color": "red", "effect": "none", "mode": "static", "speed": 512},
        {"id": "meeting", "name": "In a Meeting", "text": "In a Meeting", "color": "red", "effect": "none", "mode": "left", "speed": 512},
        {"id": "out", "name": "Out", "text": "Out", "color": "magenta", "effect": "none", "mode": "static", "speed": 512},
    ],
    "rules": [],
    "default": "knock",
    "override": None,          # {"preset": id, "until": iso-string | None}
    "brightness": None,        # None = don't touch the sign's brightness
}


# ------------------------------------------------------------------ config

def now() -> datetime:
    return datetime.now().astimezone()


def parse_iso(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.astimezone()


def load_config() -> dict:
    if CONFIG_PATH.exists():
        cfg = json.loads(CONFIG_PATH.read_text())
        for k, v in DEFAULT_CONFIG.items():
            cfg.setdefault(k, v)
        return cfg
    return json.loads(json.dumps(DEFAULT_CONFIG))


def save_config(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2))
    tmp.replace(CONFIG_PATH)


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def rule_matches(rule: dict, t: datetime) -> bool:
    """days: 0=Mon..6=Sun. A rule whose end <= start wraps past midnight."""
    start, end = _minutes(rule["start"]), _minutes(rule["end"])
    cur = t.hour * 60 + t.minute
    if start < end:
        return t.weekday() in rule["days"] and start <= cur < end
    # overnight: the part after midnight belongs to the previous day's rule
    if cur >= start:
        return t.weekday() in rule["days"]
    if cur < end:
        return (t.weekday() - 1) % 7 in rule["days"]
    return False


def resolve(cfg: dict, t: datetime) -> dict:
    """Which preset should be showing right now, and why."""
    ov = cfg.get("override")
    if ov:
        until = parse_iso(ov["until"]) if ov.get("until") else None
        if until is None or t < until:
            return {"preset": ov["preset"], "source": "override", "until": ov.get("until")}
    for i, r in enumerate(cfg["rules"]):
        if r.get("enabled", True) and rule_matches(r, t):
            return {"preset": r["preset"], "source": "rule", "rule": i}
    return {"preset": cfg["default"], "source": "default"}


def find_preset(cfg: dict, pid: str) -> dict | None:
    if pid == CUSTOM:
        ov = cfg.get("override")
        return ov.get("custom") if ov and ov["preset"] == CUSTOM else None
    return next((p for p in cfg["presets"] if p["id"] == pid), None)


def content_key(preset: dict | None) -> str:
    if preset is None:
        return OFF
    fields = ("text", "color", "effect", "mode", "speed", "media", "font")
    return json.dumps({k: preset.get(k) for k in fields}, sort_keys=True)


# ------------------------------------------------------------------ preview

def effective_mode(p: dict) -> str:
    """'auto' = hold still if the text fits on the panel, otherwise scroll left."""
    mode = p.get("mode", "static")
    if mode == "auto":
        if p.get("effect") == "image":
            width = preset_frames(p)[0].width
        else:
            width = ledsign.text_width(p["text"], p.get("font", DEFAULT_FONT))
        return "static" if width <= WIDTH else "left"
    return mode


def media_path(media_id: str) -> Path:
    return MEDIA_DIR / f"{video.check_id(media_id)}.png"


def preset_frames(p: dict) -> list[Image.Image]:
    if p.get("effect") == "video":
        return video.load_frames(media_path(p["media"]))
    if p.get("effect") == "image":   # one picture, possibly wider than the panel
        with Image.open(media_path(p["media"])) as im:
            return [im.convert("RGB")]
    font = p.get("font", DEFAULT_FONT)  # messages saved before fonts existed have none
    if p.get("effect", "none") != "none":
        return ledsign.effect_frames(p["text"], p["effect"], p["color"], font)
    return [ledsign.render_text(p["text"], p["color"], center=True, font=font)]


def _scroll_frames(img: Image.Image, mode: str, step: int = 2) -> list[Image.Image]:
    """Approximate the sign's built-in scrolling for the preview."""
    w, h = img.size
    frames = []
    if mode in ("left", "right"):
        rng = range(WIDTH, -w - 1, -step) if mode == "left" else range(-w, WIDTH + 1, step)
        for x in rng:
            f = Image.new("RGB", (WIDTH, HEIGHT))
            f.paste(img, (x, 0))
            frames.append(f)
    elif mode in ("up", "down"):
        crop = img.crop(((w - WIDTH) // 2, 0, (w - WIDTH) // 2 + WIDTH, h))
        rng = range(HEIGHT, -HEIGHT - 1, -1) if mode == "up" else range(-HEIGHT, HEIGHT + 1)
        for y in rng:
            f = Image.new("RGB", (WIDTH, HEIGHT))
            f.paste(crop, (0, y))
            frames.append(f)
    return frames


def _led_look(frame: Image.Image, scale: int = 5) -> Image.Image:
    out = Image.new("RGB", (WIDTH * scale, HEIGHT * scale), (8, 8, 8))
    d = ImageDraw.Draw(out)
    px = frame.load()
    for x in range(WIDTH):
        for y in range(HEIGHT):
            c = px[x, y]
            on = any(v > 127 for v in c)
            fill = tuple(255 if v > 127 else 0 for v in c) if on else (34, 34, 34)
            d.ellipse((x * scale + 0.5, y * scale + 0.5,
                       x * scale + scale - 1.5, y * scale + scale - 1.5), fill=fill)
    return out


def preview_gif(p: dict | None) -> bytes:
    if p is None:  # "off"
        frames, duration = [Image.new("RGB", (WIDTH, HEIGHT))], 1000
    else:
        frames = preset_frames(p)
        duration = max(20, min(5000, round(int(p.get("speed", 512)) * SPEED_MS)))
        mode = effective_mode(p)
        if p.get("effect", "none") in ("none", "image"):
            if mode in ("left", "right", "up", "down"):
                frames, duration = _scroll_frames(frames[0], mode), 40
            else:  # static or effects we can't simulate: show the centre
                img = frames[0]
                left = (img.width - WIDTH) // 2
                frames = [img.crop((left, 0, left + WIDTH, HEIGHT))]
    rendered = [_led_look(f) for f in frames]
    buf = io.BytesIO()
    rendered[0].save(buf, "GIF", save_all=True, append_images=rendered[1:],
                     duration=duration, loop=0, disposal=2)
    return buf.getvalue()


# ------------------------------------------------------------------ daemon

class Daemon:
    def __init__(self) -> None:
        self.cfg = load_config()
        self.address = os.environ.get("LEDSIGN_ADDRESS") or self.cfg.get("address")
        self.sign = Sign(self.address or "", on_disconnect=self._disconnected)
        self.wake = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.retry_now = asyncio.Event()     # set to skip the reconnect backoff wait
        self.lost_silently = False   # link died without a disconnect callback
        self.failures = 0            # connect attempts failed in a row
        self.last_attempt_done = time.monotonic()  # when a connect attempt last finished
        self.conn_state = "connecting"
        self.last_error: str | None = None
        self.shown_key: str | None = None    # what we last put on the sign
        self.shown_preset: str | None = None
        self.shown_at: str | None = None
        self.sending = False
        self.brightness_sent: int | None = None
        self.lock = asyncio.Lock()

    def _disconnected(self) -> None:
        log.warning("sign disconnected")
        self.last_attempt_done = time.monotonic()  # start the watchdog clock now
        self.conn_state = "disconnected"
        self.disconnected.set()

    def kick(self) -> None:
        self.wake.set()

    def _restart(self, why: str) -> None:
        """Replace this process with a fresh copy of signd (see connection_loop)."""
        log.warning("%s; restarting signd", why)
        logging.shutdown()
        os.execv(sys.executable, [sys.executable, *sys.argv])

    def reconnect(self) -> None:
        """Skip the remaining backoff wait and try to connect right away."""
        self.retry_now.set()

    # -- connection: keep it up forever (this also locks other phones out)
    async def connection_loop(self) -> None:
        if not self.address:
            self.conn_state = "disconnected"
            self.last_error = ("No sign address configured. Run '.venv/bin/python ledsign.py scan', "
                               "then set \"address\" in data/config.json or LEDSIGN_ADDRESS.")
            log.error(self.last_error)
            return
        backoff = 5
        while True:
            self.conn_state = "connecting"
            try:
                await self.sign.connect()
                self.conn_state = "connected"
                self.last_error = None
                self.failures = 0
                self.last_attempt_done = time.monotonic()
                backoff = 5
                # the sign may have been power-cycled or changed while we were away
                self.shown_key = None
                self.brightness_sent = None
                self.disconnected.clear()
                self.kick()
                await self.disconnected.wait()
            except Exception as e:  # noqa: BLE001
                self.conn_state = "disconnected"
                self.last_error = f"{type(e).__name__}: {e}"
                self.failures += 1
                self.last_attempt_done = time.monotonic()
                # On macOS a long-running process can get stuck unable to reach
                # the sign: after a silent drop macOS may keep holding the link
                # (so the sign stops advertising), and after long sleeps the
                # process's Bluetooth session can go stale even though a fresh
                # process sees the sign at once. Only a new process recovers, so
                # restart in place (same PID, same terminal). After a silent
                # drop do it at once; otherwise after RESTART_AFTER failures in
                # a row. If the sign really is out of range, this just restarts
                # every few minutes, which is harmless.
                if self.lost_silently:
                    self._restart(f"connect failed after a silent drop ({self.last_error})")
                if self.failures >= RESTART_AFTER:
                    self._restart(f"connect failed {self.failures} times in a row ({self.last_error})")
                log.warning("connect failed: %s (retry in %ss)", self.last_error, backoff)
            try:
                await self.sign.disconnect()
            except Exception:  # noqa: BLE001
                pass
            self.retry_now.clear()
            try:
                await asyncio.wait_for(self.retry_now.wait(), timeout=backoff)
                backoff = 5  # asked to retry now: start the backoff over
            except asyncio.TimeoutError:
                backoff = min(backoff * 2, 60)

    # -- scheduler: every tick (or when poked), make the sign match the plan
    async def schedule_loop(self) -> None:
        while True:
            # Watchdog: a connect attempt interrupted by macOS sleep can hang
            # forever (neither succeeding, failing nor timing out), so the
            # failure counter in connection_loop never advances. This loop
            # keeps running, so check from here and restart if stuck.
            stuck = time.monotonic() - self.last_attempt_done
            if self.address and self.conn_state != "connected" and stuck > STUCK_SECONDS:
                self._restart(f"no connect attempt has finished in {stuck:.0f}s")
            try:
                await self.apply()
            except Exception as e:  # noqa: BLE001
                self.last_error = f"{type(e).__name__}: {e}"
                log.exception("apply failed")
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=TICK_SECONDS)
            except asyncio.TimeoutError:
                pass

    async def apply(self) -> None:
        cfg = self.cfg
        # expire a finished override so the UI stops showing it
        ov = cfg.get("override")
        if ov and ov.get("until") and now() >= parse_iso(ov["until"]):
            cfg["override"] = None
            save_config(cfg)
        if not self.sign.is_connected:
            # macOS can drop the link during sleep without firing the
            # disconnect callback, which would leave connection_loop waiting
            # forever. Treat it as a disconnect so the loop reconnects.
            if self.conn_state == "connected":
                log.warning("sign connection lost without notice; reconnecting")
                self.lost_silently = True
                self._disconnected()
            return
        async with self.lock:
            want = resolve(cfg, now())
            preset = None if want["preset"] == OFF else find_preset(cfg, want["preset"])
            if want["preset"] != OFF and preset is None:
                return  # rule points at a deleted preset; leave sign alone
            b = cfg.get("brightness")
            if b is not None and b != self.brightness_sent:
                await self.sign.set_brightness(int(b))
                self.brightness_sent = b
            key = content_key(preset)
            if key == self.shown_key:
                return
            self.sending = True
            try:
                if preset is None:
                    log.info("turning display off")
                    await self.sign.power(False)
                else:
                    log.info("showing %s (%s)", preset["name"], want["source"])
                    if self.shown_key in (None, OFF):
                        await self.sign.power(True)
                    if preset.get("effect") == "image":
                        await self.sign.show_image(preset_frames(preset)[0], effective_mode(preset))
                    elif preset.get("effect", "none") != "none":
                        await self.sign.show_animation(preset_frames(preset), int(preset.get("speed", 512)))
                    else:
                        await self.sign.show_text(preset["text"], preset["color"], effective_mode(preset),
                                                  preset.get("font", DEFAULT_FONT))
                self.shown_key = key
                self.shown_preset = want["preset"]
                self.shown_at = now().isoformat(timespec="seconds")
            finally:
                self.sending = False

    def state(self) -> dict:
        want = resolve(self.cfg, now())
        return {
            **{k: self.cfg[k] for k in ("presets", "rules", "default", "override", "brightness")},
            "want": want,
            "shown": {"preset": self.shown_preset, "at": self.shown_at,
                      "in_sync": self.shown_key == content_key(
                          None if want["preset"] == OFF else find_preset(self.cfg, want["preset"]))},
            "connection": self.conn_state,
            "sending": self.sending,
            "error": self.last_error,
            "now": now().isoformat(timespec="seconds"),
            "options": {"colors": [c for c in COLORS if c != "black"],
                        "effects": ["none", *EFFECTS], "modes": ["auto", *MODES],
                        "fonts": [{"id": k, "label": v[0]} for k, v in FONTS.items()],
                        "default_font": DEFAULT_FONT, "render_version": RENDER_VERSION},
        }


# ------------------------------------------------------------------ web

def _validate_preset(p: dict) -> dict:
    out = {
        "id": str(p["id"])[:40],
        "name": str(p.get("name") or p.get("text") or "Animation")[:40],
        "text": str(p.get("text", ""))[:80],
        "color": p.get("color", "red"),
        "effect": p.get("effect", "none"),
        "mode": p.get("mode", "static"),
        "speed": max(1, min(65535, int(p.get("speed", 512)))),
    }
    if out["color"] not in COLORS or out["color"] == "black":
        raise ValueError(f"bad color {out['color']}")
    if out["effect"] in ("video", "image"):
        out["media"] = video.check_id(str(p.get("media", "")))
        if not media_path(out["media"]).exists():
            raise ValueError("that picture/animation file is missing")
        if out["mode"] not in MODES and out["mode"] != "auto":
            raise ValueError(f"bad mode {out['mode']}")
        return out
    if out["effect"] not in ("none", *EFFECTS):
        raise ValueError(f"bad effect {out['effect']}")
    out["font"] = p.get("font") or DEFAULT_FONT
    if out["font"] not in FONTS:
        raise ValueError(f"bad font {out['font']}")
    if out["mode"] not in MODES and out["mode"] != "auto":
        raise ValueError(f"bad mode {out['mode']}")
    if not out["text"].strip():
        raise ValueError("text is empty")
    return out


def _validate_rule(r: dict, ids: set[str]) -> dict:
    days = sorted({int(d) for d in r["days"] if 0 <= int(d) <= 6})
    for k in ("start", "end"):
        h, m = r[k].split(":")
        if not (0 <= int(h) <= 24 and 0 <= int(m) < 60):
            raise ValueError(f"bad time {r[k]}")
    if r["preset"] not in ids:
        raise ValueError(f"unknown message {r['preset']}")
    return {"days": days, "start": r["start"], "end": r["end"],
            "preset": r["preset"], "enabled": bool(r.get("enabled", True))}


def make_app(d: Daemon) -> web.Application:
    routes = web.RouteTableDef()

    def ok():
        save_config(d.cfg)
        d.kick()
        return web.json_response(d.state())

    @routes.get("/")
    async def index(_):
        return web.FileResponse(HERE / "static" / "index.html")

    @routes.get("/api/state")
    async def get_state(_):
        return web.json_response(d.state())

    @routes.put("/api/presets")
    async def put_presets(req):
        presets = [_validate_preset(p) for p in await req.json()]
        ids = [p["id"] for p in presets]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate message id")
        d.cfg["presets"] = presets
        valid = {*ids, OFF}
        d.cfg["rules"] = [r for r in d.cfg["rules"] if r["preset"] in valid]
        if d.cfg["default"] not in valid:
            d.cfg["default"] = ids[0] if ids else OFF
        ov = d.cfg.get("override")
        if ov and ov["preset"] not in valid | {CUSTOM}:
            d.cfg["override"] = None
        return ok()  # content_key comparison re-sends only if the shown message changed

    @routes.put("/api/rules")
    async def put_rules(req):
        ids = {p["id"] for p in d.cfg["presets"]} | {OFF}
        d.cfg["rules"] = [_validate_rule(r, ids) for r in await req.json()]
        return ok()

    @routes.put("/api/settings")
    async def put_settings(req):
        body = await req.json()
        ids = {p["id"] for p in d.cfg["presets"]} | {OFF}
        if "default" in body:
            if body["default"] not in ids:
                raise ValueError("unknown message")
            d.cfg["default"] = body["default"]
        if "brightness" in body:
            b = body["brightness"]
            d.cfg["brightness"] = None if b is None else max(0, min(255, int(b)))
        return ok()

    @routes.post("/api/override")
    async def set_override(req):
        body = await req.json()
        ids = {p["id"] for p in d.cfg["presets"]} | {OFF, CUSTOM}
        if body["preset"] not in ids:
            raise ValueError("unknown message")
        custom = None
        if body["preset"] == CUSTOM:
            c = body["custom"]
            custom = _validate_preset({**c, "id": CUSTOM, "name": c["text"]})
        until = None
        if body.get("minutes"):
            until = (now() + timedelta(minutes=int(body["minutes"]))).isoformat(timespec="seconds")
        elif body.get("until"):
            until = parse_iso(body["until"]).isoformat(timespec="seconds")
        d.cfg["override"] = {"preset": body["preset"], "until": until}
        if custom:
            d.cfg["override"]["custom"] = custom
        return ok()

    @routes.delete("/api/override")
    async def clear_override(_):
        d.cfg["override"] = None
        return ok()

    @routes.post("/api/resend")
    async def resend(_):
        d.shown_key = None
        return ok()

    @routes.post("/api/reconnect")
    async def reconnect(_):
        d.reconnect()  # no-op while connected: an attempt only happens after a drop
        return ok()

    # -- video -> animation
    @routes.post("/api/video/upload")
    async def video_upload(req):
        video.sweep(UPLOAD_DIR, set(), 24 * 3600)
        reader = await req.multipart()
        part = await reader.next()
        if part is None or part.name != "file":
            raise ValueError("no file")
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        uid = video.new_id()
        dest = UPLOAD_DIR / uid
        size = 0
        with dest.open("wb") as f:
            while chunk := await part.read_chunk(1 << 20):
                size += len(chunk)
                if size > MAX_UPLOAD:
                    f.close(); dest.unlink(missing_ok=True)
                    raise ValueError("file is too large (300 MB max)")
                f.write(chunk)
        try:
            if await asyncio.to_thread(video.is_still, dest):
                info = {"kind": "image", **await asyncio.to_thread(video.still_info, dest)}
            else:
                info = {"kind": "video", **await asyncio.to_thread(video.probe, dest)}
        except Exception:
            dest.unlink(missing_ok=True)
            raise ValueError("couldn't read that file as a picture or video")
        return web.json_response({"upload": uid, **info})

    @routes.post("/api/video/render")
    async def video_render(req):
        b = await req.json()
        src = UPLOAD_DIR / video.check_id(b["upload"])
        if not src.exists():
            raise ValueError("upload expired; please upload the video again")
        keep = {p.get("media") for p in d.cfg["presets"]}
        ov = d.cfg.get("override") or {}
        keep.add((ov.get("custom") or {}).get("media"))
        video.sweep(MEDIA_DIR, {k for k in keep if k}, 3600)
        threshold = max(1, min(254, int(b.get("threshold", 128))))
        dither = bool(b.get("dither", True))
        if await asyncio.to_thread(video.is_still, src):
            fit = b.get("fit", "fit")
            if fit not in video.STILL_FITS:
                raise ValueError("bad fit")
            ink = b.get("ink") or None
            if ink is not None and (ink not in COLORS or ink == "black"):
                raise ValueError("bad ink colour")
            img = await asyncio.to_thread(video.render_still, src, fit, threshold, dither,
                                          bool(b.get("remove_bg")), COLORS[ink] if ink else None)
            mid = video.new_id()
            MEDIA_DIR.mkdir(parents=True, exist_ok=True)
            if img.height > HEIGHT:  # full-width picture taller than the panel: pan it
                frames = video.vertical_scroll_frames(img)
                await asyncio.to_thread(video.save_frames, frames, media_path(mid))
                return web.json_response({"media": mid, "kind": "video", "frames": len(frames),
                                          "width": WIDTH, "height": img.height,
                                          "bytes": 27 + len(frames) * WIDTH * HEIGHT * 3 // 8})
            await asyncio.to_thread(img.save, media_path(mid))
            return web.json_response({"media": mid, "kind": "image", "frames": 1, "width": img.width,
                                      "bytes": 107 + img.width * HEIGHT * 3 // 8})
        start = max(0.0, float(b.get("start", 0)))
        length = max(0.1, min(60.0, float(b.get("length", 3))))
        frames = max(1, min(video.MAX_FRAMES, int(b.get("frames", 24))))
        fit = b.get("fit", "fit")
        if fit not in video.FITS:
            raise ValueError("bad fit")
        imgs = await asyncio.to_thread(video.render, src, start, length, frames, fit, threshold, dither)
        mid = video.new_id()
        await asyncio.to_thread(video.save_frames, imgs, media_path(mid))
        return web.json_response({"media": mid, "frames": len(imgs),
                                  "bytes": 27 + len(imgs) * WIDTH * HEIGHT * 3 // 8})

    @routes.get("/api/preview.gif")
    async def preview(req):
        q = req.query
        if q.get("id") == OFF:
            p = None
        else:
            p = _validate_preset({"id": "preview", **{k: q[k] for k in q if k != "id"}})
        data = await asyncio.to_thread(preview_gif, p)
        return web.Response(body=data, content_type="image/gif",
                            headers={"Cache-Control": "max-age=3600"})

    @web.middleware
    async def errors(req, handler):
        try:
            return await handler(req)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
            return web.json_response({"error": str(e)}, status=400)
        except subprocess.CalledProcessError as e:
            msg = (e.stderr or b"").decode(errors="replace").strip().splitlines()
            return web.json_response({"error": "ffmpeg failed: " + (msg[-1] if msg else "unknown")}, status=400)
        except web.HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - report anything else to the page, and log it
            log.exception("error handling %s %s", req.method, req.path)
            return web.json_response({"error": f"Server error: {type(e).__name__}: {e}"}, status=500)

    app = web.Application(middlewares=[errors], client_max_size=MAX_UPLOAD)
    app.add_routes(routes)
    return app


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("bleak").setLevel(logging.WARNING)
    d = Daemon()
    runner = web.AppRunner(make_app(d), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, HOST, PORT).start()
    log.info("web UI on http://%s:%d", HOST, PORT)
    await asyncio.gather(d.connection_loop(), d.schedule_loop())


if __name__ == "__main__":
    asyncio.run(main())
