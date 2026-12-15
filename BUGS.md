# Bug list

## Open

- Marquee border may touch the letters. Before the bitmap fonts (2026-12-15),
  marquee drew its text at 11 px to stay clear of the chasing border; it now
  uses the full-size chosen font. Check each font on the sign, especially Bold,
  and shrink or pick a smaller font for marquee if they collide.
- 2026-12-10: Jeremy's sign changed from "Out" to "Please Knock" at the moment
  Brian clicked "Please Knock" in his own app. Brian's log shows that his app
  sent nothing after 10:52 (its link had died silently during sleep; see Fixed).
  Unexplained. Jeremy may have changed his sign himself at that moment.

## Fixed

- macOS sleep left the app stuck. While the Mac slept, the Bluetooth link to
  the sign died without bleak's disconnect callback firing. The app kept
  reporting "connected" and silently skipped every change. macOS also kept
  holding the link, so the sign stopped advertising and reconnects failed with
  "Device … was not found". Only quitting the app released it. Fixed 2026-12-10
  in `signd.py`. The app now notices when it is no longer connected, and if the
  next reconnect fails it restarts itself in place. Verified with a real
  5–10 minute sleep: it restarted and reconnected 5 seconds later.
- Two more ways the app got stuck on macOS, both fixed 2026-12-11 in `signd.py`:
  - After a night away, the long-running app could no longer find the sign,
    though a fresh `ledsign.py scan` found it at once. On macOS the app now
    restarts after 3 failed connection attempts in a row (`RESTART_AFTER`),
    whatever the cause. While the sign is out of range, this means a restart
    every couple of minutes. Linux doesn't restart (2026-12-15).
  - A connection attempt interrupted by sleep never finished, so it never
    counted as a failure, and the app sat on "connecting" for 3 hours. Each
    attempt now gives up after 60 seconds (`CONNECT_TIMEOUT`) and counts as a
    failure. (This replaced a 3-minute watchdog on 2026-12-15.)
  Both were tested with a fake sign only so far.

- Kerning: "a" and "e" in "Teaching" ran together, and gaps between letters
  were uneven (1–4 columns) because outline fonts round unevenly at this size.
  Fixed 2026-12-09 by switching to bundled bitmap fonts (`fonts/`) and placing
  letters with exactly one blank column between them.
- Schedule time fields lost focus after typing one digit (the table was rebuilt
  on every change). Fixed 2026-12-09.

## To verify on the real sign

- Panel size: a 96×16 test pattern was sent 2026-12-09 (white border plus 6 colour
  blocks); result not reported yet. If wrong, update `WIDTH`/`HEIGHT` in `ledsign.py`.
- Animation speed unit: previews assume ms per frame (`SPEED_MS` in `signd.py`).
- Maximum animation frames the sign can store (UI allows up to 120).
- Brightness command (`0x08`): never exercised.
- Fonts: the four bundled fonts have only been checked in previews, not on the
  physical sign.

## Parked

- AI-generated artwork for the sign: the generator struggled; revisit later.
  The prompt targets 960×160 pixel art (10× scale), using only the 8 pure colours on black.
