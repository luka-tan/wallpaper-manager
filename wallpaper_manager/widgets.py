"""Small widgets shared by the parts of the window."""

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QPushButton,
    QScrollArea,
    QStyle,
    QStyleOptionButton,
    QWidget,
)

from . import theme

# ElidedButton's note
NOTE_SIZE = 12
NOTE_GAP = 8
NOTE_MARGIN = 10


def restyle(widget: QWidget, name: str, value: bool) -> None:
    """Set a property the style sheet depends on."""

    if widget.property(name) != value:
        widget.setProperty(name, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def elide(widget: QWidget, text: str, width: int) -> str:
    """Return ``text`` shortened with "…" to fit ``width`` in widget's font.

    The widget must already be in the window, so that the stylesheet font is
    the one being measured.
    """

    widget.ensurePolished()

    return QFontMetrics(widget.font()).elidedText(
        text, Qt.TextElideMode.ElideRight, max(1, width)
    )


class ElidedLabel(QLabel):
    """A QLabel that shortens its text with "…" to fit its current width.

    ``text()`` returns the full text; it is also shown as a tooltip when it
    does not fit. Without this, a long collection name would force the whole
    window to grow wider.
    """

    def __init__(self, text: str = ""):
        super().__init__()
        self.setMinimumWidth(1)
        self._full_text = ""
        self.setText(text)

    def setText(self, text: str):
        self._full_text = text
        self._refresh()

    def text(self) -> str:
        return self._full_text

    def displayed_text(self) -> str:
        return super().text()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh()

    def _refresh(self):
        shown = elide(self, self._full_text, self.width())
        super().setText(shown)
        self.setToolTip("" if shown == self._full_text else self._full_text)


class ElidedButton(QPushButton):
    """A QPushButton that shortens its text with "…" to fit.

    Re-elides whenever its size or font changes, so the measurement always
    uses the final stylesheet font and the real padding. ``text()`` returns
    the full text.
    """

    def __init__(self, text: str = ""):
        super().__init__()
        self._full_text = ""
        self._note = ""
        self.note_color = QColor(theme.FALLBACK.text_secondary)
        self.setText(text)

    def setText(self, text: str):
        self._full_text = text
        self._refresh()

    def text(self) -> str:
        return self._full_text

    def displayed_text(self) -> str:
        return super().text()

    def available_text_width(self) -> int:
        """Width of the text area, excluding stylesheet padding."""

        option = QStyleOptionButton()
        self.initStyleOption(option)

        width = self.style().subElementRect(
            QStyle.SubElement.SE_PushButtonContents, option, self
        ).width()

        if not self.icon().isNull():
            width -= self.iconSize().width() + 4  # Qt's gap before the text

        if self._note:
            width -= self._note_width() + NOTE_GAP

        return width

    def set_note(self, note: str) -> None:
        """A small secondary text at the right end, such as a count."""

        self._note = note
        self._refresh()
        self.update()

    def note(self) -> str:
        return self._note

    def _note_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(NOTE_SIZE)
        return font

    def _note_width(self) -> int:
        return QFontMetrics(self._note_font()).horizontalAdvance(self._note)

    def paintEvent(self, event):
        super().paintEvent(event)

        if not self._note:
            return

        painter = QPainter(self)
        painter.setFont(self._note_font())
        painter.setPen(self.note_color)
        painter.drawText(
            self.rect().adjusted(0, 0, -NOTE_MARGIN, 0),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            self._note,
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh()

    def changeEvent(self, event):
        super().changeEvent(event)

        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._refresh()

    def _refresh(self):
        super().setText(
            elide(self, self._full_text, self.available_text_width())
        )


class PanelScrollArea(QScrollArea):
    """Vertical scrolling for a fixed-width side panel (sidebar, details).

    When the panel is tall enough, nothing changes: no scroll bar, same
    margins. When it is too short (Hyprland can impose a window size below
    the minimum), the content scrolls instead of being squeezed until its
    widgets overlap or lose their text. The scroll bar then takes its width
    from the right margin, so the content keeps its width (the media
    preview has a fixed width and must not be clipped).
    """

    def __init__(self, content: QWidget, margins: tuple[int, int, int, int]):
        super().__init__()
        self.setObjectName("PanelScroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setObjectName("PanelViewport")

        content.setObjectName("PanelContent")
        # An explicit minimum width replaces the content's minimum size hint
        # (the full text width of its buttons), so the content always takes
        # the viewport's width and long names are elided as before, instead
        # of making the content wider than the panel.
        content.setMinimumWidth(1)
        self._margins = margins
        content.layout().setContentsMargins(*margins)
        self.setWidget(content)

        self.verticalScrollBar().rangeChanged.connect(self._update_margins)

    def _update_margins(self, minimum: int, maximum: int):
        left, top, right, bottom = self._margins

        if maximum > minimum:
            right = max(0, right - self.verticalScrollBar().sizeHint().width())

        self.widget().layout().setContentsMargins(left, top, right, bottom)


class ClickableLabel(QLabel):
    """A label that wraps its text and works like a button."""

    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setWordWrap(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def mouseReleaseEvent(self, event):
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.clicked.emit()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(event)
