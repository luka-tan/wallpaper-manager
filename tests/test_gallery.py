"""The thumbnail grid (wallpaper_manager/gallery.py)."""

from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QContextMenuEvent
from PySide6.QtTest import QTest

from wallpaper_manager import theme
from wallpaper_manager import wallpaper as wallpaper_module
from wallpaper_manager.database import Wallpaper
from wallpaper_manager.gallery import RING_GAP, SIDE_MARGIN, WallpaperGrid, image_height
from wallpaper_manager.theme import FALLBACK, Colors

LEFT = Qt.MouseButton.LeftButton


@pytest.fixture(autouse=True)
def thumbnail_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wallpaper_module, "THUMBNAIL_DIR", tmp_path / "thumbnails")


def records(folder: Path, count: int, real: bool = False) -> list[Wallpaper]:
    items = []
    for number in range(count):
        path = folder / f"wall-{number:03}.png"
        if real:
            Image.new("RGB", (640, 400), (200, 40, 40)).save(path)
        items.append(Wallpaper(number + 1, path, path.name, "image", "2026-01-01"))
    return items


@pytest.fixture
def make_grid(qapp):
    created = []

    def factory(items=(), size=(1000, 640)) -> WallpaperGrid:
        grid = WallpaperGrid()
        grid.setStyleSheet(theme.style_sheet())
        grid.resize(*size)
        grid.set_wallpapers(items)
        grid.events = []
        for name in ("selection_changed", "wallpaper_clicked", "wallpaper_double_clicked"):
            getattr(grid, name).connect(
                lambda item, name=name: grid.events.append((name, item.id))
            )
        grid.menu_requested.connect(
            lambda item, position: grid.events.append(("menu", item.id))
        )
        grid.show()
        qapp.processEvents()
        created.append(grid)
        return grid

    yield factory

    for grid in created:
        grid.stop()
        grid.close()
        grid.deleteLater()


def cell(grid: WallpaperGrid, row: int):
    return grid.visualRect(grid.model().index(row, 0))


def click(grid: WallpaperGrid, row: int, button=LEFT, modifier=Qt.KeyboardModifier.NoModifier):
    QTest.mouseClick(grid.viewport(), button, modifier, cell(grid, row).center())


def names(grid: WallpaperGrid) -> list[str]:
    return [item.path.stem for item in grid.shown_wallpapers()]


# Layout


@pytest.mark.parametrize("columns", [2, 3, 4, 5])
@pytest.mark.parametrize("count", [6, 60])  # without and with a scroll bar
def test_columns_at_every_width(make_grid, qapp, tmp_path, columns, count) -> None:
    grid = make_grid(records(tmp_path, count))
    grid.set_columns(columns)

    for width in range(760, 1500, 37):
        grid.resize(width, 640)
        qapp.processEvents()
        tops = [cell(grid, row).top() for row in range(columns + 1)]
        assert len(set(tops[:columns])) == 1 and tops[columns] > tops[0], width

        image = grid._delegate.image_rect(cell(grid, 0))
        assert image.height() == image_height(image.width())
        left = grid.viewport().x() + image.left()
        last = grid._delegate.image_rect(cell(grid, columns - 1))
        right = grid.width() - (grid.viewport().x() + last.right() + 1)
        assert left == SIDE_MARGIN
        assert SIDE_MARGIN <= right < SIDE_MARGIN + columns, width
        assert grid.horizontalScrollBar().maximum() == 0


def test_narrow_window_has_fewer_columns(make_grid, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 6), size=(330, 300))
    grid.set_columns(5)

    assert (grid.columns, grid.visible_columns) == (5, 2)


def test_columns_are_limited(make_grid) -> None:
    grid = make_grid()
    grid.set_columns(1)
    assert grid.columns == 2
    grid.set_columns(9)
    assert grid.columns == 5


def test_resizing_the_cells_stays_on_the_same_wallpapers(make_grid, qapp, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 100))
    grid.scrollTo(grid.model().index(60, 0), grid.ScrollHint.PositionAtTop)

    grid.set_columns(5)
    qapp.processEvents()

    assert grid.viewport().rect().intersects(cell(grid, 60))


# Virtualisation


def test_only_visible_wallpapers_are_loaded(make_grid, wait_until, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 500, real=True))

    assert wait_until(lambda: grid.loader._entries and not grid.loader.busy)
    loaded = {path.stem for path in grid.loader._entries}

    assert "wall-000" in loaded and "wall-499" not in loaded
    assert len(loaded) <= 12

    grid.scrollToBottom()
    assert wait_until(
        lambda: any(path.stem == "wall-499" for path in grid.loader._entries)
    )
    assert len(grid.loader._entries) <= 24


def test_no_widget_per_wallpaper(make_grid, tmp_path) -> None:
    few = make_grid(records(tmp_path, 1))
    many = make_grid(records(tmp_path, 500))

    assert len(many.findChildren(object)) == len(few.findChildren(object))


# Selection


def test_click_selects_and_reports(make_grid, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 6))

    click(grid, 1)

    assert grid.selected_wallpaper().id == 2
    assert grid.events == [("wallpaper_clicked", 2)]


def test_arrows_move_the_selection_without_a_click(make_grid, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 9))
    click(grid, 0)
    grid.events.clear()

    for key in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Up):
        QTest.keyClick(grid, key)

    assert grid.events == [("selection_changed", id_) for id_ in (2, 5, 4, 1)]


def test_first_arrow_selects_something(make_grid, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 3))
    QTest.keyClick(grid, Qt.Key.Key_Right)
    assert grid.selected_wallpaper() is not None


def test_nothing_deselects_by_accident(make_grid, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 1))
    click(grid, 0)
    grid.events.clear()

    QTest.mouseClick(grid.viewport(), LEFT, pos=QPoint(900, 500))  # empty area
    click(grid, 0, modifier=Qt.KeyboardModifier.ControlModifier)

    assert len(grid.selectionModel().selectedIndexes()) == 1
    assert grid.events == [("wallpaper_clicked", 1)]


def test_dragging_does_not_select_on_the_way(make_grid, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 6))
    view = grid.viewport()
    QTest.mousePress(view, LEFT, pos=cell(grid, 0).center())
    QTest.mouseMove(view, cell(grid, 2).center())
    QTest.mouseRelease(view, LEFT, pos=cell(grid, 2).center())

    assert grid.selected_wallpaper().id == 1


def test_double_click(make_grid, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 3))
    centre = cell(grid, 2).center()

    QTest.mouseDClick(grid.viewport(), Qt.MouseButton.RightButton, pos=centre)
    assert ("wallpaper_double_clicked", 3) not in grid.events
    QTest.mouseDClick(grid.viewport(), LEFT, pos=centre)
    assert grid.events.count(("wallpaper_double_clicked", 3)) == 1


def test_menu_keeps_the_selection(make_grid, qapp, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 3))
    click(grid, 0)
    grid.events.clear()

    click(grid, 1, button=Qt.MouseButton.RightButton)
    centre = cell(grid, 1).center()
    event = QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse, centre, grid.viewport().mapToGlobal(centre)
    )
    qapp.sendEvent(grid.viewport(), event)

    assert grid.events == [("menu", 2)]
    assert grid.selected_wallpaper().id == 1


def test_letters_do_not_jump_to_a_name(make_grid, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 3))
    QTest.keyClicks(grid, "wf")
    assert grid.selected_wallpaper() is None


# Content


def test_search_hides_then_restores_the_selection(make_grid, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 12))
    click(grid, 1)
    grid.events.clear()

    grid.set_query(" WALL-01 ")
    assert names(grid) == ["wall-010", "wall-011"]
    assert grid.selectionModel().selectedIndexes() == []
    assert grid.selected_wallpaper().id == 2

    grid.set_query("")
    assert grid.shown_count == 12
    assert [index.row() for index in grid.selectionModel().selectedIndexes()] == [1]
    assert grid.events == []  # only the user's actions are reported


def test_edits_keep_scrolling_search_and_selection(make_grid, qapp, tmp_path) -> None:
    items = records(tmp_path, 200)
    grid = make_grid(items)
    grid.set_query("wall")
    grid.select(100)
    grid.verticalScrollBar().setValue(2000)
    qapp.processEvents()

    grid.set_wallpapers(items)
    assert grid.verticalScrollBar().value() == 2000
    grid.remove_wallpaper(50)
    qapp.processEvents()

    assert grid.verticalScrollBar().value() == 2000
    assert grid.shown_count == 199
    assert grid.selected_wallpaper().id == 100
    assert grid.events == []


def test_removing_the_selected_wallpaper_selects_nothing_else(make_grid, tmp_path) -> None:
    grid = make_grid(records(tmp_path, 3))
    click(grid, 1)
    grid.events.clear()

    grid.remove_wallpaper(2)

    assert grid.selected_wallpaper() is None
    assert grid.selectionModel().selectedIndexes() == []
    assert grid.events == []


def test_favorite_update_survives_a_search(make_grid, tmp_path) -> None:
    items = records(tmp_path, 3)
    grid = make_grid(items)

    grid.update_wallpaper(replace(items[0], is_favorite=True))
    grid.set_query("wall")

    assert grid.shown_wallpapers()[0].is_favorite
    text = grid.model().index(0, 0).data(Qt.ItemDataRole.AccessibleTextRole)
    assert text == "wall-000, Favorite"


# Painting


def test_cells_are_painted_with_the_theme(make_grid, wait_until, tmp_path) -> None:
    items = records(tmp_path, 3, real=True)
    items[1] = replace(items[1], type="video")
    items[2] = replace(items[2], is_favorite=True)
    grid = make_grid(items)
    grid.select(1)
    colors = Colors(accent="#00ff00", background="#0000ff")
    grid.set_colors(colors)
    assert wait_until(lambda: not grid.loader.busy)

    shot = grid.grab().toImage()
    origin = grid.viewport().pos()

    def color(point: QPoint) -> QColor:
        return shot.pixelColor(point + origin)

    first, second, third = (
        grid._delegate.image_rect(cell(grid, row)) for row in range(3)
    )
    middle = first.center()
    assert color(middle).red() > 180  # the image itself
    ring = QPoint(first.left() - RING_GAP - 1, middle.y())
    assert color(ring).name() == "#00ff00"
    assert color(QPoint(second.left() - RING_GAP - 1, middle.y())).name() != "#00ff00"
    assert color(second.topLeft() + QPoint(11, 16)).blue() > 180  # type badge
    star = QPoint(third.right() - 5, third.bottom() + 1 + 7 + 8)
    assert color(star).name() == "#00ff00"


def test_failure_is_explained(make_grid, wait_until, tmp_path) -> None:
    items = records(tmp_path, 1)  # the file does not exist
    grid = make_grid(items)
    index = grid.model().index(0, 0)
    assert index.data(Qt.ItemDataRole.ToolTipRole) == "wall-000.png"

    assert wait_until(lambda: grid.loader.failure(items[0]) is not None)
    assert index.data(Qt.ItemDataRole.ToolTipRole).startswith("[Errno 2]")
    assert grid.grab().toImage().pixelColor(200, 40).name() == FALLBACK.surface


def test_painting_again_changes_nothing(make_grid, wait_until, tmp_path) -> None:
    # On a transparent background, the edges of texts would get thicker.
    grid = make_grid(records(tmp_path, 3, real=True))
    assert wait_until(lambda: not grid.loader.busy)
    first = grid.grab().toImage()

    for _ in range(3):
        grid.viewport().repaint()

    assert grid.grab().toImage() == first
    corner = grid.viewport().pos() + QPoint(2, 2)
    assert first.pixelColor(corner).name() == FALLBACK.background
