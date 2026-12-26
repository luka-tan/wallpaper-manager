from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QInputDialog,
    QLineEdit,
    QMessageBox,
)

from wallpaper_manager import dialogs
from wallpaper_manager.database import MAX_COLLECTION_NAME_LENGTH, Collection


@pytest.fixture(scope="module", autouse=True)
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (0, "The collection is empty."),
        (1, "Its 1 wallpaper will stay in your library and on disk."),
        (55, "Its 55 wallpapers will stay in your library and on disk."),
    ],
)
def test_delete_box_explains_wallpapers_are_kept(count: int, expected: str) -> None:
    box, _ = dialogs.build_delete_collection_box(None, "Space", count)

    assert box.text() == "Delete the collection “Space”?"
    assert box.informativeText() == expected


def test_delete_box_defaults_to_cancel() -> None:
    box, delete_button = dialogs.build_delete_collection_box(None, "Space", 2)

    cancel = box.button(QMessageBox.StandardButton.Cancel)
    assert box.defaultButton() is cancel
    assert box.escapeButton() is cancel
    assert delete_button.text() == "Delete collection"
    assert delete_button.objectName() == "DangerButton"


def test_closing_delete_box_does_not_confirm(monkeypatch: pytest.MonkeyPatch) -> None:
    # exec() returning without a click is what closing the window does.
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)

    assert dialogs.confirm_delete_collection(None, "Space", 2) is False


def test_name_dialog_limits_input_to_100_characters() -> None:
    dialog = dialogs.build_collection_name_dialog(None, "Rename collection", "Space")

    line_edit = dialog.findChild(QLineEdit)
    assert line_edit.maxLength() == MAX_COLLECTION_NAME_LENGTH == 100
    assert dialog.windowTitle() == "Rename collection"
    assert dialog.labelText() == "Collection name:"
    assert dialog.textValue() == "Space"

    line_edit.setText("x" * 150)  # typing or pasting more is cut off
    assert len(dialog.textValue()) == 100


@pytest.mark.parametrize(
    ("result", "expected"),
    [(QDialog.DialogCode.Accepted, "Cosmos"), (QDialog.DialogCode.Rejected, None)],
)
def test_ask_collection_name_returns_text_or_none(
    monkeypatch: pytest.MonkeyPatch,
    result: QDialog.DialogCode,
    expected: str | None,
) -> None:
    def fake_exec(dialog: QInputDialog) -> QDialog.DialogCode:
        dialog.setTextValue("Cosmos")
        return result

    monkeypatch.setattr(QInputDialog, "exec", fake_exec)

    assert dialogs.ask_collection_name(None, "New collection") == expected


# --------------------------------------------------
# Delete wallpaper confirmation
# --------------------------------------------------


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (0, "It will be removed from your library."),
        (1, "and from the 1 collection it belongs to."),
        (2, "and from the 2 collections it belongs to."),
    ],
)
def test_delete_wallpaper_box_text(count: int, expected: str) -> None:
    box, button = dialogs.build_delete_wallpaper_box(None, "satellites.png", count)

    assert box.text() == "Move “satellites.png” to the Trash?"
    assert expected in box.informativeText()
    assert "restore the file from the system Trash" in box.informativeText()
    assert button.text() == "Move to Trash"
    assert button.objectName() == "DangerButton"


def test_delete_wallpaper_box_defaults_to_cancel() -> None:
    box, _ = dialogs.build_delete_wallpaper_box(None, "a.png", 0)

    cancel = box.button(QMessageBox.StandardButton.Cancel)
    assert box.defaultButton() is cancel
    assert box.escapeButton() is cancel


def test_closing_delete_wallpaper_box_does_not_confirm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)

    assert dialogs.confirm_delete_wallpaper(None, "a.png", 1) is False


# --------------------------------------------------
# Collection picker
# --------------------------------------------------


def make_collections() -> list[Collection]:
    return [
        Collection(id=1, name="Minimal", created_at=""),
        Collection(id=2, name="Nature", created_at=""),
        Collection(id=3, name="Space", created_at=""),
    ]


def test_picker_shows_current_memberships() -> None:
    dialog = dialogs.CollectionPickerDialog(None, "a.png", make_collections(), {2, 3})

    states = {
        dialog.list.item(row).text(): dialog.list.item(row).checkState()
        for row in range(dialog.list.count())
    }
    assert states == {
        "Minimal": Qt.CheckState.Unchecked,
        "Nature": Qt.CheckState.Checked,
        "Space": Qt.CheckState.Checked,
    }
    assert dialog.selected_ids() == {2, 3}


def test_picker_returns_new_ticks() -> None:
    dialog = dialogs.CollectionPickerDialog(None, "a.png", make_collections(), {3})

    dialog.list.item(0).setCheckState(Qt.CheckState.Checked)
    dialog.list.item(2).setCheckState(Qt.CheckState.Unchecked)

    assert dialog.selected_ids() == {1}


def test_picker_without_collections() -> None:
    dialog = dialogs.CollectionPickerDialog(None, "a.png", [], set())

    assert dialog.selected_ids() == set()
    assert dialog.list.isHidden()


@pytest.mark.parametrize(
    ("result", "expected"),
    [(QDialog.DialogCode.Accepted, {1}), (QDialog.DialogCode.Rejected, None)],
)
def test_choose_collections_result(
    monkeypatch: pytest.MonkeyPatch,
    result: QDialog.DialogCode,
    expected: set[int] | None,
) -> None:
    monkeypatch.setattr(
        dialogs.CollectionPickerDialog, "exec", lambda self: result
    )

    assert dialogs.choose_collections(None, "a.png", make_collections(), {1}) == expected


# --------------------------------------------------
# Add wallpaper
# --------------------------------------------------


def test_file_filters_come_from_the_configuration() -> None:
    from wallpaper_manager.config import (
        ANIMATABLE_IMAGE_FORMATS,
        ANIMATED_FORMATS,
        SUPPORTED_FORMATS,
        VIDEO_FORMATS,
    )

    filters = dialogs.wallpaper_file_filters()

    assert [f.split(" (")[0] for f in filters] == [
        "Wallpapers", "Images", "Animated images", "Videos", "All files",
    ]
    every = SUPPORTED_FORMATS | ANIMATED_FORMATS | VIDEO_FORMATS
    for extension in every:
        assert f"*{extension} " in filters[0] + " "
        assert f"*{extension.upper()}" in filters[0]

    def patterns(text: str) -> set[str]:
        return set(text.split("(")[1].rstrip(")").split())

    def expected(extensions) -> set[str]:
        return {f"*{e}" for e in extensions} | {f"*{e.upper()}" for e in extensions}

    assert patterns(filters[0]) == expected(every)
    assert patterns(filters[1]) == expected(SUPPORTED_FORMATS)
    # WebP may be still or animated: offered under both.
    assert patterns(filters[2]) == expected(ANIMATED_FORMATS | ANIMATABLE_IMAGE_FORMATS)
    assert "*.webp" in patterns(filters[1]) and "*.WEBP" in patterns(filters[2])
    assert patterns(filters[3]) == expected(VIDEO_FORMATS)
    assert filters[4] == "All files (*)"


def test_choose_wallpaper_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from PySide6.QtWidgets import QFileDialog

    calls = []

    def fake(parent, title, directory, filters, selected):
        calls.append((title, directory, filters.split(";;"), selected))
        return [str(tmp_path / "a.png"), str(tmp_path / "b.mp4")], selected

    monkeypatch.setattr(QFileDialog, "getOpenFileNames", fake)

    assert dialogs.choose_wallpaper_files(None) == [tmp_path / "a.png", tmp_path / "b.mp4"]
    ((title, directory, filters, selected),) = calls
    assert title == "Add wallpapers"
    assert directory.endswith("Pictures")
    assert filters == dialogs.wallpaper_file_filters()
    assert selected == filters[0]


def test_cancelled_file_dialog_gives_no_files(monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QFileDialog

    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *args: ([], ""))

    assert dialogs.choose_wallpaper_files(None) == []


def test_import_summary_text(tmp_path: Path) -> None:
    from wallpaper_manager.database import Wallpaper
    from wallpaper_manager.importer import ImportReport

    existing = Wallpaper(1, tmp_path / "a.png", "a.png", "image", "2026-11-24")
    report = ImportReport(
        added=[existing],
        duplicates=[(tmp_path / "copy.png", existing)],
        failed=[(tmp_path / "notes.txt", "unsupported format (.txt)")],
    )

    assert dialogs.describe_import(report) == (
        "1 added.\n"
        "\n"
        "Already in the library (1):\n"
        "  • copy.png — same as a.png\n"
        "\n"
        "Not added (1):\n"
        "  • notes.txt — unsupported format (.txt)"
    )


def test_guard_refuses_real_file_dialogs() -> None:
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    with pytest.raises(AssertionError, match="real file dialog"):
        QFileDialog.getOpenFileNames(None, "x")
    with pytest.raises(AssertionError, match="real file dialog"):
        QMessageBox.information(None, "x", "y")
