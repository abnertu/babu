"""Draw src/premura/assets/loading.gif, the working mascot that Discord shows while the model runs.

After a change of the drawing, run this from the repository root:

    nix shell --inputs-from . nixpkgs#python313 nixpkgs#imagemagick -c python scripts/draw_loading_emoji.py

Discord keeps the image of an emoji that exists. So a new drawing also needs a new LOADING_NAME in
src/premura/plugins/discord/bot.py, and the old name goes to OLD_LOADING_NAME.
"""

import subprocess
from pathlib import Path

OUTPUT = Path(__file__).parent.parent / "src/premura/assets/loading.gif"
COLORS = {"F": "D9698A", "D": "A9466A", "L": "F6BFCF", "K": "1F1D1A"}
BODY = [
    "..............",
    "..............",
    "..FFFFFFFFFF..",
    ".FFFFFFFFFFFF.",
    ".FFFFFFFFFFFF.",
    ".FFFFFFFFFFFF.",
    ".FFFFFFFFFFFF.",
    ".FFFFFFFFFFFF.",
    ".FFFFFFFFFFFF.",
    "..FFFFFFFFFFF.",
    "...DD....DDFFF",
    "...DD....DD...",
]
SPARK = ["...........LL.", "...........LL."]
FACE = [
    "..............",
    "..............",
    "..............",
    "..............",
    "..............",
    "....K....K....",
    "....K....K....",
    "..............",
    "......KK......",
    "......KK......",
]

# The face moves by half a cell, so the canvas counts half cells. 32 of them, 4 pixels each, fill the 128 pixels of an emoji.
CANVAS = 32
PIXELS = 4
# The offset that centers the figure, with the raised spark.
LEFT, TOP = 1, 5
# Each frame: how far the spark is up and the face is to the right, in half cells.
FRAMES = [(0, 0), (2, 1), (0, 0), (2, 0), (0, 1), (2, 0)]
# In hundredths of a second, the unit of a GIF.
DELAY = 80


def draw(spark: int, face: int) -> bytes:
    """Return one frame as a PAM image. A cell without a color stays transparent."""
    pixels = bytearray(CANVAS * CANVAS * 4)
    for grid, left, top in ((BODY, LEFT, TOP), (SPARK, LEFT, TOP - spark), (FACE, LEFT + face, TOP)):
        for y in range(2 * len(grid)):
            for x in range(2 * len(grid[0])):
                cell = grid[y // 2][x // 2]
                if cell in COLORS:
                    start = 4 * ((top + y) * CANVAS + left + x)
                    pixels[start : start + 4] = bytes.fromhex(COLORS[cell] + "FF")

    header = f"P7\nWIDTH {CANVAS}\nHEIGHT {CANVAS}\nDEPTH 4\nMAXVAL 255\nTUPLTYPE RGB_ALPHA\nENDHDR\n"

    return header.encode() + pixels


def main() -> None:
    images = b"".join(draw(spark, face) for spark, face in FRAMES)
    # "-scale" copies pixels without smoothing. "Background" clears a frame, so the spark leaves no trace.
    options = ["-dispose", "Background", "-delay", str(DELAY), "-loop", "0"]
    subprocess.run(["magick", *options, "pam:-", "-scale", f"{100 * PIXELS}%", str(OUTPUT)], input=images, check=True)


if __name__ == "__main__":
    main()
