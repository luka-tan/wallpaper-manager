import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QInputDialog,
    QLineEdit,
    QMessageBox,
)

from src import dialogs
from src.database import MAX_COLLECTION_NAME_LENGTH, Collection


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
