"""The bar under the gallery: keyboard reminders and short messages."""

from PySide6.QtWidgets import QFrame, QLabel, QWidget

from .widgets import ElidedLabel

HEIGHT = 34
MARGIN = 24
EDGE = 10  # beside the panel, when it covers the bar
GAP = 20

HINTS = ("← → Browse", "Enter Apply", "Space Preview", "F Favorite", "/ Search")
CLOSE_HINT = "Esc Close panel"


class StatusBar(QFrame):
    """Reminders on the left, a message on the right.

    The message comes first: the reminders it leaves no room for are hidden.
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("StatusBar")
        self.setFixedHeight(HEIGHT)

        self.hints = [QLabel(text, self) for text in (*HINTS, CLOSE_HINT)]
        self.message_label = ElidedLabel()
        self.message_label.setParent(self)
        self.message_label.setObjectName("StatusMessage")

        self._panel_open = False
        self._covered = 0

        for label in self.hints:
            label.setObjectName("Subtitle")

    def message(self) -> str:
        return self.message_label.text()

    def set_message(self, text: str) -> None:
        self.message_label.setText(text)
        self._arrange()

    def set_panel(self, is_open: bool, covered: int) -> None:
        """Whether the details are open, and how much of the bar they cover."""

        self._panel_open = is_open
        self._covered = covered
        self._arrange()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        left = MARGIN
        right = self.width() - (self._covered + EDGE if self._covered else MARGIN)

        if self.message():
            self.message_label.ensurePolished()
            text = self.message_label.fontMetrics().horizontalAdvance(self.message())
            width = max(0, min(text + 2, right - left))
            self.message_label.setGeometry(right - width, 0, width, HEIGHT)
            right -= width + GAP

        self.message_label.setVisible(bool(self.message()))
        fits = True

        for label in self.hints:
            wanted = self._panel_open or label.text() != CLOSE_HINT
            label.ensurePolished()
            width = label.sizeHint().width()
            fits = fits and left + width <= right
            label.setVisible(wanted and fits)

            if wanted and fits:
                label.setGeometry(left, 0, width, HEIGHT)
                left += width + GAP
