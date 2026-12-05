"""GUI tests, rendered off-screen (QT_QPA_PLATFORM is set in conftest.py)."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from src import dialogs
from src.database import Collection, LibraryDatabase, Wallpaper
from src.window import WallpaperCard, WallpaperWindow


@dataclass
class FakePrompts:
    """Stands in for every modal dialog (a real one would block the test)."""

    names: list[str | None] = field(default_factory=list)  # queued answers
    asked: list[tuple[str, str]] = field(default_factory=list)  # (title, initial)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    confirm: bool = True
    confirmations: list[tuple[str, int]] = field(default_factory=list)
    # Collection picker: the IDs to "tick", or None to cancel.
    picked: set[int] | None = None
    picker_calls: list[tuple[str, list[str], set[int]]] = field(
        default_factory=list
    )
    # "Add wallpaper" file dialog: the files to "choose" ([] = cancel).
    files_to_add: list[Path] = field(default_factory=list)
    file_dialogs: int = 0
    import_reports: list = field(default_factory=list)


@pytest.fixture(autouse=True)
def prompts(monkeypatch: pytest.MonkeyPatch) -> FakePrompts:
    fake = FakePrompts()

    def ask_collection_name(parent, title, initial=""):
        fake.asked.append((title, initial))
        return fake.names.pop(0) if fake.names else None

    def confirm(parent, name, count):
        fake.confirmations.append((name, count))
        return fake.confirm

    def choose_collections(parent, filename, collections, selected_ids):
        fake.picker_calls.append(
            (filename, [c.name for c in collections], set(selected_ids))
        )
        return fake.picked

    monkeypatch.setattr(dialogs, "ask_collection_name", ask_collection_name)
    monkeypatch.setattr(
        dialogs,
        "show_warning",
        lambda parent, title, message: fake.warnings.append(message),
    )
    monkeypatch.setattr(
        dialogs,
        "show_error",
        lambda parent, title, message: fake.errors.append(message),
    )
    monkeypatch.setattr(dialogs, "confirm_delete_collection", confirm)
    monkeypatch.setattr(dialogs, "confirm_delete_wallpaper", confirm)
    monkeypatch.setattr(dialogs, "choose_collections", choose_collections)

    def choose_wallpaper_files(parent):
        fake.file_dialogs += 1
        return list(fake.files_to_add)

    monkeypatch.setattr(dialogs, "choose_wallpaper_files", choose_wallpaper_files)
    monkeypatch.setattr(
        dialogs,
        "show_import_report",
        lambda parent, report: fake.import_reports.append(report),
    )

    return fake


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
    return [card.wallpaper.filename for card in window.cards]


def visible_names(window: WallpaperWindow) -> list[str]:
    return [
        card.wallpaper.filename
        for card in window.cards
        if card.property("matches_search")
    ]


def card_named(window: WallpaperWindow, filename: str) -> WallpaperCard:
    return next(c for c in window.cards if c.wallpaper.filename == filename)


def is_active(button) -> bool:
    return button.property("active") is True


def trigger(menu, text: str) -> None:
    action = next(a for a in menu.actions() if a.text() == text)
    action.trigger()


# --------------------------------------------------
# Collection filtering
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
    labels = [button.text() for button in window.collection_buttons.values()]

    assert labels == ["◈  Nature", "◈  Space"]


def test_sidebar_button_selects_collection(window: WallpaperWindow, populated) -> None:
    _, space, _ = populated

    window.collection_buttons[space.id].click()

    assert window.current_collection_id == space.id
    assert card_names(window) == ["a.png", "b.png"]


# --------------------------------------------------
# Card disposal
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
    _, space, nature = populated

    for _ in range(5):
        window.select_collection(space.id)
        window.select_collection(nature.id)
        window.select_collection(None)
        window.reload_gallery()
    flush_deferred_deletes()

    alive = window.grid_widget.findChildren(WallpaperCard)
    assert len(alive) == len(window.cards) == 4


# --------------------------------------------------
# Thumbnail errors and missing files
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

    assert card_named(window, "corrupt.png").thumbnail.text() == "Preview unavailable"
    assert not card_named(window, "a.png").thumbnail.pixmap().isNull()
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


def test_selecting_file_deleted_after_loading(window: WallpaperWindow) -> None:
    card = window.cards[0]
    card.wallpaper.path.unlink()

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
    assert window.format_label.text() == "Format  PNG"
    assert window.apply_button.isEnabled()


# --------------------------------------------------
# D1 — cards hold Wallpaper records
# --------------------------------------------------


def test_cards_hold_database_records(window: WallpaperWindow, populated) -> None:
    db, _, _ = populated

    for card in window.cards:
        assert isinstance(card.wallpaper, Wallpaper)
        assert db.get_wallpaper(card.wallpaper.id) == card.wallpaper


def test_identical_filenames_are_selected_independently(
    qapp: QApplication,
    db: LibraryDatabase,
    tmp_path: Path,
    make_image,
) -> None:
    first, _ = db.add_wallpaper(make_image(tmp_path / "one" / "same.png"))
    second, _ = db.add_wallpaper(make_image(tmp_path / "two" / "same.png"))
    window = WallpaperWindow(db)

    window.select_wallpaper(second)

    selected = [c.wallpaper.id for c in window.cards if c.property("selected")]
    assert selected == [second.id]
    assert window.selected_wallpaper.id == second.id != first.id
    window.deleteLater()


# --------------------------------------------------
# Active collection highlight and header
# --------------------------------------------------


def test_all_button_is_active_initially(window: WallpaperWindow) -> None:
    assert is_active(window.all_button)
    assert not any(is_active(b) for b in window.collection_buttons.values())


def test_active_highlight_follows_selection(window: WallpaperWindow, populated) -> None:
    _, space, nature = populated

    window.select_collection(space.id)

    assert is_active(window.collection_buttons[space.id])
    assert not is_active(window.collection_buttons[nature.id])
    assert not is_active(window.all_button)

    window.all_button.click()

    assert is_active(window.all_button)
    assert not is_active(window.collection_buttons[space.id])


def test_header_shows_library_title_and_count(window: WallpaperWindow) -> None:
    assert window.page_title.text() == "Wallpapers"
    assert window.count_label.text() == "4 wallpapers in your library"


def test_header_shows_collection_name_and_count(
    window: WallpaperWindow,
    populated,
) -> None:
    _, space, nature = populated

    window.select_collection(space.id)
    assert window.page_title.text() == "Space"
    assert window.count_label.text() == "2 wallpapers in this collection"

    window.select_collection(nature.id)
    assert window.count_label.text() == "1 wallpaper in this collection"


def test_long_collection_name_is_elided_with_tooltip(
    qapp: QApplication,
    db: LibraryDatabase,
) -> None:
    name = ("An extremely long collection name " * 2).strip()
    collection = db.create_collection(name)
    window = WallpaperWindow(db)
    window.resize(1150, 720)
    window.show()
    qapp.processEvents()

    button = window.collection_buttons[collection.id]
    shown = button.displayed_text()
    assert button.text() == f"◈  {name}"
    assert shown.endswith("…")
    assert button.fontMetrics().horizontalAdvance(shown) <= button.available_text_width()
    assert button.available_text_width() == 123  # 175 px sidebar minus chrome
    assert button.toolTip() == name

    window.select_collection(collection.id)
    qapp.processEvents()
    assert window.page_title.text() == name
    assert window.page_title.displayed_text().endswith("…")
    assert window.page_title.toolTip() == name
    window.close()
    window.deleteLater()


def test_long_texts_do_not_widen_the_window(
    qapp: QApplication,
    db: LibraryDatabase,
) -> None:
    window = WallpaperWindow(db)
    window.show()
    qapp.processEvents()
    minimum = window.minimumSizeHint().width()

    collection = db.create_collection("x" * 100)
    window.refresh_collections()
    window.select_collection(collection.id)
    window.show_feedback(f"Renamed to “{'y' * 100}”")
    qapp.processEvents()

    assert window.minimumSizeHint().width() == minimum
    window.close()
    window.deleteLater()


def test_short_header_text_is_not_elided(window: WallpaperWindow, qapp) -> None:
    window.resize(1150, 720)
    window.show()
    qapp.processEvents()

    assert window.page_title.displayed_text() == "Wallpapers"
    assert window.page_title.toolTip() == ""
    window.close()


def test_delete_confirmation_uses_danger_style(window: WallpaperWindow, qapp) -> None:
    from PySide6.QtGui import QColor

    # Use the real builder (the autouse fixture only replaces confirm_*).
    box, delete_button = dialogs.build_delete_collection_box(window, "Space", 2)
    box.show()
    qapp.processEvents()

    assert delete_button.palette().button().color() == QColor("#4a2a2c")
    box.close()


# --------------------------------------------------
# Gallery state preservation
# --------------------------------------------------


def test_reload_preserves_search_filter(window: WallpaperWindow) -> None:
    window.search_input.setText("c")

    window.reload_gallery()

    assert window.search_input.text() == "c"
    assert visible_names(window) == ["c.png"]


def test_load_wallpapers_reapplies_search_filter(window: WallpaperWindow) -> None:
    window.search_input.setText("b")

    window.load_wallpapers()

    assert visible_names(window) == ["b.png"]


def test_reload_preserves_selection_by_id(window: WallpaperWindow) -> None:
    window.select_wallpaper(card_named(window, "b.png").wallpaper)
    selected_id = window.selected_wallpaper.id

    window.reload_gallery()

    assert window.selected_wallpaper.id == selected_id
    assert card_named(window, "b.png").property("selected") is True
    assert window.preview_name.text() == "b.png"


def test_reload_clears_selection_when_wallpaper_left_view(
    window: WallpaperWindow,
    populated,
) -> None:
    db, space, _ = populated
    window.select_collection(space.id)
    a = card_named(window, "a.png").wallpaper
    window.select_wallpaper(a)

    db.remove_from_collection(a.id, space.id)
    window.reload_gallery()

    assert window.selected_wallpaper is None
    assert window.preview_name.text() == "No selection"
    assert not window.apply_button.isEnabled()


def test_reload_preserves_scroll_position(
    qapp: QApplication,
    db: LibraryDatabase,
    tmp_path: Path,
    make_image,
) -> None:
    for index in range(30):
        db.add_wallpaper(make_image(tmp_path / f"w{index:02}.png"))
    window = WallpaperWindow(db)
    window.resize(850, 550)
    window.show()
    qapp.processEvents()

    scroll_bar = window.scroll_area.verticalScrollBar()
    assert scroll_bar.maximum() > 0
    scroll_bar.setValue(scroll_bar.maximum() // 2)
    position = scroll_bar.value()

    window.reload_gallery()
    qapp.processEvents()

    assert scroll_bar.value() == position
    window.close()
    window.deleteLater()


# --------------------------------------------------
# Collection menu
# --------------------------------------------------


def test_collection_menu_actions(window: WallpaperWindow, populated) -> None:
    _, space, _ = populated

    menu = window.build_collection_menu(space.id)

    assert [a.text() for a in menu.actions()] == ["Rename…", "Delete collection…"]


def test_collection_buttons_request_custom_menu(window: WallpaperWindow) -> None:
    from PySide6.QtCore import Qt

    for button in window.collection_buttons.values():
        assert button.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu


# --------------------------------------------------
# Rename
# --------------------------------------------------


def test_rename_collection(window: WallpaperWindow, populated, prompts) -> None:
    db, space, _ = populated
    window.select_collection(space.id)
    prompts.names = ["Cosmos"]

    trigger(window.build_collection_menu(space.id), "Rename…")

    assert prompts.asked == [("Rename collection", "Space")]
    assert db.get_collection(space.id).name == "Cosmos"
    assert window.collection_buttons[space.id].text() == "◈  Cosmos"
    assert window.page_title.text() == "Cosmos"
    assert window.count_label.text() == "Renamed to “Cosmos”"
    assert is_active(window.collection_buttons[space.id])
    assert card_names(window) == ["a.png", "b.png"]


def test_rename_duplicate_warns_and_reprompts_with_text(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    db, space, _ = populated
    prompts.names = ["nature", None]  # duplicate (ignoring case), then cancel

    trigger(window.build_collection_menu(space.id), "Rename…")

    assert len(prompts.warnings) == 1
    assert "already exists" in prompts.warnings[0]
    assert prompts.asked[1] == ("Rename collection", "nature")
    assert db.get_collection(space.id).name == "Space"


def test_rename_rejects_too_long_name(window: WallpaperWindow, populated, prompts) -> None:
    db, space, _ = populated
    prompts.names = ["x" * 101, None]

    trigger(window.build_collection_menu(space.id), "Rename…")

    assert "100 characters" in prompts.warnings[0]
    assert db.get_collection(space.id).name == "Space"


def test_rename_cancel_changes_nothing(window: WallpaperWindow, populated, prompts) -> None:
    db, space, _ = populated
    before = window.count_label.text()

    trigger(window.build_collection_menu(space.id), "Rename…")

    assert db.get_collection(space.id).name == "Space"
    assert window.count_label.text() == before
    assert prompts.warnings == []


def test_rename_vanished_collection_recovers(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    db, space, _ = populated
    window.select_collection(space.id)
    menu = window.build_collection_menu(space.id)
    db.delete_collection(space.id)  # deleted behind the window's back

    trigger(menu, "Rename…")

    assert prompts.asked == []
    assert prompts.warnings == ["This collection no longer exists."]
    assert space.id not in window.collection_buttons
    assert window.current_collection_id is None
    assert is_active(window.all_button)


# --------------------------------------------------
# Delete
# --------------------------------------------------


def test_delete_current_collection_keeps_wallpapers(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    db, space, _ = populated
    window.select_collection(space.id)
    window.select_wallpaper(card_named(window, "a.png").wallpaper)
    files = [card.wallpaper.path for card in window.cards]

    trigger(window.build_collection_menu(space.id), "Delete collection…")

    assert prompts.confirmations == [("Space", 2)]
    assert db.get_collection(space.id) is None
    assert space.id not in window.collection_buttons
    assert all(path.is_file() for path in files)
    assert len(db.list_wallpapers()) == 4

    assert window.current_collection_id is None
    assert is_active(window.all_button)
    assert card_names(window) == ["a.png", "b.png", "c.png", "d.png"]
    assert window.selected_wallpaper.filename == "a.png"
    assert window.page_title.text() == "Wallpapers"
    assert window.count_label.text() == "Deleted collection “Space”"


def test_delete_current_collection_preserves_search(
    window: WallpaperWindow,
    populated,
) -> None:
    _, space, _ = populated
    window.select_collection(space.id)
    window.search_input.setText("b")

    trigger(window.build_collection_menu(space.id), "Delete collection…")

    assert window.search_input.text() == "b"
    assert visible_names(window) == ["b.png"]


def test_delete_other_collection_keeps_current_view(
    window: WallpaperWindow,
    populated,
) -> None:
    db, space, nature = populated
    window.select_collection(space.id)

    trigger(window.build_collection_menu(nature.id), "Delete collection…")

    assert db.get_collection(nature.id) is None
    assert window.current_collection_id == space.id
    assert is_active(window.collection_buttons[space.id])
    assert card_names(window) == ["a.png", "b.png"]
    assert [w.filename for w in db.list_wallpapers()] == [
        "a.png", "b.png", "c.png", "d.png"
    ]


def test_delete_cancel_keeps_collection(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    db, space, _ = populated
    prompts.confirm = False

    trigger(window.build_collection_menu(space.id), "Delete collection…")

    assert db.get_collection(space.id) is not None
    assert space.id in window.collection_buttons
    assert len(db.list_wallpapers(space.id)) == 2


def test_delete_empty_collection_reports_zero(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    db, _, _ = populated
    empty = db.create_collection("Empty")
    window.refresh_collections()

    trigger(window.build_collection_menu(empty.id), "Delete collection…")

    assert prompts.confirmations == [("Empty", 0)]
    assert db.get_collection(empty.id) is None


# --------------------------------------------------
# Create
# --------------------------------------------------


def test_new_collection_button_creates_and_selects(
    window: WallpaperWindow,
    prompts,
) -> None:
    prompts.names = ["Minimal"]

    window.new_collection_button.click()

    collection = window.db.get_collection_by_name("Minimal")
    assert collection is not None
    assert window.current_collection_id == collection.id
    assert is_active(window.collection_buttons[collection.id])
    assert window.page_title.text() == "Minimal"
    assert card_names(window) == []


def test_new_collection_duplicate_reprompts(window: WallpaperWindow, prompts) -> None:
    prompts.names = ["SPACE", "Space 2"]

    window.new_collection_button.click()

    assert "already exists" in prompts.warnings[0]
    assert prompts.asked == [("New collection", ""), ("New collection", "SPACE")]
    assert window.db.get_collection_by_name("Space 2") is not None


# --------------------------------------------------
# Temporary feedback
# --------------------------------------------------


def test_feedback_expires_and_restores_count(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    _, space, _ = populated
    prompts.names = ["Cosmos"]
    trigger(window.build_collection_menu(space.id), "Rename…")
    assert window.feedback_timer.isActive()

    window.reload_gallery()  # a refresh must not overwrite the message early
    assert window.count_label.text() == "Renamed to “Cosmos”"

    window.feedback_timer.stop()
    window.feedback_timer.timeout.emit()

    assert window.count_label.text() == "4 wallpapers in your library"


# --------------------------------------------------
# Sidebar spacing (approved fix for clipped labels)
# --------------------------------------------------


def test_fixed_sidebar_labels_fit_without_clipping(window: WallpaperWindow, qapp) -> None:
    from PySide6.QtWidgets import QStyle, QStyleOptionButton

    window.resize(1150, 720)
    window.show()
    qapp.processEvents()

    for button in (window.all_button, window.new_collection_button):
        option = QStyleOptionButton()
        button.initStyleOption(option)
        available = button.style().subElementRect(
            QStyle.SubElement.SE_PushButtonContents, option, button
        ).width()
        assert button.fontMetrics().horizontalAdvance(button.text()) <= available
    window.close()


# --------------------------------------------------
# Card menu
# --------------------------------------------------


def submenu(menu, text: str):
    return next(a for a in menu.actions() if a.text() == text).menu()


def action_texts(menu) -> list[str]:
    return [a.text() for a in menu.actions() if not a.isSeparator()]


def test_card_menu_in_library_view(window: WallpaperWindow) -> None:
    menu = window.build_card_menu(card_named(window, "a.png").wallpaper)

    assert action_texts(menu) == [
        "Apply wallpaper",
        "Add to favorites",
        "Add to collection",
        "Collections…",
        "Delete from library…",
    ]


def test_card_menu_in_collection_view(window: WallpaperWindow, populated) -> None:
    _, space, _ = populated
    window.select_collection(space.id)

    menu = window.build_card_menu(card_named(window, "a.png").wallpaper)

    assert action_texts(menu) == [
        "Apply wallpaper",
        "Add to favorites",
        "Add to collection",
        "Collections…",
        "Move to",
        "Remove from “Space”",
        "Delete from library…",
    ]
    assert action_texts(submenu(menu, "Move to")) == ["Nature"]


def test_add_submenu_lists_only_other_collections(window: WallpaperWindow) -> None:
    menu = window.build_card_menu(card_named(window, "a.png").wallpaper)  # in Space

    assert action_texts(submenu(menu, "Add to collection")) == [
        "Nature",
        "New collection…",
    ]


def test_right_click_selects_the_card(window: WallpaperWindow, monkeypatch) -> None:
    from PySide6.QtCore import QPoint

    # PySide6 ignores class-level patches of QMenu.exec, so the menu itself
    # is replaced by a stub that records the popup instead of blocking.
    shown = []

    class StubMenu:
        def exec(self, position):
            shown.append(position)

        def deleteLater(self):
            pass

    monkeypatch.setattr(window, "build_card_menu", lambda wallpaper: StubMenu())
    b = card_named(window, "b.png")

    b.menu_requested.emit(b.wallpaper, QPoint(10, 20))

    assert window.selected_wallpaper.id == b.wallpaper.id
    assert shown == [QPoint(10, 20)]


# --------------------------------------------------
# Add to collection
# --------------------------------------------------


def test_add_to_collection_from_submenu(window: WallpaperWindow, populated) -> None:
    db, space, nature = populated
    a = card_named(window, "a.png").wallpaper
    window.select_wallpaper(a)

    trigger(submenu(window.build_card_menu(a), "Add to collection"), "Nature")

    assert {c.id for c in db.get_wallpaper_collections(a.id)} == {space.id, nature.id}
    assert window.collections_label.text() == "Collections  Nature, Space"
    assert window.count_label.text() == "Added to “Nature”"
    assert len(window.cards) == 4


def test_add_to_new_collection(window: WallpaperWindow, populated, prompts) -> None:
    db, space, _ = populated
    a = card_named(window, "a.png").wallpaper
    prompts.names = ["Minimal"]

    trigger(submenu(window.build_card_menu(a), "Add to collection"), "New collection…")

    minimal = db.get_collection_by_name("Minimal")
    assert {c.id for c in db.get_wallpaper_collections(a.id)} == {space.id, minimal.id}
    assert minimal.id in window.collection_buttons
    assert window.current_collection_id is None  # no navigation


def test_add_to_new_collection_duplicate_creates_nothing(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    db, _, _ = populated
    a = card_named(window, "a.png").wallpaper
    prompts.names = ["nature", None]

    trigger(submenu(window.build_card_menu(a), "Add to collection"), "New collection…")

    assert "already exists" in prompts.warnings[0]
    assert len(db.list_collections()) == 2
    assert len(db.get_wallpaper_collections(a.id)) == 1


# --------------------------------------------------
# Collections… (checklist)
# --------------------------------------------------


def test_checklist_receives_current_memberships(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    _, space, _ = populated
    a = card_named(window, "a.png").wallpaper

    trigger(window.build_card_menu(a), "Collections…")

    assert prompts.picker_calls == [("a.png", ["Nature", "Space"], {space.id})]


def test_checklist_sets_multiple_collections(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    db, space, nature = populated
    d = card_named(window, "d.png").wallpaper  # in no collection
    window.select_wallpaper(d)
    prompts.picked = {space.id, nature.id}

    trigger(window.build_card_menu(d), "Collections…")

    assert {c.id for c in db.get_wallpaper_collections(d.id)} == {space.id, nature.id}
    assert window.collections_label.text() == "Collections  Nature, Space"
    assert window.count_label.text() == "Collections updated: 2 added, 0 removed"


def test_checklist_unticking_current_collection_removes_card(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    db, space, nature = populated
    window.select_collection(space.id)
    a = card_named(window, "a.png").wallpaper
    prompts.picked = {nature.id}

    trigger(window.build_card_menu(a), "Collections…")

    assert card_names(window) == ["b.png"]
    assert {c.id for c in db.get_wallpaper_collections(a.id)} == {nature.id}


def test_checklist_cancel_changes_nothing(window: WallpaperWindow, populated, prompts) -> None:
    db, space, _ = populated
    a = card_named(window, "a.png").wallpaper
    before = window.count_label.text()

    trigger(window.build_card_menu(a), "Collections…")  # prompts.picked is None

    assert {c.id for c in db.get_wallpaper_collections(a.id)} == {space.id}
    assert window.count_label.text() == before


# --------------------------------------------------
# Remove from collection
# --------------------------------------------------


def test_remove_from_collection_keeps_file_and_other_memberships(
    window: WallpaperWindow,
    populated,
) -> None:
    db, space, nature = populated
    window.select_collection(space.id)
    a = card_named(window, "a.png").wallpaper
    db.add_to_collection(a.id, nature.id)

    trigger(window.build_card_menu(a), "Remove from “Space”")

    assert card_names(window) == ["b.png"]
    assert a.path.is_file()
    assert db.get_wallpaper(a.id) == a
    assert {c.id for c in db.get_wallpaper_collections(a.id)} == {nature.id}
    assert window.count_label.text() == "Removed from “Space”"


def test_remove_does_not_rebuild_other_cards(window: WallpaperWindow, populated) -> None:
    _, space, _ = populated
    window.select_collection(space.id)
    b_card = card_named(window, "b.png")

    trigger(window.build_card_menu(card_named(window, "a.png").wallpaper),
            "Remove from “Space”")
    flush_deferred_deletes()

    assert window.cards == [b_card]
    assert shiboken6.isValid(b_card)


def test_remove_preserves_search_and_selection(window: WallpaperWindow, populated) -> None:
    db, space, _ = populated
    window.select_collection(space.id)
    window.search_input.setText(".png")
    b = card_named(window, "b.png").wallpaper
    window.select_wallpaper(b)

    trigger(window.build_card_menu(card_named(window, "a.png").wallpaper),
            "Remove from “Space”")

    assert window.search_input.text() == ".png"
    assert visible_names(window) == ["b.png"]
    assert window.selected_wallpaper.id == b.id
    assert window.preview_name.text() == "b.png"


def test_removing_selected_card_clears_preview(window: WallpaperWindow, populated) -> None:
    _, space, _ = populated
    window.select_collection(space.id)
    a = card_named(window, "a.png").wallpaper
    window.select_wallpaper(a)

    trigger(window.build_card_menu(a), "Remove from “Space”")

    assert window.selected_wallpaper is None
    assert window.collections_label.text() == "Collections —"


def test_remove_preserves_scroll_position(
    qapp: QApplication,
    db: LibraryDatabase,
    tmp_path: Path,
    make_image,
) -> None:
    space = db.create_collection("Space")
    for index in range(30):
        wallpaper, _ = db.add_wallpaper(make_image(tmp_path / f"w{index:02}.png"))
        db.add_to_collection(wallpaper.id, space.id)
    window = WallpaperWindow(db)
    window.resize(850, 550)
    window.show()
    window.select_collection(space.id)
    qapp.processEvents()
    scroll_bar = window.scroll_area.verticalScrollBar()
    scroll_bar.setValue(scroll_bar.maximum() // 2)
    position = scroll_bar.value()

    trigger(window.build_card_menu(window.cards[-1].wallpaper), "Remove from “Space”")
    qapp.processEvents()

    assert scroll_bar.value() == position
    window.close()
    window.deleteLater()


# --------------------------------------------------
# Move
# --------------------------------------------------


def test_move_changes_only_source_and_target(window: WallpaperWindow, populated) -> None:
    db, space, nature = populated
    minimal = db.create_collection("Minimal")
    window.refresh_collections()
    window.select_collection(space.id)
    a = card_named(window, "a.png").wallpaper
    db.add_to_collection(a.id, minimal.id)

    trigger(submenu(window.build_card_menu(a), "Move to"), "Nature")

    assert card_names(window) == ["b.png"]
    assert {c.id for c in db.get_wallpaper_collections(a.id)} == {nature.id, minimal.id}
    assert window.count_label.text() == "Moved to “Nature”"
    assert a.path.is_file()


def test_move_menu_disabled_without_other_collections(
    qapp: QApplication,
    db: LibraryDatabase,
    tmp_path: Path,
    make_image,
) -> None:
    only = db.create_collection("Only")
    wallpaper, _ = db.add_wallpaper(make_image(tmp_path / "a.png"))
    db.add_to_collection(wallpaper.id, only.id)
    window = WallpaperWindow(db)
    window.select_collection(only.id)

    move = next(a for a in window.build_card_menu(wallpaper).actions() if a.text() == "Move to")

    assert not move.isEnabled()
    window.deleteLater()


# --------------------------------------------------
# Delete from library
# --------------------------------------------------


@pytest.fixture
def trash_dir(sandbox: Path, tmp_path: Path) -> Path:
    import os

    if os.stat(sandbox).st_dev != os.stat(tmp_path).st_dev:
        pytest.skip("sandbox and tmp_path are on different drives")

    return sandbox / ".local" / "share" / "Trash"


def test_delete_from_library_moves_file_to_trash(
    window: WallpaperWindow,
    populated,
    prompts,
    trash_dir: Path,
) -> None:
    db, space, _ = populated
    a = card_named(window, "a.png").wallpaper
    content = a.path.read_bytes()
    window.select_wallpaper(a)

    trigger(window.build_card_menu(a), "Delete from library…")

    assert prompts.confirmations == [("a.png", 1)]
    assert db.get_wallpaper(a.id) is None
    assert not a.path.exists()
    assert any(
        p.read_bytes() == content for p in (trash_dir / "files").glob("a.png*")
    )
    assert "a.png" not in card_names(window)
    assert window.selected_wallpaper is None
    assert window.count_label.text() == "Moved “a.png” to the Trash"
    assert db.get_collection(space.id) is not None


def test_delete_cancel_keeps_everything(window: WallpaperWindow, populated, prompts) -> None:
    db, _, _ = populated
    a = card_named(window, "a.png").wallpaper
    prompts.confirm = False

    trigger(window.build_card_menu(a), "Delete from library…")

    assert db.get_wallpaper(a.id) == a
    assert a.path.is_file()
    assert "a.png" in card_names(window)


def test_delete_failure_shows_error_and_keeps_card(
    window: WallpaperWindow,
    populated,
    prompts,
    monkeypatch,
) -> None:
    import src.window
    from src.wallpaper import DeletionError

    db, _, _ = populated
    a = card_named(window, "a.png").wallpaper

    def failing_delete(db, wallpaper_id):
        raise DeletionError("Could not move it to the Trash: Permission denied")

    monkeypatch.setattr(src.window, "delete_wallpaper_permanently", failing_delete)

    trigger(window.build_card_menu(a), "Delete from library…")

    assert prompts.errors == ["Could not move it to the Trash: Permission denied"]
    assert "a.png" in card_names(window)


def test_inconsistent_delete_reports_trash_location(
    window: WallpaperWindow,
    populated,
    prompts,
    monkeypatch,
) -> None:
    import src.window
    from src.wallpaper import InconsistentDeletionError

    db, _, _ = populated
    a = card_named(window, "a.png").wallpaper
    trash_location = Path("/trash/files/a.png-1234")

    def inconsistent_delete(db, wallpaper_id):
        a.path.unlink()  # the file really is gone from its folder
        raise InconsistentDeletionError(a.path, trash_location)

    monkeypatch.setattr(src.window, "delete_wallpaper_permanently", inconsistent_delete)

    trigger(window.build_card_menu(a), "Delete from library…")

    assert str(trash_location) in prompts.errors[0]
    assert str(a.path) in prompts.errors[0]
    assert "a.png" not in card_names(window)  # hidden as a missing file
    assert db.get_wallpaper(a.id) == a        # but its record is kept


# --------------------------------------------------
# Stale data
# --------------------------------------------------


def test_actions_on_vanished_wallpaper_recover(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    db, _, nature = populated
    a = card_named(window, "a.png").wallpaper
    menu = window.build_card_menu(a)
    db.delete_wallpaper(a.id)  # deleted behind the window's back

    trigger(submenu(menu, "Add to collection"), "Nature")

    assert prompts.warnings == [
        "This wallpaper or collection no longer exists. The view has been refreshed."
    ]
    assert "a.png" not in card_names(window)


def test_move_to_vanished_collection_recovers(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    db, space, nature = populated
    window.select_collection(space.id)
    a = card_named(window, "a.png").wallpaper
    menu = window.build_card_menu(a)
    db.delete_collection(nature.id)

    trigger(submenu(menu, "Move to"), "Nature")

    assert len(prompts.warnings) == 1
    assert {c.id for c in db.get_wallpaper_collections(a.id)} == {space.id}
    assert nature.id not in window.collection_buttons


# --------------------------------------------------
# Preview Collections line
# --------------------------------------------------


def test_preview_lists_collections(window: WallpaperWindow, populated) -> None:
    window.select_wallpaper(card_named(window, "a.png").wallpaper)
    assert window.collections_label.text() == "Collections  Space"

    window.select_wallpaper(card_named(window, "d.png").wallpaper)
    assert window.collections_label.text() == "Collections  —"


def test_preview_follows_collection_rename_and_delete(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    _, space, _ = populated
    window.select_wallpaper(card_named(window, "a.png").wallpaper)
    prompts.names = ["Cosmos"]

    trigger(window.build_collection_menu(space.id), "Rename…")
    assert window.collections_label.text() == "Collections  Cosmos"

    trigger(window.build_collection_menu(space.id), "Delete collection…")
    assert window.collections_label.text() == "Collections  —"


# --------------------------------------------------
# Favorites (Phase 3)
# --------------------------------------------------


def favorite(db: LibraryDatabase, window: WallpaperWindow, filename: str) -> Wallpaper:
    """Mark a wallpaper as favorite directly in the database."""

    return db.set_favorite(card_named(window, filename).wallpaper.id, True)


def badge_shown(card: WallpaperCard) -> bool:
    return not card.favorite_badge.isHidden()


def test_favorites_entry_fits_and_is_in_library_section(window: WallpaperWindow, qapp) -> None:
    from PySide6.QtWidgets import QStyle, QStyleOptionButton

    window.resize(1150, 720)
    window.show()
    qapp.processEvents()
    button = window.favorites_button
    option = QStyleOptionButton()
    button.initStyleOption(option)
    available = button.style().subElementRect(
        QStyle.SubElement.SE_PushButtonContents, option, button
    ).width()

    assert button.text() == "★  Favorites"
    assert button.fontMetrics().horizontalAdvance(button.text()) <= available
    window.close()


def test_favorites_view_filters_gallery(window: WallpaperWindow, populated) -> None:
    db, _, _ = populated
    favorite(db, window, "b.png")
    favorite(db, window, "d.png")

    window.favorites_button.click()

    assert card_names(window) == ["b.png", "d.png"]
    assert window.page_title.text() == "Favorites"
    assert window.count_label.text() == "2 wallpapers in your favorites"
    assert is_active(window.favorites_button)
    assert not is_active(window.all_button)


def test_empty_favorites_view(window: WallpaperWindow) -> None:
    window.select_favorites()

    assert card_names(window) == []
    assert window.count_label.text() == "0 wallpapers in your favorites"


def test_leaving_favorites_view(window: WallpaperWindow, populated) -> None:
    db, space, _ = populated
    favorite(db, window, "c.png")
    window.select_favorites()

    window.collection_buttons[space.id].click()
    assert not window.favorites_only
    assert card_names(window) == ["a.png", "b.png"]
    assert not is_active(window.favorites_button)

    window.all_button.click()
    assert card_names(window) == ["a.png", "b.png", "c.png", "d.png"]
    assert is_active(window.all_button)


def test_badge_reflects_favorite_state(
    qapp: QApplication,
    populated,
) -> None:
    db, _, _ = populated
    b = next(w for w in db.list_wallpapers() if w.filename == "b.png")
    db.set_favorite(b.id, True)

    window = WallpaperWindow(db)

    assert badge_shown(card_named(window, "b.png"))
    assert not badge_shown(card_named(window, "a.png"))
    window.deleteLater()


def test_add_to_favorites_from_menu(window: WallpaperWindow, populated) -> None:
    db, _, _ = populated
    a_card = card_named(window, "a.png")
    window.select_wallpaper(a_card.wallpaper)

    trigger(window.build_card_menu(a_card.wallpaper), "Add to favorites")

    assert db.get_wallpaper(a_card.wallpaper.id).is_favorite
    assert badge_shown(a_card)
    assert a_card.wallpaper.is_favorite  # the card's record was refreshed
    assert window.favorite_button.text() == "★  Favorite"
    assert window.count_label.text() == "Added to favorites"
    assert len(window.cards) == 4


def test_menu_offers_removal_for_favorites(window: WallpaperWindow, populated) -> None:
    db, _, _ = populated
    updated = favorite(db, window, "a.png")

    menu = window.build_card_menu(updated)

    assert "Remove from favorites" in action_texts(menu)
    assert "Add to favorites" not in action_texts(menu)


def test_menu_reads_current_state_not_stale_card(window: WallpaperWindow, populated) -> None:
    db, _, _ = populated
    stale = card_named(window, "a.png").wallpaper  # snapshot: not favorite
    db.set_favorite(stale.id, True)                # changed behind the card

    trigger(window.build_card_menu(stale), "Remove from favorites")

    assert not db.get_wallpaper(stale.id).is_favorite


def test_preview_button_toggles_favorite(window: WallpaperWindow, populated) -> None:
    db, _, _ = populated
    a_card = card_named(window, "a.png")
    assert not window.favorite_button.isEnabled()  # nothing selected yet

    window.select_wallpaper(a_card.wallpaper)
    assert window.favorite_button.isEnabled()
    assert window.favorite_button.text() == "☆  Add to favorites"

    window.favorite_button.click()
    assert db.get_wallpaper(a_card.wallpaper.id).is_favorite
    assert window.favorite_button.text() == "★  Favorite"
    assert window.favorite_button.property("favorite") is True
    assert badge_shown(a_card)

    window.favorite_button.click()
    assert not db.get_wallpaper(a_card.wallpaper.id).is_favorite
    assert window.favorite_button.text() == "☆  Add to favorites"
    assert not badge_shown(a_card)
    assert window.count_label.text() == "Removed from favorites"


def test_unfavorite_in_favorites_view_removes_only_that_card(
    window: WallpaperWindow,
    populated,
) -> None:
    db, _, _ = populated
    for name in ("a.png", "b.png", "c.png"):
        favorite(db, window, name)
    window.select_favorites()
    window.search_input.setText(".png")
    b_card = card_named(window, "b.png")
    window.select_wallpaper(b_card.wallpaper)

    trigger(window.build_card_menu(card_named(window, "a.png").wallpaper),
            "Remove from favorites")
    flush_deferred_deletes()

    assert card_names(window) == ["b.png", "c.png"]
    assert shiboken6.isValid(b_card)            # not rebuilt
    assert window.search_input.text() == ".png"
    assert window.selected_wallpaper.id == b_card.wallpaper.id
    assert window.count_label.text() == "Removed from favorites"


def test_unfavorite_selected_in_favorites_view_clears_preview(
    window: WallpaperWindow,
    populated,
) -> None:
    db, _, _ = populated
    favorite(db, window, "a.png")
    window.select_favorites()
    window.select_wallpaper(window.cards[0].wallpaper)

    window.favorite_button.click()

    assert card_names(window) == []
    assert window.selected_wallpaper is None
    assert not window.favorite_button.isEnabled()


def test_favorites_view_preserves_scroll_on_unfavorite(
    qapp: QApplication,
    db: LibraryDatabase,
    tmp_path: Path,
    make_image,
) -> None:
    for index in range(30):
        wallpaper, _ = db.add_wallpaper(make_image(tmp_path / f"w{index:02}.png"))
        db.set_favorite(wallpaper.id, True)
    window = WallpaperWindow(db)
    window.resize(850, 550)
    window.show()
    window.select_favorites()
    qapp.processEvents()
    scroll_bar = window.scroll_area.verticalScrollBar()
    scroll_bar.setValue(scroll_bar.maximum() // 2)
    position = scroll_bar.value()

    trigger(window.build_card_menu(window.cards[-1].wallpaper), "Remove from favorites")
    qapp.processEvents()

    assert scroll_bar.value() == position
    window.close()
    window.deleteLater()


def test_favorites_view_menu_has_no_collection_moves(
    window: WallpaperWindow,
    populated,
) -> None:
    db, _, _ = populated
    updated = favorite(db, window, "a.png")
    window.select_favorites()

    texts = action_texts(window.build_card_menu(updated))

    assert "Move to" not in texts
    assert not any(t.startswith("Remove from “") for t in texts)


def test_favorite_toggle_on_vanished_wallpaper_recovers(
    window: WallpaperWindow,
    populated,
    prompts,
) -> None:
    db, _, _ = populated
    a = card_named(window, "a.png").wallpaper
    menu = window.build_card_menu(a)
    db.delete_wallpaper(a.id)

    trigger(menu, "Add to favorites")

    assert len(prompts.warnings) == 1
    assert "a.png" not in card_names(window)


def test_favorite_survives_collection_changes(window: WallpaperWindow, populated) -> None:
    db, space, _ = populated
    window.select_collection(space.id)
    a = card_named(window, "a.png").wallpaper
    trigger(window.build_card_menu(a), "Add to favorites")

    trigger(window.build_card_menu(a), "Remove from “Space”")
    window.select_favorites()

    assert card_names(window) == ["a.png"]


# --------------------------------------------------
# Animated wallpapers and videos (Phase 4a)
# --------------------------------------------------

MEDIA_FIXTURES = Path(__file__).parent / "fixtures" / "media"


@pytest.fixture
def media_window(
    qapp: QApplication,
    db: LibraryDatabase,
    tmp_path: Path,
    make_image,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[WallpaperWindow]:
    """A library with one image, one GIF and one video."""

    import shutil

    db.add_wallpaper(make_image(tmp_path / "still.png"), "image")
    db.add_wallpaper(make_image(tmp_path / "loop.gif", frames=3), "animated")
    clip = tmp_path / "clip.mp4"
    shutil.copy(MEDIA_FIXTURES / "h264.mp4", clip)
    db.add_wallpaper(clip, "video")

    window = WallpaperWindow(db)
    yield window
    window.close()
    window.deleteLater()
    flush_deferred_deletes()


def menu_action(menu, text: str):
    return next(a for a in menu.actions() if a.text() == text)


def test_apply_button_follows_wallpaper_type(media_window: WallpaperWindow) -> None:
    window = media_window

    window.select_wallpaper(card_named(window, "loop.gif").wallpaper)
    assert not window.apply_button.isEnabled()
    assert "cannot be applied yet" in window.apply_button.toolTip()

    window.select_wallpaper(card_named(window, "clip.mp4").wallpaper)
    assert not window.apply_button.isEnabled()

    window.select_wallpaper(card_named(window, "still.png").wallpaper)
    assert window.apply_button.isEnabled()
    assert window.apply_button.toolTip() == ""

    window.clear_preview()
    assert window.apply_button.toolTip() == ""


def test_card_menu_disables_apply_for_gifs_and_videos(
    media_window: WallpaperWindow,
) -> None:
    for name, enabled in (("still.png", True), ("loop.gif", False), ("clip.mp4", False)):
        menu = media_window.build_card_menu(card_named(media_window, name).wallpaper)
        action = menu_action(menu, "Apply wallpaper")

        assert action.isEnabled() is enabled
        assert ("cannot be applied yet" in action.toolTip()) is not enabled


def test_apply_selected_never_applies_a_video(
    media_window: WallpaperWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.window as window_module

    calls = []
    monkeypatch.setattr(window_module, "apply_wallpaper", calls.append)
    monkeypatch.setattr(window_module, "generate_theme", calls.append)

    media_window.select_wallpaper(card_named(media_window, "clip.mp4").wallpaper)
    media_window.apply_selected()

    assert calls == []


def test_gif_preview_is_animated(media_window: WallpaperWindow) -> None:
    media_window.select_wallpaper(card_named(media_window, "loop.gif").wallpaper)

    movie = media_window.preview.movie
    assert movie is not None and movie.frameCount() == 3
    assert media_window.preview.currentWidget() is media_window.preview.movie_label
    assert media_window.resolution_label.text() == "Resolution  64 × 40"
    assert media_window.format_label.text() == "Format  GIF"


def test_gif_card_has_a_thumbnail(media_window: WallpaperWindow) -> None:
    card = card_named(media_window, "loop.gif")

    assert not card.thumbnail.pixmap().isNull()


def test_video_preview_plays_and_shows_details(
    media_window: WallpaperWindow, wait_until
) -> None:
    card = card_named(media_window, "clip.mp4")

    media_window.select_wallpaper(card.wallpaper)

    # Until the first frame, only what the file name says is known.
    assert media_window.resolution_label.text() == "Resolution —"
    assert media_window.format_label.text() == "Format  MP4"
    assert media_window.size_label.text().startswith("File size  0.0")

    assert wait_until(lambda: media_window.preview.is_playing_video)
    assert media_window.preview.currentWidget() is media_window.preview.video_widget
    assert media_window.resolution_label.text() == "Resolution  128 × 72"
    assert media_window.format_label.text() == "Format  MP4 · H264 · 0:02"


def test_video_is_never_decoded_as_an_image(
    qapp: QApplication,
    db: LibraryDatabase,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    import src.window as window_module

    clip = tmp_path / "clip.webm"
    shutil.copy(MEDIA_FIXTURES / "vp9.webm", clip)
    video, _ = db.add_wallpaper(clip, "video")

    thumbnails = []
    monkeypatch.setattr(window_module, "generate_thumbnail", thumbnails.append)
    pixmaps = []
    real_pixmap = window_module.QPixmap
    monkeypatch.setattr(
        window_module,
        "QPixmap",
        lambda *args: pixmaps.append(args) or real_pixmap(*args),
    )

    window = WallpaperWindow(db)
    window.select_wallpaper(video)

    assert thumbnails == []
    assert all(str(clip) not in map(str, args) for args in pixmaps)
    window.close()
    window.deleteLater()
    flush_deferred_deletes()


def test_favorites_and_collections_work_for_videos(
    media_window: WallpaperWindow, db: LibraryDatabase
) -> None:
    space = db.create_collection("Space")
    media_window.reload_gallery()
    video = card_named(media_window, "clip.mp4").wallpaper

    trigger(media_window.build_card_menu(video), "Add to favorites")
    media_window.add_wallpaper_to_collection(video, space.id)

    media_window.select_favorites()
    assert card_names(media_window) == ["clip.mp4"]
    media_window.select_collection(space.id)
    assert card_names(media_window) == ["clip.mp4"]


def test_search_finds_gifs_and_videos(media_window: WallpaperWindow) -> None:
    media_window.search_input.setText("clip")
    assert visible_names(media_window) == ["clip.mp4"]

    media_window.search_input.setText("loop")
    assert visible_names(media_window) == ["loop.gif"]


# --------------------------------------------------
# Video thumbnails in the gallery (Phase 4b)
# --------------------------------------------------


@pytest.fixture
def video_library(
    db: LibraryDatabase,
    tmp_path: Path,
    make_image,
    monkeypatch: pytest.MonkeyPatch,
) -> LibraryDatabase:
    """An image, a GIF, two playable videos and an AV1 video; private cache."""

    import shutil

    from src import wallpaper as wallpaper_module

    monkeypatch.setattr(wallpaper_module, "THUMBNAIL_DIR", tmp_path / "thumbnails")

    db.add_wallpaper(make_image(tmp_path / "still.png"), "image")
    db.add_wallpaper(make_image(tmp_path / "loop.gif", frames=3), "animated")
    for name in ("h264.mp4", "vp9.webm", "av1.mkv"):
        shutil.copy(MEDIA_FIXTURES / name, tmp_path / name)
        db.add_wallpaper(tmp_path / name, "video")

    return db


@pytest.fixture
def open_window(qapp: QApplication):
    windows: list[WallpaperWindow] = []

    def factory(db: LibraryDatabase) -> WallpaperWindow:
        window = WallpaperWindow(db)
        windows.append(window)
        return window

    yield factory

    for window in windows:
        window.close()
        window.deleteLater()
    flush_deferred_deletes()


def has_picture(card: WallpaperCard) -> bool:
    return not card.thumbnail.pixmap().isNull()


def test_gallery_opens_without_waiting_for_videos(
    video_library: LibraryDatabase, open_window
) -> None:
    window = open_window(video_library)

    for name in ("h264.mp4", "vp9.webm", "av1.mkv"):
        card = card_named(window, name)
        assert card.thumbnail.text() == "Loading preview…"
        assert not has_picture(card)

    # Images and GIFs keep their immediate thumbnails.
    assert has_picture(card_named(window, "still.png"))
    assert has_picture(card_named(window, "loop.gif"))


def test_video_thumbnails_arrive_in_the_cards(
    video_library: LibraryDatabase, open_window, wait_until
) -> None:
    window = open_window(video_library)
    playable = [card_named(window, n) for n in ("h264.mp4", "vp9.webm")]
    av1 = card_named(window, "av1.mkv")

    assert wait_until(
        lambda: all(has_picture(c) for c in playable)
        and av1.thumbnail.text() != "Loading preview…"
    )

    assert av1.thumbnail.text() == "Video cannot be previewed"
    assert "could be decoded" in av1.thumbnail.toolTip()
    assert "AV1" not in av1.thumbnail.toolTip()


def test_type_badges(video_library: LibraryDatabase, open_window) -> None:
    window = open_window(video_library)

    def badge(name: str) -> tuple[bool, str]:
        label = card_named(window, name).type_badge
        return label.isVisibleTo(card_named(window, name)), label.text()

    assert badge("still.png")[0] is False
    assert badge("loop.gif") == (True, "GIF")
    assert badge("h264.mp4") == (True, "▶ VIDEO")


def test_one_video_player_for_the_whole_gallery(
    video_library: LibraryDatabase, open_window, wait_until
) -> None:
    from PySide6.QtMultimedia import QMediaPlayer

    window = open_window(video_library)

    assert len(window.findChildren(QMediaPlayer)) == 1
    window.select_view(None, False)  # rebuilds every card
    window.reload_gallery()
    assert len(window.findChildren(QMediaPlayer)) == 1


def test_library_without_videos_never_loads_the_video_backend(
    window: WallpaperWindow,
) -> None:
    from PySide6.QtMultimedia import QMediaPlayer

    assert window.video_thumbnailer is None
    assert window.findChildren(QMediaPlayer) == []


def test_second_start_uses_cache_and_recorded_failures(
    video_library: LibraryDatabase, open_window, wait_until
) -> None:
    first = open_window(video_library)
    assert wait_until(
        lambda: first.video_thumbnailer is not None
        and not first.video_thumbnailer.busy
        and not first.video_thumbnailer.pending
    )

    second = open_window(video_library)

    # Everything is known: no decoding, no player at all.
    assert second.video_thumbnailer is None
    assert has_picture(card_named(second, "h264.mp4"))
    assert has_picture(card_named(second, "vp9.webm"))
    assert card_named(second, "av1.mkv").thumbnail.text() == "Video cannot be previewed"


def test_timeout_shows_unavailable_and_retries_next_start(
    video_library: LibraryDatabase,
    open_window,
    wait_until,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src import media

    monkeypatch.setattr(media, "VIDEO_THUMBNAIL_TIMEOUT_MS", 1)
    first = open_window(video_library)
    card = card_named(first, "h264.mp4")

    assert wait_until(lambda: card.thumbnail.text() == "Preview unavailable")
    assert "tried again" in card.thumbnail.toolTip()

    monkeypatch.setattr(media, "VIDEO_THUMBNAIL_TIMEOUT_MS", 3000)
    second = open_window(video_library)
    card = card_named(second, "h264.mp4")

    assert card.thumbnail.text() == "Loading preview…"
    assert wait_until(lambda: has_picture(card))


def test_rebuilding_the_gallery_drops_queued_requests(
    video_library: LibraryDatabase, open_window
) -> None:
    window = open_window(video_library)
    thumbnailer = window.video_thumbnailer
    assert thumbnailer is not None and len(thumbnailer.pending) == 2

    collection = video_library.create_collection("Empty")
    window.select_collection(collection.id)

    assert thumbnailer.pending == []


def test_closing_the_window_stops_thumbnailing(
    video_library: LibraryDatabase, open_window
) -> None:
    window = open_window(video_library)
    thumbnailer = window.video_thumbnailer

    window.close()

    assert not thumbnailer.busy
    assert thumbnailer.pending == []


def test_deleting_a_video_removes_its_cached_files(
    video_library: LibraryDatabase,
    open_window,
    wait_until,
    prompts,
) -> None:
    # The file goes to the sandbox Trash (HOME is redirected in conftest).
    from src.wallpaper import failure_marker_path, thumbnail_path_for

    window = open_window(video_library)
    assert wait_until(
        lambda: not window.video_thumbnailer.busy
        and not window.video_thumbnailer.pending
    )
    av1 = card_named(window, "av1.mkv").wallpaper
    assert failure_marker_path(av1.path).exists()

    window.delete_wallpaper_from_library(av1)

    assert not failure_marker_path(av1.path).exists()
    assert not thumbnail_path_for(av1.path).exists()


def test_type_badges_are_not_truncated(
    video_library: LibraryDatabase, open_window, wait_until
) -> None:
    window = open_window(video_library)
    window.show()
    QCoreApplication.processEvents()

    for name in ("loop.gif", "h264.mp4"):
        badge = card_named(window, name).type_badge
        # The style sheet (bold, padding) applies after the card is created;
        # the badge must still be wide enough for its text.
        assert badge.width() >= badge.sizeHint().width()
        assert badge.fontMetrics().horizontalAdvance(badge.text()) <= badge.contentsRect().width()


# --------------------------------------------------
# Animated preview in the window (Phase 4c)
# --------------------------------------------------


def all_players(window: WallpaperWindow):
    from PySide6.QtMultimedia import QMediaPlayer

    return window.findChildren(QMediaPlayer)


def no_player_active(window: WallpaperWindow) -> bool:
    from PySide6.QtMultimedia import QMediaPlayer

    return all(
        player.playbackState() == QMediaPlayer.PlaybackState.StoppedState
        and player.source().isEmpty()
        for player in all_players(window)
    )


@pytest.mark.parametrize("name", ["a.png", "b.jpg", "c.jpeg", "d.webp", "e.bmp"])
def test_still_image_preview_is_unchanged(
    qapp: QApplication, db: LibraryDatabase, tmp_path: Path, make_image, open_window, name
) -> None:
    db.add_wallpaper(make_image(tmp_path / name), "image")
    window = open_window(db)

    window.select_wallpaper(window.cards[0].wallpaper)

    assert not window.preview_image.pixmap().isNull()
    assert window.preview.currentWidget() is window.preview_image
    assert window.resolution_label.text() == "Resolution  64 × 40"
    assert window.format_label.text() == f"Format  {Path(name).suffix[1:].upper()}"
    assert window.apply_button.isEnabled()
    assert window.preview.player is None and window.preview.movie is None
    assert all_players(window) == []


def test_selecting_another_card_stops_the_video(
    video_library: LibraryDatabase, open_window, wait_until
) -> None:
    window = open_window(video_library)
    window.select_wallpaper(card_named(window, "h264.mp4").wallpaper)
    assert wait_until(lambda: window.preview.is_playing_video)
    player = window.preview.player

    window.select_wallpaper(card_named(window, "loop.gif").wallpaper)

    assert window.preview.player is None
    assert player.source().isEmpty()
    assert window.preview.movie is not None


def test_changing_view_stops_the_preview(
    video_library: LibraryDatabase, open_window, wait_until
) -> None:
    window = open_window(video_library)
    window.select_wallpaper(card_named(window, "vp9.webm").wallpaper)
    assert wait_until(lambda: window.preview.is_playing_video)

    window.select_favorites()

    assert window.preview.player is None
    assert window.preview_image.text() == "Select a wallpaper"


def test_closing_during_playback_leaves_no_active_player(
    video_library: LibraryDatabase, open_window, wait_until
) -> None:
    window = open_window(video_library)
    window.select_wallpaper(card_named(window, "h264.mp4").wallpaper)
    assert wait_until(lambda: window.preview.is_playing_video)
    assert window.video_thumbnailer is not None

    window.close()

    assert window.preview.player is None
    assert no_player_active(window)
    flush_deferred_deletes()
    # Only the (stopped, empty) thumbnail player is left.
    assert len(all_players(window)) == 1
    assert no_player_active(window)


def test_rapid_selection_in_the_window(
    video_library: LibraryDatabase, open_window, wait_until
) -> None:
    window = open_window(video_library)
    names = ["h264.mp4", "still.png", "av1.mkv", "loop.gif", "vp9.webm", "h264.mp4", "vp9.webm"]

    for name in names:
        window.select_wallpaper(card_named(window, name).wallpaper)

    assert wait_until(lambda: window.preview.is_playing_video)
    assert window.preview_name.text() == "vp9.webm"
    assert window.format_label.text() == "Format  WEBM · VP9 · 0:02"
    assert window.preview.current_path == card_named(window, "vp9.webm").wallpaper.path


def test_late_video_details_do_not_overwrite_a_newer_selection(
    video_library: LibraryDatabase, open_window
) -> None:
    from src.preview import VideoInfo

    window = open_window(video_library)
    old = card_named(window, "h264.mp4").wallpaper
    window.select_wallpaper(card_named(window, "still.png").wallpaper)

    window.on_preview_video_started(old.path, VideoInfo(1920, 1080, 5000, "H264"))

    assert window.resolution_label.text() == "Resolution  64 × 40"
    assert window.format_label.text() == "Format  PNG"


def test_definitive_preview_failure_updates_a_card_without_thumbnail(
    video_library: LibraryDatabase, open_window
) -> None:
    window = open_window(video_library)
    card = card_named(window, "av1.mkv")
    assert card.thumbnail.text() == "Loading preview…"

    window.on_preview_failed(card.wallpaper.path, "Reason.", True)

    assert card.thumbnail.text() == "Video cannot be previewed"
    assert card.thumbnail.toolTip() == "Reason."


def test_temporary_preview_failure_leaves_the_card_alone(
    video_library: LibraryDatabase, open_window
) -> None:
    window = open_window(video_library)
    card = card_named(window, "av1.mkv")

    window.on_preview_failed(card.wallpaper.path, "Reason.", False)

    assert card.thumbnail.text() == "Loading preview…"


def test_av1_preview_shows_a_generic_message(
    video_library: LibraryDatabase, open_window, wait_until
) -> None:
    window = open_window(video_library)
    window.select_wallpaper(card_named(window, "av1.mkv").wallpaper)

    assert wait_until(lambda: window.preview_image.text().startswith("Video cannot be previewed"))
    assert "AV1" not in window.preview_image.text()
    assert window.resolution_label.text() == "Resolution —"
    assert not window.apply_button.isEnabled()


def test_video_file_is_released_before_deletion(
    video_library: LibraryDatabase,
    open_window,
    wait_until,
    prompts,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import src.window as window_module

    window = open_window(video_library)
    clip = card_named(window, "h264.mp4").wallpaper
    window.select_wallpaper(clip)
    assert wait_until(lambda: window.preview.is_playing_video)
    player = window.preview.player
    seen = []
    real_delete = window_module.delete_wallpaper_permanently

    def checking_delete(db, wallpaper_id):
        seen.append((window.preview.player, player.source().isEmpty()))
        return real_delete(db, wallpaper_id)

    monkeypatch.setattr(window_module, "delete_wallpaper_permanently", checking_delete)

    window.delete_wallpaper_from_library(clip)

    assert seen == [(None, True)]
    assert "h264.mp4" not in card_names(window)


# --------------------------------------------------
# Add wallpaper
# --------------------------------------------------


@pytest.fixture
def adding(window: WallpaperWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The window, with a temporary library folder, cache and source folder."""

    from src import wallpaper as wallpaper_module

    window.library_dir = tmp_path / "Library"
    monkeypatch.setattr(wallpaper_module, "THUMBNAIL_DIR", tmp_path / "thumbnails")
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    return window, downloads


def test_add_button_is_in_the_header(window: WallpaperWindow) -> None:
    assert window.add_button.text() == "+  Add wallpaper"
    assert window.add_button.isEnabled()


def test_cancelling_the_file_dialog_changes_nothing(adding, prompts, populated) -> None:
    window, _ = adding
    db, _, _ = populated
    before = card_names(window)
    prompts.files_to_add = []

    window.add_button.click()

    assert prompts.file_dialogs == 1
    assert card_names(window) == before
    assert len(db.list_wallpapers()) == 4
    assert prompts.import_reports == []
    assert not window.library_dir.exists() or not any(window.library_dir.iterdir())


def test_adding_an_image_refreshes_the_gallery(adding, prompts, make_image) -> None:
    window, downloads = adding
    prompts.files_to_add = [make_image(downloads / "new.png", color=(201, 7, 99))]

    window.add_button.click()

    card = card_named(window, "new.png")
    assert not card.thumbnail.pixmap().isNull()
    assert window.count_label.text() == "Added 1 wallpaper"
    assert prompts.import_reports == []  # nothing to report
    assert (window.library_dir / "new.png").exists()


def test_adding_a_gif_and_a_video(adding, prompts, make_image, wait_until) -> None:
    import shutil

    window, downloads = adding
    prompts.files_to_add = [
        make_image(downloads / "loop.gif", frames=3),
        Path(shutil.copy(MEDIA_FIXTURES / "vp9.webm", downloads / "clip.webm")),
    ]

    window.add_button.click()

    gif, clip = card_named(window, "loop.gif"), card_named(window, "clip.webm")
    assert gif.type_badge.text() == "GIF"
    assert clip.type_badge.text() == "▶ VIDEO"
    assert wait_until(lambda: not clip.thumbnail.pixmap().isNull())
    window.select_wallpaper(clip.wallpaper)
    assert not window.apply_button.isEnabled()
    assert window.count_label.text() == "Added 2 wallpapers"


def test_adding_never_applies_a_wallpaper(
    adding, prompts, make_image, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.window as window_module

    calls = []
    monkeypatch.setattr(window_module, "apply_wallpaper", calls.append)
    monkeypatch.setattr(window_module, "generate_theme", calls.append)
    window, downloads = adding
    prompts.files_to_add = [make_image(downloads / "new.png", color=(201, 7, 99))]

    window.add_button.click()

    assert calls == []


def test_adding_keeps_search_selection_and_scroll(
    adding, prompts, make_image, populated, qapp
) -> None:
    window, downloads = adding
    db, _, _ = populated
    for i in range(12):
        db.add_wallpaper(make_image(downloads.parent / "more" / f"m{i:02}.png"))
    window.reload_gallery()
    window.resize(900, 600)
    window.show()
    qapp.processEvents()
    window.search_input.setText("m")
    selected = card_named(window, "m05.png").wallpaper
    window.select_wallpaper(selected)
    bar = window.scroll_area.verticalScrollBar()
    bar.setValue(bar.maximum())
    position = bar.value()
    assert position > 0
    prompts.files_to_add = [make_image(downloads / "m99.png", color=(5, 5, 5))]

    window.add_button.click()
    qapp.processEvents()

    assert window.search_input.text() == "m"
    assert "m99.png" in visible_names(window)
    assert window.selected_wallpaper.id == selected.id
    assert card_named(window, "m05.png").property("selected") is True
    assert bar.value() == position


def test_duplicate_of_an_existing_wallpaper_is_reported(
    adding, prompts, make_image
) -> None:
    window, downloads = adding
    # Same content as the library's a.png (same default color).
    prompts.files_to_add = [make_image(downloads / "copy-of-a.png")]

    window.add_button.click()

    (report,) = prompts.import_reports
    ((path, existing),) = report.duplicates
    assert (path.name, existing.filename) == ("copy-of-a.png", "a.png")
    assert window.count_label.text() == "Nothing added"


def test_duplicates_and_failures_are_reported(adding, prompts, make_image) -> None:
    import shutil

    window, downloads = adding
    good = make_image(downloads / "good.png", color=(17, 160, 3))
    twin = Path(shutil.copy(good, downloads / "twin.png"))
    broken = downloads / "broken.jpg"
    broken.write_bytes(b"nope")
    prompts.files_to_add = [good, twin, broken]

    window.add_button.click()

    (report,) = prompts.import_reports
    assert [w.filename for w in report.added] == ["good.png"]
    assert [p.name for p, _ in report.duplicates] == ["twin.png"]
    assert [p.name for p, _ in report.failed] == ["broken.jpg"]
    assert window.count_label.text() == "Added 1 wallpaper"


def test_nothing_added_is_said(adding, prompts) -> None:
    window, downloads = adding
    broken = downloads / "broken.jpg"
    broken.write_bytes(b"nope")
    prompts.files_to_add = [broken]

    window.add_button.click()

    assert window.count_label.text() == "Nothing added"
    assert len(prompts.import_reports) == 1


def test_adding_from_a_collection_joins_it(adding, prompts, make_image, populated) -> None:
    window, downloads = adding
    db, space, _ = populated
    window.select_collection(space.id)
    prompts.files_to_add = [make_image(downloads / "new.png", color=(201, 7, 99))]

    window.add_button.click()

    assert "new.png" in card_names(window)
    assert "new.png" in [w.filename for w in db.list_wallpapers(space.id)]


def test_adding_from_favorites_adds_no_favorite_and_no_collection(
    adding, prompts, make_image, populated
) -> None:
    window, downloads = adding
    db, space, nature = populated
    window.select_favorites()
    prompts.files_to_add = [make_image(downloads / "new.png", color=(201, 7, 99))]

    window.add_button.click()

    new = db.get_wallpaper_by_path(window.library_dir / "new.png")
    assert not new.is_favorite
    assert db.get_wallpaper_collections(new.id) == []
    assert card_names(window) == []  # still the Favorites view
    assert window.count_label.text() == "Added 1 wallpaper (see All wallpapers)"


def test_adding_keeps_existing_favorites_and_collections(
    adding, prompts, make_image, populated
) -> None:
    window, downloads = adding
    db, space, nature = populated
    a = card_named(window, "a.png").wallpaper
    db.set_favorite(a.id, True)
    before = {
        w.id: (w.is_favorite, sorted(c.id for c in db.get_wallpaper_collections(w.id)))
        for w in db.list_wallpapers()
    }
    prompts.files_to_add = [make_image(downloads / "new.png", color=(201, 7, 99))]

    window.add_button.click()

    after = {
        w.id: (w.is_favorite, sorted(c.id for c in db.get_wallpaper_collections(w.id)))
        for w in db.list_wallpapers()
        if w.id in before
    }
    assert after == before


def test_collection_deleted_before_import(adding, prompts, make_image, populated) -> None:
    window, downloads = adding
    db, space, _ = populated
    window.select_collection(space.id)
    db.delete_collection(space.id)
    source = make_image(downloads / "new.png", color=(201, 7, 99))
    prompts.files_to_add = [source]

    window.add_button.click()

    assert prompts.warnings == ["This collection no longer exists."]
    assert db.get_wallpaper_by_path(window.library_dir / "new.png") is None
    assert source.exists()


def test_wait_cursor_is_always_restored(
    adding, prompts, make_image, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.window as window_module

    window, downloads = adding
    prompts.files_to_add = [make_image(downloads / "new.png", color=(201, 7, 99))]

    def explode(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(window_module, "import_files", explode)

    with pytest.raises(RuntimeError):
        window.add_wallpapers()

    assert QApplication.overrideCursor() is None
