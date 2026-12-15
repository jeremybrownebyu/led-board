# Sign fonts

Bitmap fonts for the 96 × 16 panel. Each letter is a fixed grid of dots, so the
sign looks the same on every computer. They are stored in Pillow's bitmap
format (`.pil` holds the metrics, `.pbm` holds the dots), converted from the
original `.bdf` files with `convert.py`.

| Menu name | Files | Font | Version | Licence |
|---|---|---|---|---|
| Light | `ark-pixel-12.*` | [Ark Pixel](https://github.com/TakWolf/ark-pixel-font) 12px proportional, latin | 2026.11.10 | SIL OFL 1.1, `LICENSE-ark-pixel.txt` |
| Light (alt) | `cozette.*` | [Cozette](https://github.com/the-moonwitch/Cozette) | 1.30.0 | MIT, `LICENSE-cozette.txt` |
| Small | `spleen-6x12.*` | [Spleen](https://github.com/fcambus/spleen) 6x12 | 2.3.0 | BSD 2-clause, `LICENSE-spleen.txt` |
| Bold (default) | `spleen-8x16.*` | [Spleen](https://github.com/fcambus/spleen) 8x16 | 2.3.0 | BSD 2-clause, `LICENSE-spleen.txt` |

The fonts' own letter spacing is not used. `ledsign.py` trims each letter to its
lit dots and puts exactly one blank column between letters (and a
space about ¾ as wide as the font's own, at least four columns), so the gaps
are even.

Pillow's bitmap format keeps only the first 256 characters (Latin-1), so the
bitmap fonts cover accented Western European letters and nothing else.
`ledsign.py` swaps curly quotes and dashes for plain ones before drawing. Any
other character a bitmap font lacks (→, €, Greek, ★…) is drawn from a system
TrueType font instead: DejaVu Sans Bold on Linux, Arial Unicode on macOS, or the
file in `$LEDSIGN_FALLBACK_FONT`. It is scaled to the bitmap font's capital
height, so it sits on the same line but looks a little different. A character
neither font has, such as a colour emoji, leaves a gap.

Text is centred vertically on its tall letters and descenders. Lowercase
accents (é, ü, ñ) always fit, but accented capitals can lose their top rows:
two in Light (the ring of "Å") and one in Bold. Making room for them would push
every ordinary message off-centre.

## Adding a font

1. Download a `.bdf` file whose licence allows redistribution, and put its
   licence here as `LICENSE-<name>.txt`.
2. Convert it: `uv run fonts/convert.py path/to/font.bdf fonts/<name>`
3. Add a line to `FONTS` in `ledsign.py`, and a row to the table above.

The lit part of a letter, including descenders such as "g" and "y", must fit in
16 rows, and in 14 rows if it will be used with the marquee animation.
