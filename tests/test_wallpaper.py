from pathlib import Path

import pytest

from src.database import LibraryDatabase, NotFoundError
from src.wallpaper import get_wallpapers, import_wallpapers


@pytest.fixture
def library_dir(tmp_path: Path) -> Path:
    path = tmp_path / "Wallpapers"
    path.mkdir()
    return path


# --------------------------------------------------
# get_wallpapers
# --------------------------------------------------


def test_get_wallpapers_hides_missing_files_but_keeps_records(
    db: LibraryDatabase,
    library_dir: Path,
    make_image,
) -> None:
    present = make_image(library_dir / "present.png")
    db.add_wallpaper(present)
    db.add_wallpaper(library_dir / "gone.png")

    assert [w.path for w in get_wallpapers(db)] == [present.resolve()]
    assert len(db.list_wallpapers()) == 2


def test_get_wallpapers_filters_by_collection(
    db: LibraryDatabase,
    library_dir: Path,
    make_image,
) -> None:
    space_file = make_image(library_dir / "a.png")
    other_file = make_image(library_dir / "b.png")
    space_wallpaper, _ = db.add_wallpaper(space_file)
    db.add_wallpaper(other_file)
    space = db.create_collection("Space")
    db.add_to_collection(space_wallpaper.id, space.id)

    assert get_wallpapers(db, space.id) == [space_wallpaper]
    assert len(get_wallpapers(db)) == 2


# --------------------------------------------------
# import_wallpapers
# --------------------------------------------------


def test_import_copies_external_file_and_registers_it(
    db: LibraryDatabase,
    library_dir: Path,
    tmp_path: Path,
    make_image,
) -> None:
    source = make_image(tmp_path / "downloads" / "new.png")
    original = source.read_bytes()

    imported = import_wallpapers(db, [source], library_dir=library_dir)

    assert [w.path for w in imported] == [(library_dir / "new.png").resolve()]
    assert (library_dir / "new.png").read_bytes() == original
    assert source.read_bytes() == original
    assert db.get_wallpaper_by_path(library_dir / "new.png") is not None


def test_import_never_overwrites_existing_file(
    db: LibraryDatabase,
    library_dir: Path,
    tmp_path: Path,
    make_image,
) -> None:
    existing = make_image(library_dir / "wall.png", color=(1, 1, 1))
    existing_bytes = existing.read_bytes()
    source = make_image(tmp_path / "other" / "wall.png", color=(250, 0, 0))

    imported = import_wallpapers(db, [source], library_dir=library_dir)

    assert imported[0].path == (library_dir / "wall_1.png").resolve()
    assert existing.read_bytes() == existing_bytes


def test_import_registers_files_already_in_library_in_place(
    db: LibraryDatabase,
    library_dir: Path,
    make_image,
) -> None:
    inside = make_image(library_dir / "Space" / "moon.png")

    imported = import_wallpapers(db, [inside], library_dir=library_dir)

    assert imported[0].path == inside.resolve()
    assert sorted(p.name for p in library_dir.rglob("*.png")) == ["moon.png"]


def test_import_into_collection(
    db: LibraryDatabase,
    library_dir: Path,
    tmp_path: Path,
    make_image,
) -> None:
    space = db.create_collection("Space")
    source = make_image(tmp_path / "new.png")

    imported = import_wallpapers(db, [source], space.id, library_dir=library_dir)

    assert db.list_wallpapers(space.id) == imported


def test_import_into_unknown_collection_copies_nothing(
    db: LibraryDatabase,
    library_dir: Path,
    tmp_path: Path,
    make_image,
) -> None:
    source = make_image(tmp_path / "new.png")

    with pytest.raises(NotFoundError):
        import_wallpapers(db, [source], 9999, library_dir=library_dir)

    assert list(library_dir.iterdir()) == []
    assert db.list_wallpapers() == []


def test_import_skips_unsupported_and_missing_files(
    db: LibraryDatabase,
    library_dir: Path,
    tmp_path: Path,
    make_image,
) -> None:
    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"not an image")
    gif = make_image(tmp_path / "anim.gif", frames=2)

    imported = import_wallpapers(
        db,
        [corrupt, gif, tmp_path / "missing.png"],
        library_dir=library_dir,
    )

    assert imported == []
    assert list(library_dir.iterdir()) == []
