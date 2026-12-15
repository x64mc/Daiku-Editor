"""Make the app's icons from DaikuEditor-icon.png (the project folder's master image).

    .venv\\Scripts\\python.exe packaging\\make_icon.py

Writes packaging\\DaikuEditor.ico (the exe's icon: 16 to 256 pixels) and
src\\daiku\\data\\icon.png (256 pixels: the window's icon). Run again after the
master image changes; build.ps1 uses the files as they are.
"""
import io
import os
import struct
from pathlib import Path

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MASTER = ROOT / "DaikuEditor-icon.png"
ICO = ROOT / "packaging" / "DaikuEditor.ico"
WINDOW_ICON = ROOT / "src" / "daiku" / "data" / "icon.png"
SIZES = (256, 128, 64, 48, 40, 32, 24, 20, 16)


def square(image):
    """The image in the middle of a transparent square (the master is not square)."""
    side = max(image.get_size())
    out = pygame.Surface((side, side), pygame.SRCALPHA)
    out.fill((0, 0, 0, 0))
    out.blit(image, ((side - image.get_width()) // 2, (side - image.get_height()) // 2))
    return out


def shrink(image, size):
    """Halve while more than twice too big, then one smooth step: no lost lines."""
    while image.get_width() >= size * 2:
        image = pygame.transform.smoothscale(image, (image.get_width() // 2, image.get_height() // 2))
    return pygame.transform.smoothscale(image, (size, size))


def png_bytes(surface):
    data = io.BytesIO()
    pygame.image.save(surface, data, "icon.png")
    return data.getvalue()


def main():
    pygame.init()
    pygame.display.set_mode((1, 1), pygame.HIDDEN)
    master = square(pygame.image.load(str(MASTER)).convert_alpha())
    images = [png_bytes(shrink(master, size)) for size in SIZES]
    # .ico: a header, one 16-byte entry per size, then the PNG data (Windows Vista and later).
    header = struct.pack("<HHH", 0, 1, len(SIZES))
    offset = 6 + 16 * len(SIZES)
    entries = b""
    for size, data in zip(SIZES, images):
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    ICO.write_bytes(header + entries + b"".join(images))
    WINDOW_ICON.write_bytes(images[0])
    print(f"Wrote {ICO} ({len(SIZES)} sizes) and {WINDOW_ICON}")


if __name__ == "__main__":
    main()
