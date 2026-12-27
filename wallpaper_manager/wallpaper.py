import hashlib
import json
import logging
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from PIL import Image

from .config import (
    ANIMATED_FORMATS,
    MONITOR,
    WALLPAPER_MODE,
    SUPPORTED_FORMATS,
    THUMBNAIL_DIR,
    THUMBNAIL_SIZE,
    VIDEO_FORMATS,
)
from .containers import ContainerError, check_video_container
from .database import (
    LibraryDatabase,
    NotFoundError,
    Wallpaper,
    WallpaperType,
)
from .trash import TrashedFile, move_to_trash, restore_from_trash
from .video_wallpaper import apply_video, stop_videos

logger = logging.getLogger(__name__)


class UnsupportedFileError(ValueError):
    """A file that cannot be registered as a wallpaper."""


class MissingProgramError(RuntimeError):
    """A program needed to apply a wallpaper is not installed."""


class WebPReadError(ValueError):
    """A WebP file whose type (still or animated) could not be read."""


class DeletionError(Exception):
    """A permanent deletion failed; the library and the file are unchanged."""


class InconsistentDeletionError(DeletionError):
    """A deletion failed and the trashed file could not be put back.

    The database still has the record, but the file is in the Trash.
    """

    def __init__(self, original_path: Path, trashed_path: Path):
        self.original_path = original_path
        self.trashed_path = trashed_path
        super().__init__(
            "The wallpaper could not be deleted, and its file could not be "
            "put back automatically.\n\n"
            f"The file is in the Trash at:\n{trashed_path}\n\n"
            f"Its original location was:\n{original_path}\n\n"
            "Restore it from the Trash (for example in Dolphin) to fix this."
        )


# A WebP file starts with a 12-byte RIFF header ("RIFF", size, "WEBP"), then
# its first chunk: a 4-byte type and a 4-byte size. Only the extended format
# (first chunk "VP8X") can hold an animation; the first byte of its data is a
# set of flags, and 0x02 means "animated". The simple formats ("VP8 " lossy,
# "VP8L" lossless) are always still images.
WEBP_HEADER_SIZE = 21  # 12 (RIFF header) + 8 (chunk header) + 1 (flags)
WEBP_ANIMATION_FLAG = 0x02


def webp_animation_flag(path: Path) -> bool | None:
    """Whether a WebP file's header announces an animation.

    Reads only the first 21 bytes. Returns None when the content is not a
    WebP file at all (Pillow then decides what it is). Raises WebPReadError
    for a WebP header cut short, and OSError if the file cannot be read.
    """

    with path.open("rb") as file:
        header = file.read(WEBP_HEADER_SIZE)

    if header[:4] != b"RIFF":
        return None

    if len(header) < 16:
        raise WebPReadError("truncated WebP header")

    if header[8:12] != b"WEBP":
        return None

    if header[12:16] != b"VP8X":
        return False

    if len(header) < WEBP_HEADER_SIZE:
        raise WebPReadError("truncated WebP header")

    return bool(header[20] & WEBP_ANIMATION_FLAG)


def detect_webp_type(path: Path) -> WallpaperType:
    """Return "animated" or "image" for a WebP file, or raise WebPReadError.

    Pillow 13 reads the whole file when it opens a WebP, so a still WebP is
    never opened. Pillow is used for:

    - a header that announces an animation, to count its frames: an
      animation with a single frame is a still image (hyprpaper can show it);
    - content that is not WebP at all, which must still be a readable
      image (a PNG renamed to .webp stays a still image, as before Phase 4d;
      arbitrary bytes are an error, so no type is guessed for them).
    """

    try:
        flag = webp_animation_flag(path)

        if flag is False:
            return "image"

        with Image.open(path) as image:
            if image.format != "WEBP":
                image.verify()
                return "image"

            frames = image.n_frames
    except WebPReadError:
        raise
    except Exception as error:  # OSError, and Pillow raises many types.
        raise WebPReadError(
            f"unreadable WebP ({type(error).__name__})"
        ) from error

    return "animated" if frames > 1 else "image"


def classify_file(path: Path) -> WallpaperType:
    """Return the wallpaper type of ``path`` or raise UnsupportedFileError.

    - Static images (SUPPORTED_FORMATS) are checked by Pillow: "image".
    - WebP files depend on their content: "animated" when they hold more
      than one frame, "image" otherwise (see detect_webp_type()).
    - GIF files must really be GIFs: "animated", even with a single frame
      (the type says which program can display it, and hyprpaper cannot).
    - Videos must have a container that matches their extension: "video".
      Nothing is decoded here; whether the codec can actually be played is
      only known when a thumbnail or preview is made.
    """

    suffix = path.suffix.lower()

    if not suffix:
        raise UnsupportedFileError("no file extension")

    if suffix in VIDEO_FORMATS:
        try:
            check_video_container(path)
        except ContainerError as error:
            raise UnsupportedFileError(f"not a usable video: {error}") from error

        return "video"

    if suffix not in SUPPORTED_FORMATS and suffix not in ANIMATED_FORMATS:
        raise UnsupportedFileError(f"unsupported format ({suffix})")

    # Frames are only counted when the header announces an animation (the
    # same rule as detect_webp_type(), without opening the file twice).
    animation_announced = False

    if suffix == ".webp":
        try:
            animation_announced = webp_animation_flag(path) is True
        except WebPReadError as error:
            raise UnsupportedFileError(f"not a readable image ({error})") from error
        except OSError as error:
            raise UnsupportedFileError(
                f"not a readable image ({type(error).__name__})"
            ) from error

    try:
        with Image.open(path) as image:
            image_format = image.format
            # Counted before verify(), which leaves the image unusable.
            frames = (
                image.n_frames
                if animation_announced and image_format == "WEBP"
                else 1
            )
            image.verify()
    except Exception as error:  # Pillow raises many types for bad files.
        raise UnsupportedFileError(
            f"not a readable image ({type(error).__name__})"
        ) from error

    if suffix in ANIMATED_FORMATS:
        if image_format != "GIF":
            raise UnsupportedFileError(
                f"the content is {image_format}, not GIF"
            )

        return "animated"

    return "animated" if frames > 1 else "image"


def can_apply(wallpaper: Wallpaper) -> bool:
    """Whether this wallpaper can be applied: still images (hyprpaper),
    animations (awww) and videos (mpvpaper)."""

    return wallpaper.type in ("image", "animated", "video")


def format_name(path: Path) -> str:
    return path.suffix.upper().replace(".", "")


def type_badge_text(wallpaper: Wallpaper) -> str:
    """The type shown on a wallpaper: "GIF" or "WEBP" for animations, "" for
    images."""

    if wallpaper.type == "video":
        return "VIDEO"

    if wallpaper.type == "animated":
        return format_name(wallpaper.path)

    return ""


def get_wallpapers(
    db: LibraryDatabase,
    collection_id: int | None = None,
    favorites_only: bool = False,
) -> list[Wallpaper]:
    """Return the library's wallpapers, optionally filtered.

    Records whose files have disappeared are kept in the database but left
    out here, so the gallery never tries to display a missing file.
    """

    return [
        wallpaper
        for wallpaper in db.list_wallpapers(collection_id, favorites_only)
        if wallpaper.exists
    ]


def delete_wallpaper_permanently(
    db: LibraryDatabase,
    wallpaper_id: int,
    trash: Callable[[Path], TrashedFile] = move_to_trash,
    restore: Callable[[TrashedFile], None] = restore_from_trash,
) -> Wallpaper:
    """Remove a wallpaper from the library and move its file to the Trash.

    The wallpaper is identified only by its database ID, so other files
    with the same name are never affected.

    Order of operations:

    1. Inside a transaction, delete the record (memberships cascade).
    2. Move the file to the Trash. If that fails, the transaction rolls
       back and nothing has changed.
    3. Commit. SQLite cannot undo the file move, so if the commit fails the
       record is rolled back and the file is restored from the Trash by
       this function (compensation). If restoring also fails,
       InconsistentDeletionError reports both paths.

    Unavoidable limitation: if the process crashes or the power fails
    between steps 2 and 3, SQLite's journal rolls the record back on the
    next start while the file stays in the Trash. The wallpaper then shows
    up as a missing file (startup sync logs it) and can be recovered by
    restoring the file from the Trash. No API makes a database commit and a
    file move one atomic operation.
    """

    wallpaper = db.get_wallpaper(wallpaper_id)

    if wallpaper is None:
        raise NotFoundError(f"Wallpaper {wallpaper_id} does not exist.")

    trashed: TrashedFile | None = None

    try:
        with db.transaction():
            db.delete_wallpaper(wallpaper.id)

            # A record whose file is already gone is simply removed.
            if wallpaper.path.exists():
                trashed = trash(wallpaper.path)
    except Exception as error:
        if trashed is None:
            # The Trash move (or the delete) failed: rolled back, file
            # untouched.
            raise DeletionError(str(error)) from error

        # The commit failed after the file was moved. The record has been
        # rolled back; now bring the file back too.
        try:
            restore(trashed)
        except Exception as restore_error:
            logger.error(
                "Deletion of wallpaper %d failed and its file could not be "
                "restored. Original path: %s. Trash location: %s. "
                "Commit error: %s. Restore error: %s",
                wallpaper.id,
                trashed.original_path,
                trashed.trashed_path,
                error,
                restore_error,
            )
            raise InconsistentDeletionError(
                trashed.original_path, trashed.trashed_path
            ) from restore_error

        raise DeletionError(
            f"Could not delete {wallpaper.filename}: {error}\n"
            "The file was put back; nothing has changed."
        ) from error

    remove_thumbnail(wallpaper.path)

    return wallpaper


def apply_wallpaper(path: Path, *, sound: bool = False) -> bool:
    """Apply a wallpaper: hyprpaper for still images, awww for animations,
    mpvpaper for videos (``sound`` only matters for videos).

    Only one of them shows a wallpaper at a time: once the new one is on
    screen, the others are stopped.
    """

    path = path.expanduser().resolve()

    if not path.is_file():
        raise FileNotFoundError(f"Wallpaper not found: {path}")

    suffix = path.suffix.lower()

    if suffix in VIDEO_FORMATS:
        apply_video_wallpaper(path, sound)
        return True

    if suffix in ANIMATED_FORMATS:
        apply_animation(path)
        return True

    if suffix not in SUPPORTED_FORMATS:
        raise ValueError("Unsupported image format")

    # The extension does not say whether a WebP is animated; the content does.
    if suffix == ".webp":
        try:
            webp_type = detect_webp_type(path)
        except WebPReadError as error:
            raise ValueError(f"Cannot read this WebP file: {error}") from error

        if webp_type == "animated":
            apply_animation(path)
            return True

    apply_still_image(path)
    return True


def target_monitors() -> list[str]:
    """The configured monitor, or every monitor Hyprland knows."""

    if MONITOR:
        return [MONITOR]

    result = subprocess.run(
        ["hyprctl", "monitors", "-j"],
        capture_output=True,
        text=True,
        timeout=5,
    )

    if result.returncode != 0:
        raise RuntimeError(
            f"Could not list the monitors: {result.stderr.strip() or result.stdout.strip()}"
        )

    try:
        names = [monitor["name"] for monitor in json.loads(result.stdout)]
    except (ValueError, KeyError, TypeError) as error:
        raise RuntimeError("Could not read the monitor list from hyprctl.") from error

    if not names:
        raise RuntimeError("Hyprland reports no monitor.")

    return names


def apply_still_image(path: Path) -> None:
    """Show a still image with hyprpaper, then close any awww animation."""

    # hyprpaper has no "every monitor" request (an empty monitor name is
    # silently ignored): each monitor gets its own.
    for monitor in target_monitors():
        result = subprocess.run(
            ["hyprctl", "hyprpaper", "wallpaper", f"{monitor}, {path}, {WALLPAPER_MODE}"],
            capture_output=True,
            text=True,
            timeout=15,
        )

        if result.returncode != 0:
            raise RuntimeError(result.stderr or result.stdout)

    # awww and mpvpaper draw above hyprpaper: while one runs, the image
    # hyprpaper just received stays hidden behind it. Stopping them afterwards
    # (not before) means the screen never flashes an old wallpaper.
    # "awww clear" would not do: it covers the screen with a plain colour.
    stop_awww()
    stop_videos()


def apply_video_wallpaper(path: Path, sound: bool) -> None:
    """Play a video with mpvpaper (see video_wallpaper.py), then stop awww."""

    if not program_installed("mpvpaper"):
        raise MissingProgramError(
            "Video wallpapers need mpvpaper, which is not installed.\n\n"
            "Install the mpvpaper package, then try again."
        )

    apply_video(path, sound)
    stop_awww()


# --------------------------------------------------
# Animations (awww)
# --------------------------------------------------

# How long to wait for a freshly started awww-daemon to answer.
AWWW_DAEMON_TIMEOUT = 5.0

# awww decodes and caches every frame before it shows an animation: a long,
# large GIF can take a while.
AWWW_IMAGE_TIMEOUT = 120


def program_installed(name: str) -> bool:
    return shutil.which(name) is not None


def apply_animation(path: Path) -> None:
    """Show an animated image (GIF, animated WebP) with awww."""

    for program in ("awww", "awww-daemon"):
        if not program_installed(program):
            raise MissingProgramError(
                "Animated wallpapers need awww, which is not installed.\n\n"
                "Install the awww package, then try again."
            )

    start_awww_daemon()

    # Without --outputs, awww shows it on every monitor.
    outputs = ["--outputs", MONITOR] if MONITOR else []

    result = subprocess.run(
        ["awww", "img", *outputs, "--resize", "crop", str(path)],
        capture_output=True,
        text=True,
        timeout=AWWW_IMAGE_TIMEOUT,
    )

    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())

    stop_videos()


def awww_daemon_running() -> bool:
    result = subprocess.run(
        ["awww", "query"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    return result.returncode == 0


def start_awww_daemon() -> None:
    """Start awww-daemon unless it already runs; wait until it answers."""

    if awww_daemon_running():
        return

    # "setsid -f" starts the daemon in its own session, detached from this
    # app: it keeps showing the wallpaper after the app is closed, and is
    # never left behind as a zombie child. Its output must not be captured:
    # the daemon would inherit the pipe and run() would wait for it forever.
    subprocess.run(
        ["setsid", "-f", "awww-daemon", "--quiet"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=5,
    )

    deadline = time.monotonic() + AWWW_DAEMON_TIMEOUT

    while time.monotonic() < deadline:
        time.sleep(0.1)
        if awww_daemon_running():
            return

    raise RuntimeError(
        "awww-daemon did not start.\n\n"
        "Run awww-daemon in a terminal to see why."
    )


def stop_awww() -> None:
    """Stop awww-daemon if awww is installed (nothing to do otherwise)."""

    if not program_installed("awww"):
        return

    # Fails harmlessly when the daemon is not running.
    subprocess.run(
        ["awww", "kill"],
        capture_output=True,
        text=True,
        timeout=10,
    )


def thumbnail_path_for(path: Path) -> Path:
    """Return the cache location of a wallpaper's thumbnail."""

    identifier = hashlib.sha256(
        str(path.resolve()).encode()
    ).hexdigest()[:16]

    return THUMBNAIL_DIR / f"{identifier}.jpg"


def gallery_thumbnail_path_for(path: Path) -> Path:
    """Where the gallery's larger thumbnail is cached (see thumbnails.py)."""

    small = thumbnail_path_for(path)
    return small.parent / "gallery" / small.name


def failure_marker_path(path: Path) -> Path:
    """Where a definitive thumbnail failure is recorded (see media.py)."""

    return thumbnail_path_for(path).with_suffix(".unsupported")


def cached_thumbnail(path: Path) -> Path | None:
    """Return the cached thumbnail if it is newer than the file, else None."""

    thumbnail_path = thumbnail_path_for(path)

    try:
        if thumbnail_path.stat().st_mtime >= path.stat().st_mtime:
            return thumbnail_path
    except OSError:
        pass

    return None


def remove_thumbnail(path: Path) -> None:
    """Delete the cached thumbnails and failure marker, if any.

    Failures are logged, not raised. Needed after deleting a wallpaper:
    shutil.copy2() keeps the original modification time, so a later file at
    the same path could look older than the stale thumbnail, which would
    then be shown.
    """

    for cached in (
        thumbnail_path_for(path),
        gallery_thumbnail_path_for(path),
        failure_marker_path(path),
    ):
        try:
            cached.unlink(missing_ok=True)
        except OSError as error:
            logger.warning(
                "Could not remove the thumbnail file %s of %s: %s",
                cached.name,
                path,
                error,
            )


def generate_thumbnail(path: Path) -> Path:
    """Generate and cache the thumbnail of an image or GIF.

    For a GIF, Pillow only decodes the first frame. Videos are handled by
    media.VideoThumbnailer, asynchronously.
    """

    path = path.resolve()

    if path.suffix.lower() in VIDEO_FORMATS:
        raise ValueError("video thumbnails are made by VideoThumbnailer")

    THUMBNAIL_DIR.mkdir(parents=True, exist_ok=True)

    thumbnail_path = thumbnail_path_for(path)

    cached = cached_thumbnail(path)
    if cached is not None:
        return cached

    with Image.open(path) as image:
        image.thumbnail(THUMBNAIL_SIZE)

        image.convert("RGB").save(
            thumbnail_path,
            "JPEG",
            quality=85,
            optimize=True,
        )

    return thumbnail_path
