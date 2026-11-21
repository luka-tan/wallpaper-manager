"""GUI tests, rendered off-screen (QT_QPA_PLATFORM is set in conftest.py)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from src.database import Collection, LibraryDatabase
from src.window import WallpaperWindow


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def populated(
    db: LibraryDatabase,
    tmp_path: Path,
    make_image,
) -> tuple[LibraryDatabase, Collection, Collection]:
    """Space: a, b — Nature: c — no collection: d."""

    space = db.create_collection("Space")
    nature = db.create_collection("Nature")

    for name, collection in (("a", space), ("b", space), ("c", nature), ("d", None)):
        wallpaper, _ = db.add_wallpaper(make_image(tmp_path / f"{name}.png"))
        if collection is not None:
            db.add_to_collection(wallpaper.id, collection.id)

    return db, space, nature


@pytest.fixture
def window(qapp: QApplication, populated) -> Iterator[WallpaperWindow]:
    db, _, _ = populated
    window = WallpaperWindow(db)
    yield window
    window.close()
    window.deleteLater()
    flush_deferred_deletes()


def flush_deferred_deletes() -> None:
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def card_names(window: WallpaperWindow) -> list[str]:
    return [card.wallpaper.name for card in window.cards]


# --------------------------------------------------
# Bug 1 — collection selection filters the gallery
# --------------------------------------------------


def test_all_wallpapers_shown_initially(window: WallpaperWindow) -> None:
    assert card_names(window) == ["a.png", "b.png", "c.png", "d.png"]


def test_selecting_collection_filters_gallery(window: WallpaperWindow, populated) -> None:
    _, space, nature = populated

    window.select_collection(space.id)
    assert card_names(window) == ["a.png", "b.png"]

    window.select_collection(nature.id)
    assert card_names(window) == ["c.png"]

    window.select_collection(None)
    assert card_names(window) == ["a.png", "b.png", "c.png", "d.png"]


def test_sidebar_lists_database_collections(window: WallpaperWindow) -> None:
    labels = [button.text() for button in window.collection_buttons]

    assert labels == ["◈   Nature", "◈   Space"]


def test_sidebar_button_selects_collection(window: WallpaperWindow, populated) -> None:
    _, space, _ = populated
    space_button = window.collection_buttons[1]

    space_button.click()

    assert window.current_collection_id == space.id
    assert card_names(window) == ["a.png", "b.png"]


# --------------------------------------------------
# Bug 2 — old cards are disposed of
# --------------------------------------------------


def test_old_cards_are_deleted_on_reload(window: WallpaperWindow, populated) -> None:
    _, space, _ = populated
    old_cards = list(window.cards)

    window.select_collection(space.id)
    flush_deferred_deletes()

    assert all(not shiboken6.isValid(card) for card in old_cards)
    assert all(shiboken6.isValid(card) for card in window.cards)


def test_repeated_switching_does_not_accumulate_cards(
    window: WallpaperWindow,
    populated,
) -> None:
    from src.window import WallpaperCard

    _, space, nature = populated

    for _ in range(5):
        window.select_collection(space.id)
        window.select_collection(nature.id)
        window.select_collection(None)
    flush_deferred_deletes()

    alive = window.grid_widget.findChildren(WallpaperCard)
    assert len(alive) == len(window.cards) == 4


# --------------------------------------------------
# Bug 3 — thumbnail errors and missing files
# --------------------------------------------------


def test_corrupt_image_does_not_prevent_window_from_opening(
    qapp: QApplication,
    populated,
    tmp_path: Path,
) -> None:
    db, _, _ = populated
    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"definitely not a png")
    db.add_wallpaper(corrupt)

    window = WallpaperWindow(db)

    cards = {card.wallpaper.name: card for card in window.cards}
    assert cards["corrupt.png"].thumbnail.text() == "Preview unavailable"
    assert not cards["a.png"].thumbnail.pixmap().isNull()
    window.deleteLater()


def test_missing_file_is_not_shown(
    qapp: QApplication,
    populated,
    tmp_path: Path,
) -> None:
    db, _, _ = populated
    db.add_wallpaper(tmp_path / "vanished.png")

    window = WallpaperWindow(db)

    assert "vanished.png" not in card_names(window)
    window.deleteLater()


def test_selecting_file_deleted_after_loading(
    window: WallpaperWindow,
    tmp_path: Path,
) -> None:
    card = window.cards[0]
    card.wallpaper.unlink()

    window.select_wallpaper(card.wallpaper)

    assert window.preview_image.text() == "File not found"
    assert not window.apply_button.isEnabled()
    assert window.selected_wallpaper is None


def test_selecting_wallpaper_shows_metadata(window: WallpaperWindow) -> None:
    card = window.cards[0]

    window.select_wallpaper(card.wallpaper)

    assert window.selected_wallpaper == card.wallpaper
    assert window.preview_name.text() == "a.png"
    assert window.resolution_label.text() == "Resolution  64 × 40"
    assert window.apply_button.isEnabled()
