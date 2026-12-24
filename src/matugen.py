import subprocess
from pathlib import Path

from PIL import Image

from .config import ANIMATION_FRAME_PATH


def theme_source(wallpaper: Path) -> Path:
    """The still image Matugen reads for this wallpaper.

    A still image is used as is. For an animation (GIF, animated WebP), the
    first frame is written to ANIMATION_FRAME_PATH and that file is used:
    Matugen and the programs its templates configure expect a still image.
    """

    try:
        with Image.open(wallpaper) as image:
            if not getattr(image, "is_animated", False):
                return wallpaper

            image.seek(0)
            frame = image.convert("RGB")
    except OSError:
        return wallpaper  # Matugen will report why it cannot read it.

    ANIMATION_FRAME_PATH.parent.mkdir(parents=True, exist_ok=True)
    frame.save(ANIMATION_FRAME_PATH, "PNG")
    return ANIMATION_FRAME_PATH


def generate_theme(wallpaper: Path) -> bool:
    wallpaper = wallpaper.expanduser().resolve()

    if not wallpaper.is_file():
        raise FileNotFoundError(f"Wallpaper not found: {wallpaper}")

    command = [
        "matugen",
        "image",
        str(theme_source(wallpaper)),
        "--mode", "dark",
        "--source-color-index", "0",
        "--quiet",
    ]

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=30,
    )

    if result.returncode != 0:
        error = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"Matugen failed: {error}")

    return True
