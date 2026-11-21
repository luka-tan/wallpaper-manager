import sys

from PySide6.QtWidgets import QApplication

from .window import WallpaperWindow


def main():
    app = QApplication(sys.argv)

    window = WallpaperWindow()
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()