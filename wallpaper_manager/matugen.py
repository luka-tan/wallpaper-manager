import logging
import shutil
import subprocess
from pathlib import Path

from PIL import Image

from .config import ANIMATION_FRAME_PATH, VIDEO_FORMATS

# Where in a video the theme's frame is taken: past a possible fade-in from
# black. A shorter video gives its first frame.
VIDEO_FRAME_SECONDS = 1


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


def generate_theme(wallpaper: Path) -> bool:
    """Generate the Matugen colour theme of this wallpaper.

    Matugen is optional: without it, nothing happens and False is returned.
    """

    wallpaper = wallpaper.expanduser().resolve()

    if not wallpaper.is_file():
        raise FileNotFoundError(f"Wallpaper not found: {wallpaper}")

    if not matugen_installed():
        logger.info("Matugen is not installed: no colour theme generated.")
        return False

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
