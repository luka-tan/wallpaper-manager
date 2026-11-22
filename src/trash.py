"""Move files to the desktop Trash, and put them back if needed.

Follows the freedesktop.org Trash specification, which KDE, GNOME and Qt use.
Every trash directory ($XDG_DATA_HOME/Trash, $topdir/.Trash/$uid or
$topdir/.Trash-$uid) has the same layout:

    $trash/files/NAME              the trashed file
    $trash/info/NAME.trashinfo     its metadata, including the original path

NAME is the original file name, plus a suffix such as "-22725" when an entry
with that name already exists. The same original path can therefore appear in
several entries, so an entry is identified by NAME (from the exact location
Qt reports), never by searching for its original path.
"""

import configparser
import errno
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from PySide6.QtCore import QFile

logger = logging.getLogger(__name__)


class TrashError(OSError):
    """Moving a file to the Trash, or restoring it, failed."""


@dataclass(frozen=True, slots=True)
class TrashedFile:
    original_path: Path
    trashed_path: Path  # $trash/files/NAME
    info_path: Path     # $trash/info/NAME.trashinfo


def info_path_for(trashed_path: Path) -> Path:
    """Return the metadata file paired with ``$trash/files/NAME``."""

    if trashed_path.parent.name != "files":
        raise TrashError(f"Not inside a Trash 'files' directory: {trashed_path}")

    trash_dir = trashed_path.parent.parent
    return trash_dir / "info" / f"{trashed_path.name}.trashinfo"


def read_original_paths(info_path: Path) -> list[Path]:
    """Return the possible original locations recorded in a .trashinfo file.

    Absolute paths give one candidate. The spec allows relative paths for
    trash directories on other drives, "from the directory in which the trash
    directory resides"; for $topdir/.Trash/$uid implementations differ on
    what that means, so both readings are returned. Callers must only accept
    a candidate equal to a path they already know.
    """

    parser = configparser.ConfigParser(interpolation=None)

    try:
        with info_path.open(encoding="utf-8") as file:
            parser.read_file(file)
        recorded = parser["Trash Info"]["Path"]
    except (OSError, KeyError, configparser.Error) as error:
        raise TrashError(f"Unreadable Trash metadata {info_path}: {error}") from error

    path = Path(unquote(recorded))

    if path.is_absolute():
        return [path]

    trash_dir = info_path.parent.parent
    candidates = [trash_dir.parent / path]

    if trash_dir.parent.name == ".Trash":  # $topdir/.Trash/$uid
        candidates.append(trash_dir.parent.parent / path)

    return candidates


def move_to_trash(path: Path) -> TrashedFile:
    """Move ``path`` to the Trash and return where it went."""

    # The instance method is used on purpose: the static QFile.moveToTrash()
    # binding returns only a bool, while the instance updates fileName() to
    # the exact location inside the Trash.
    qfile = QFile(str(path))

    if not qfile.moveToTrash():
        raise TrashError(
            f"Could not move {path} to the Trash: {qfile.errorString()}"
        )

    trashed_path = Path(qfile.fileName())

    return TrashedFile(path, trashed_path, info_path_for(trashed_path))


def _move_without_overwriting(source: Path, destination: Path) -> None:
    """Move a file, failing with FileExistsError if destination exists."""

    try:
        # A hard link cannot replace an existing file, so link + unlink is an
        # atomic "move, never overwrite" (trashed files are on the same drive).
        os.link(source, destination)
    except FileExistsError:
        raise
    except OSError as error:
        if error.errno not in (errno.EPERM, errno.ENOTSUP, errno.EXDEV):
            raise
        # File systems without hard links: check, then rename. A file created
        # in between would be overwritten; this window is tiny and documented.
        if destination.exists():
            raise FileExistsError(errno.EEXIST, "File exists", str(destination))
        os.rename(source, destination)
        return

    os.unlink(source)


def restore_from_trash(trashed: TrashedFile) -> None:
    """Put a trashed file back where it came from.

    Verifies the metadata belongs to this file, never overwrites anything,
    and removes the .trashinfo only after the file is back.
    """

    if not trashed.trashed_path.is_file():
        raise TrashError(f"Trashed file not found: {trashed.trashed_path}")

    if trashed.original_path not in read_original_paths(trashed.info_path):
        raise TrashError(
            f"Trash metadata {trashed.info_path} does not record "
            f"{trashed.original_path}; refusing to restore."
        )

    try:
        _move_without_overwriting(trashed.trashed_path, trashed.original_path)
    except FileExistsError as error:
        raise TrashError(
            f"Cannot restore {trashed.original_path}: a file already exists "
            "there."
        ) from error
    except OSError as error:
        raise TrashError(
            f"Cannot restore {trashed.original_path}: {error}"
        ) from error

    try:
        trashed.info_path.unlink()
    except OSError as error:
        # The file is safely back; only a stale Trash listing remains.
        logger.warning(
            "Restored %s but could not remove %s: %s",
            trashed.original_path,
            trashed.info_path,
            error,
        )
