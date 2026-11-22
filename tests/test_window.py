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


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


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
