"""Modal prompts used by the main window.

Every prompt goes through a small function in this module. This keeps the
window code readable, and lets GUI tests replace the functions: a real modal
dialog would block the test run. Dialogs are built by separate ``build_*``
functions so their content can be tested without showing them.
"""

from collections.abc import Iterable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .config import (
    ANIMATABLE_IMAGE_FORMATS,
    ANIMATED_FORMATS,
    SUPPORTED_FORMATS,
    VIDEO_FORMATS,
)
from .database import MAX_COLLECTION_NAME_LENGTH, Collection
from .importer import ImportReport


# --------------------------------------------------
# Collection names
# --------------------------------------------------


def build_collection_name_dialog(
    parent: QWidget | None,
    title: str,
    initial: str = "",
) -> QInputDialog:
    dialog = QInputDialog(parent)
    dialog.setInputMode(QInputDialog.InputMode.TextInput)
    dialog.setWindowTitle(title)
    dialog.setLabelText("Collection name:")

    # Typing is limited in the field; the database still validates.
    line_edit = dialog.findChild(QLineEdit)
    line_edit.setMaxLength(MAX_COLLECTION_NAME_LENGTH)
    dialog.setTextValue(initial)

    return dialog


def ask_collection_name(
    parent: QWidget | None,
    title: str,
    initial: str = "",
) -> str | None:
    """Ask for a collection name. Returns None if the user cancels."""

    dialog = build_collection_name_dialog(parent, title, initial)

    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None

    return dialog.textValue()


# --------------------------------------------------
# Confirmations
# --------------------------------------------------


def _confirmation_box(
    parent: QWidget | None,
    title: str,
    text: str,
    details: str,
    action: str,
) -> tuple[QMessageBox, QPushButton]:
    """A warning box with a red action button; Cancel is the default.

    Cancel is both the default and the Escape button, so pressing Enter or
    Escape never performs the action.
    """

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(title)
    box.setText(text)
    box.setInformativeText(details)

    # The object name must be set before the button joins the box: the
    # stylesheet is applied when it is added and is not re-evaluated later.
    action_button = QPushButton(action)
    action_button.setObjectName("DangerButton")
    box.addButton(action_button, QMessageBox.ButtonRole.DestructiveRole)

    cancel_button = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel_button)
    box.setEscapeButton(cancel_button)

    return box, action_button


def _confirmed(box: QMessageBox, action_button: QPushButton) -> bool:
    box.exec()
    return box.clickedButton() is action_button


def build_delete_collection_box(
    parent: QWidget | None,
    name: str,
    wallpaper_count: int,
) -> tuple[QMessageBox, QPushButton]:
    if wallpaper_count == 0:
        details = "The collection is empty."
    else:
        noun = "wallpaper" if wallpaper_count == 1 else "wallpapers"
        details = (
            f"Its {wallpaper_count} {noun} will stay in your library "
            "and on disk."
        )

    return _confirmation_box(
        parent,
        "Delete collection",
        f"Delete the collection “{name}”?",
        details,
        "Delete collection",
    )


def confirm_delete_collection(
    parent: QWidget | None,
    name: str,
    wallpaper_count: int,
) -> bool:
    return _confirmed(*build_delete_collection_box(parent, name, wallpaper_count))


def build_delete_wallpaper_box(
    parent: QWidget | None,
    filename: str,
    collection_count: int,
) -> tuple[QMessageBox, QPushButton]:
    if collection_count == 0:
        removed_from = "It will be removed from your library."
    else:
        noun = "collection" if collection_count == 1 else "collections"
        removed_from = (
            f"It will be removed from your library and from the "
            f"{collection_count} {noun} it belongs to."
        )

    return _confirmation_box(
        parent,
        "Delete from library",
        f"Move “{filename}” to the Trash?",
        f"{removed_from}\nYou can restore the file from the system Trash.",
        "Move to Trash",
    )


def confirm_delete_wallpaper(
    parent: QWidget | None,
    filename: str,
    collection_count: int,
) -> bool:
    return _confirmed(
        *build_delete_wallpaper_box(parent, filename, collection_count)
    )


# --------------------------------------------------
# Collection membership
# --------------------------------------------------


class CollectionPickerDialog(QDialog):
    """A checklist of all collections, pre-ticked with current memberships."""

    def __init__(
        self,
        parent: QWidget | None,
        filename: str,
        collections: Iterable[Collection],
        selected_ids: Iterable[int],
    ):
        super().__init__(parent)
        self.setWindowTitle("Collections")
        self.setMinimumWidth(320)

        selected = set(selected_ids)

        label = QLabel(f"Collections for “{filename}”:")
        label.setWordWrap(True)

        self.list = QListWidget()
        self.list.setObjectName("CollectionPicker")

        for collection in collections:
            item = QListWidgetItem(collection.name)
            item.setData(Qt.ItemDataRole.UserRole, collection.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if collection.id in selected
                else Qt.CheckState.Unchecked
            )
            self.list.addItem(item)

        if self.list.count() == 0:
            label.setText("There are no collections yet.")
            self.list.hide()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(label)
        layout.addWidget(self.list)
        layout.addWidget(buttons)

    def selected_ids(self) -> set[int]:
        return {
            item.data(Qt.ItemDataRole.UserRole)
            for item in (self.list.item(row) for row in range(self.list.count()))
            if item.checkState() == Qt.CheckState.Checked
        }


def choose_collections(
    parent: QWidget | None,
    filename: str,
    collections: Iterable[Collection],
    selected_ids: Iterable[int],
) -> set[int] | None:
    """Show the checklist. Returns the ticked IDs, or None if cancelled."""

    dialog = CollectionPickerDialog(parent, filename, collections, selected_ids)

    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None

    return dialog.selected_ids()


# --------------------------------------------------
# Adding wallpapers
# --------------------------------------------------


def _patterns(extensions: Iterable[str]) -> str:
    # Lower and upper case: depending on the dialog (Qt's own or the desktop
    # portal), matching may be case-sensitive.
    ordered = sorted(extensions)
    return " ".join(
        [f"*{ext}" for ext in ordered] + [f"*{ext.upper()}" for ext in ordered]
    )


def wallpaper_file_filters() -> list[str]:
    """File dialog filters, built from the formats in config.py."""

    every = [*sorted(SUPPORTED_FORMATS), *sorted(ANIMATED_FORMATS), *sorted(VIDEO_FORMATS)]

    return [
        f"Wallpapers ({_patterns(every)})",
        f"Images ({_patterns(SUPPORTED_FORMATS)})",
        f"Animated images ({_patterns(ANIMATED_FORMATS | ANIMATABLE_IMAGE_FORMATS)})",
        f"Videos ({_patterns(VIDEO_FORMATS)})",
        "All files (*)",
    ]


def choose_wallpaper_files(parent: QWidget | None) -> list[Path]:
    """Ask for files to add. Returns an empty list if cancelled."""

    filters = wallpaper_file_filters()
    names, _ = QFileDialog.getOpenFileNames(
        parent,
        "Add wallpapers",
        str(Path.home() / "Pictures"),
        ";;".join(filters),
        filters[0],
    )
    return [Path(name) for name in names]


def describe_import(report: ImportReport) -> str:
    """The text of the import summary (shown when something was skipped)."""

    lines = [f"{len(report.added)} added."]

    if report.duplicates:
        lines += ["", f"Already in the library ({len(report.duplicates)}):"]
        lines += [
            f"  • {path.name} — same as {existing.filename}"
            for path, existing in report.duplicates
        ]

    if report.failed:
        lines += ["", f"Not added ({len(report.failed)}):"]
        lines += [f"  • {path.name} — {reason}" for path, reason in report.failed]

    return "\n".join(lines)


def show_import_report(parent: QWidget | None, report: ImportReport) -> None:
    QMessageBox.information(parent, "Add wallpapers", describe_import(report))


# --------------------------------------------------
# Messages
# --------------------------------------------------


def show_warning(parent: QWidget | None, title: str, message: str) -> None:
    QMessageBox.warning(parent, title, message)


def show_error(parent: QWidget | None, title: str, message: str) -> None:
    QMessageBox.critical(parent, title, message)
