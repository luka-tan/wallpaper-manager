import json
import logging
import shutil
import subprocess
from pathlib import Path

from PIL import Image

from .config import ANIMATION_FRAME_PATH, VIDEO_FORMATS

# Where in a video the theme's frame is taken: past a possible fade-in from
# black. A shorter video gives its first frame.
VIDEO_FRAME_SECONDS = 1

# The interface's colours (theme.Colors) and Matugen's names for them.
ROLES = {
    "background": "surface",
    "surface": "surface_container_low",
    "container": "surface_container_high",
    "accent": "primary",
    "on_accent": "on_primary",
    "text": "on_surface",
    "text_secondary": "on_surface_variant",
}

# "--json" adds the colours to what Matugen does.
OPTIONS = ("--mode", "dark", "--source-color-index", "0", "--json", "hex", "--quiet")

# Neither templates nor commands: the user's configuration has no part in it.
EMPTY_CONFIG = "[config]\n[templates]\n"

logger = logging.getLogger(__name__)


def matugen_installed() -> bool:
    return shutil.which("matugen") is not None


def ffmpeg_installed() -> bool:
    return shutil.which("ffmpeg") is not None


def extract_video_frame(video: Path, destination: Path) -> Path:
    """Save one frame of a video file as a PNG, read by ffmpeg.

    Read from the file, not captured from the playing mpvpaper: mpv cannot
    capture a frame decoded by the GPU (VA-API) in mpvpaper's surface, and
    copying every frame back to memory just to allow it would cost battery
    for as long as the video plays.
    """

    if not ffmpeg_installed():
        raise RuntimeError(
            "The theme of a video needs ffmpeg, which is not installed."
        )

    destination.parent.mkdir(parents=True, exist_ok=True)
    # A frame left by an earlier wallpaper must not pass for this one.
    destination.unlink(missing_ok=True)

    for seconds in (VIDEO_FRAME_SECONDS, 0):
        result = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-ss", str(seconds), "-i", str(video),
                "-frames:v", "1", "-update", "1", str(destination),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )

        if result.returncode != 0:
            error = result.stderr.strip() or result.stdout.strip()
            raise RuntimeError(f"Could not read a frame of the video: {error}")

        # Seeking past the end of a short video gives no frame (and exit 0).
        if destination.is_file():
            return destination

    raise RuntimeError("Could not read a frame of the video.")


def theme_source(wallpaper: Path) -> Path:
    """The still image Matugen reads for this wallpaper.

    A still image is used as is. For an animation (GIF, animated WebP), the
    first frame is written to ANIMATION_FRAME_PATH and that file is used:
    Matugen and the programs its templates configure expect a still image.
    For a video, a frame read from the file by ffmpeg.
    """

    if wallpaper.suffix.lower() in VIDEO_FORMATS:
        return extract_video_frame(wallpaper, ANIMATION_FRAME_PATH)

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


def parse_palette(output: str) -> dict[str, str]:
    """The interface's colours in Matugen's output; empty if there are none."""

    try:
        # The user's hooks can print something after the JSON object.
        found, _ = json.JSONDecoder().raw_decode(output, output.index("{"))
        return {
            role: found["colors"][name]["dark"]["color"] for role, name in ROLES.items()
        }
    except (ValueError, KeyError, TypeError):
        logger.warning("Matugen gave no colours that can be used.")
        return {}


def _run(command: list[str], **options) -> dict[str, str]:
    result = subprocess.run(
        command, capture_output=True, text=True, timeout=30, **options
    )

    if result.returncode != 0:
        error = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"Matugen failed: {error}")

    return parse_palette(result.stdout)


def read_palette(image: Path) -> dict[str, str]:
    """The colours Matugen gives to an image; nothing else is changed."""

    return _run(
        ["matugen", "image", str(image), "--config", "/dev/stdin", "--dry-run", *OPTIONS],
        input=EMPTY_CONFIG,
    )


def generate_theme(wallpaper: Path) -> dict[str, str] | None:
    """Generate the Matugen colour theme of this wallpaper; return its colours.

    Matugen is optional: without it, nothing happens and None is returned.
    """

    wallpaper = wallpaper.expanduser().resolve()

    if not wallpaper.is_file():
        raise FileNotFoundError(f"Wallpaper not found: {wallpaper}")

    if not matugen_installed():
        logger.info("Matugen is not installed: no colour theme generated.")
        return None

    return _run(["matugen", "image", str(theme_source(wallpaper)), *OPTIONS])
