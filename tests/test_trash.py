"""Tests for wallpaper_manager/trash.py, using Qt's real Trash implementation.

conftest.py points XDG_DATA_HOME at a sandbox on the same drive as tmp_path,
so Qt uses the sandbox's Trash. Every test checks that, so the user's real
Trash can never be touched.
"""

import os
from pathlib import Path

import pytest

from wallpaper_manager.trash import (
    TrashError,
    TrashedFile,
    info_path_for,
    move_to_trash,
    read_original_paths,
    restore_from_trash,
)


@pytest.fixture
def trash_dir(sandbox: Path, tmp_path: Path) -> Path:
    if os.stat(sandbox).st_dev != os.stat(tmp_path).st_dev:
        pytest.skip("sandbox and tmp_path are on different drives")

    return sandbox / ".local" / "share" / "Trash"


def trash(path: Path, trash_dir: Path) -> TrashedFile:
    trashed = move_to_trash(path)
    assert trashed.trashed_path.is_relative_to(trash_dir), "left the sandbox!"
    return trashed


def write(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


# --------------------------------------------------
# move_to_trash
# --------------------------------------------------


def test_move_to_trash_reports_exact_location(tmp_path: Path, trash_dir: Path) -> None:
    original = write(tmp_path / "wall.png", b"data")

    trashed = trash(original, trash_dir)

    assert not original.exists()
    assert trashed.original_path == original
    assert trashed.trashed_path.read_bytes() == b"data"
    assert trashed.trashed_path.parent == trash_dir / "files"
    assert trashed.info_path == (
        trash_dir / "info" / f"{trashed.trashed_path.name}.trashinfo"
    )
    assert read_original_paths(trashed.info_path) == [original]


def test_collisions_pair_each_file_with_its_own_metadata(
    tmp_path: Path,
    trash_dir: Path,
) -> None:
    first = trash(write(tmp_path / "one" / "same.png", b"1"), trash_dir)
    second = trash(write(tmp_path / "two" / "same.png", b"2"), trash_dir)
    # The same original path trashed twice: two entries, same recorded Path.
    third = trash(write(tmp_path / "one" / "same.png", b"3"), trash_dir)

    entries = [first, second, third]
    assert len({e.trashed_path for e in entries}) == 3
    assert len({e.info_path for e in entries}) == 3

    for entry, content in zip(entries, (b"1", b"2", b"3")):
        assert entry.trashed_path.read_bytes() == content
        assert read_original_paths(entry.info_path) == [entry.original_path]


def test_special_characters_round_trip(tmp_path: Path, trash_dir: Path) -> None:
    original = write(tmp_path / "Été 100% #1, x.png", b"data")

    trashed = trash(original, trash_dir)

    assert "%25" in trashed.info_path.read_text()  # percent-encoded on disk
    assert read_original_paths(trashed.info_path) == [original]


def test_move_missing_file_raises(tmp_path: Path, trash_dir: Path) -> None:
    with pytest.raises(TrashError, match="No such file"):
        move_to_trash(tmp_path / "missing.png")


# --------------------------------------------------
# restore_from_trash
# --------------------------------------------------


def test_restore_puts_file_back_and_removes_only_its_metadata(
    tmp_path: Path,
    trash_dir: Path,
) -> None:
    original = write(tmp_path / "one" / "same.png", b"mine")
    mine = trash(original, trash_dir)
    other = trash(write(tmp_path / "two" / "same.png", b"other"), trash_dir)

    restore_from_trash(mine)

    assert original.read_bytes() == b"mine"
    assert not mine.trashed_path.exists()
    assert not mine.info_path.exists()
    assert other.trashed_path.read_bytes() == b"other"
    assert other.info_path.exists()


def test_restore_never_overwrites(tmp_path: Path, trash_dir: Path) -> None:
    original = write(tmp_path / "wall.png", b"old")
    trashed = trash(original, trash_dir)
    write(original, b"newcomer")

    with pytest.raises(TrashError, match="already exists"):
        restore_from_trash(trashed)

    assert original.read_bytes() == b"newcomer"
    assert trashed.trashed_path.read_bytes() == b"old"
    assert trashed.info_path.exists()


def test_restore_refuses_mismatched_metadata(tmp_path: Path, trash_dir: Path) -> None:
    original = write(tmp_path / "wall.png", b"data")
    trashed = trash(original, trash_dir)
    trashed.info_path.write_text("[Trash Info]\nPath=/somewhere/else.png\n")

    with pytest.raises(TrashError, match="refusing to restore"):
        restore_from_trash(trashed)

    assert not original.exists()
    assert trashed.trashed_path.exists()
    assert trashed.info_path.exists()


def test_restore_missing_trashed_file(tmp_path: Path, trash_dir: Path) -> None:
    trashed = trash(write(tmp_path / "wall.png", b"data"), trash_dir)
    trashed.trashed_path.unlink()

    with pytest.raises(TrashError, match="not found"):
        restore_from_trash(trashed)


def test_restore_into_vanished_folder_fails_cleanly(
    tmp_path: Path,
    trash_dir: Path,
) -> None:
    original = write(tmp_path / "folder" / "wall.png", b"data")
    trashed = trash(original, trash_dir)
    original.parent.rmdir()

    with pytest.raises(TrashError, match="Cannot restore"):
        restore_from_trash(trashed)

    assert trashed.trashed_path.exists()
    assert trashed.info_path.exists()


# --------------------------------------------------
# Metadata parsing
# --------------------------------------------------


def test_info_path_requires_trash_layout(tmp_path: Path) -> None:
    with pytest.raises(TrashError, match="files"):
        info_path_for(tmp_path / "not-trash" / "wall.png")


def test_relative_path_in_topdir_trash(tmp_path: Path) -> None:
    info = write(
        tmp_path / ".Trash-1000" / "info" / "x.png.trashinfo",
        b"[Trash Info]\nPath=photos/x%20y.png\n",
    )

    assert read_original_paths(info) == [tmp_path / "photos" / "x y.png"]


def test_relative_path_in_shared_topdir_trash(tmp_path: Path) -> None:
    info = write(
        tmp_path / ".Trash" / "1000" / "info" / "x.png.trashinfo",
        b"[Trash Info]\nPath=photos/x.png\n",
    )

    assert tmp_path / "photos" / "x.png" in read_original_paths(info)


@pytest.mark.parametrize(
    "content",
    [b"", b"[Other]\nPath=/x\n", b"[Trash Info]\nDeletionDate=2026\n"],
)
def test_unreadable_metadata_raises(tmp_path: Path, content: bytes) -> None:
    info = write(tmp_path / "Trash" / "info" / "x.trashinfo", content)

    with pytest.raises(TrashError, match="Unreadable"):
        read_original_paths(info)
