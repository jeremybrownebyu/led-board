"""Convert a BDF bitmap font into the .pil/.pbm pair that Pillow loads.

    uv run fonts/convert.py path/to/font.bdf fonts/name

writes fonts/name.pil and fonts/name.pbm. Only the first 256 characters
(Latin-1) are kept; that is a limit of Pillow's bitmap font format.
"""

import sys

from PIL import BdfFontFile


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    src, dest = sys.argv[1], sys.argv[2]
    with open(src, "rb") as fp:
        BdfFontFile.BdfFontFile(fp).save(dest)
    print(f"wrote {dest}.pil and {dest}.pbm")


if __name__ == "__main__":
    main()
