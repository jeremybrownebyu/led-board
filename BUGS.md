# Bug list

## Open

(none)

## Fixed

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
