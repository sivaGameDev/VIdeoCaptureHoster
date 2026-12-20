# SPDX-License-Identifier: GPL-3.0-only
"""Builds the app's images from the artwork in assets/: CaptureStream.ico and .png (icon) and banner.jpg
(start-up picture and README). Run it again after changing the artwork. Needs Pillow."""
import os

from PIL import Image

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def main():
    img = Image.open(os.path.join(ASSETS, "icon_source.webp")).convert("RGBA")
    img = img.crop(img.getchannel("A").point(lambda v: 255 if v > 20 else 0).getbbox())
    side = max(img.size)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.paste(img, ((side - img.width) // 2, (side - img.height) // 2))
    square.resize((512, 512), Image.LANCZOS).save(os.path.join(ASSETS, "CaptureStream.png"), optimize=True)
    frames = [square.resize((s, s), Image.LANCZOS) for s in SIZES]
    frames[-1].save(os.path.join(ASSETS, "CaptureStream.ico"), sizes=[(s, s) for s in SIZES], append_images=frames[:-1])
    banner = Image.open(os.path.join(ASSETS, "banner_source.webp")).convert("RGB")
    banner.resize((1280, round(banner.height * 1280 / banner.width)), Image.LANCZOS).save(
        os.path.join(ASSETS, "banner.jpg"), quality=90, optimize=True)
    print("icon and banner written to", ASSETS)


if __name__ == "__main__":
    main()
