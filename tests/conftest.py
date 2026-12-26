import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import pytest

# Safety net: point HOME and XDG_DATA_HOME at a throwaway directory *before*
# any project module is imported. wallpaper_manager/config.py computes its default paths
# from these, so a test that accidentally relies on a default path can never
# touch the real wallpaper library or the real database.
_SANDBOX = Path(tempfile.mkdtemp(prefix="wallpaper-manager-tests-"))
os.environ["HOME"] = str(_SANDBOX)
os.environ["XDG_DATA_HOME"] = str(_SANDBOX / ".local" / "share")
# The user's config.toml (monitor, wallpaper folder) is never read.
os.environ["XDG_CONFIG_HOME"] = str(_SANDBOX / ".config")
# Qt's Trash code requires the data directory to exist (it always does in a
# real session); without it, QFile.moveToTrash() fails.
(_SANDBOX / ".local" / "share").mkdir(parents=True)

# GUI tests render off-screen: no window ever appears on the desktop.
# Forced (not setdefault) because Hyprland sessions often export "wayland".
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PIL import Image  # noqa: E402

from wallpaper_manager.database import LibraryDatabase  # noqa: E402


def pytest_unconfigure(config: pytest.Config) -> None:
    shutil.rmtree(_SANDBOX, ignore_errors=True)


@pytest.fixture(autouse=True)
def no_real_modal_dialogs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail fast instead of hanging if a test reaches a real modal dialog.

    Off-screen, nobody can click a dialog, so exec() would wait forever.
    Tests that need a dialog result patch exec() themselves.

    QMenu.exec cannot be guarded this way: PySide6 ignores class-level
    patches of it. Test menus through build_*_menu() and trigger() their
    actions; never call show_*_menu() without stubbing the menu.
    """

    from PySide6.QtWidgets import QDialog, QFileDialog, QInputDialog, QMessageBox

    def refuse(self, *args):
        raise AssertionError(f"real modal dialog opened: {type(self).__name__}")

    for cls in (QDialog, QInputDialog, QMessageBox):
        monkeypatch.setattr(cls, "exec", refuse)

    # Static helpers open native dialogs without going through exec().
    def refuse_static(*args, **kwargs):
        raise AssertionError("real file dialog or message box opened")

    for name in ("getOpenFileName", "getOpenFileNames", "getExistingDirectory"):
        monkeypatch.setattr(QFileDialog, name, refuse_static)
    for name in ("information", "warning", "critical", "question"):
        monkeypatch.setattr(QMessageBox, name, refuse_static)


@pytest.fixture(autouse=True)
def no_real_awww(monkeypatch: pytest.MonkeyPatch) -> None:
    """Act as if awww were not installed, whatever this machine has.

    Applying a still image stops awww when it is installed ("awww kill"):
    a test must never stop the real desktop's animated wallpaper. Tests of
    the awww path patch program_installed() and subprocess.run themselves.
    """

    from wallpaper_manager import wallpaper

    monkeypatch.setattr(wallpaper, "program_installed", lambda name: False)


@pytest.fixture(autouse=True)
def one_monitor_no_matugen(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests target one fixed monitor, and never run the real Matugen.

    With no monitor configured, the app asks Hyprland for every monitor;
    tests of that patch MONITOR back to None. Matugen would change the real
    desktop theme: tests of it patch matugen_installed() and subprocess.run.
    """

    from wallpaper_manager import matugen, video_wallpaper, wallpaper

    monkeypatch.setattr(wallpaper, "MONITOR", "eDP-1")
    monkeypatch.setattr(video_wallpaper, "MONITOR", "eDP-1")
    monkeypatch.setattr(matugen, "matugen_installed", lambda: False)


@pytest.fixture(autouse=True)
def mpv_runtime_dir(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point mpvpaper's control sockets and log at a throwaway directory.

    Applying any wallpaper stops the app's mpvpaper through its socket: a
    test must never reach the real session's socket. The directory is short
    on purpose (a Unix socket path is limited to about 100 bytes).
    """

    from wallpaper_manager import video_wallpaper

    directory = Path(tempfile.mkdtemp(prefix="wm-mpv-", dir="/tmp"))
    monkeypatch.setattr(video_wallpaper, "RUNTIME_DIR", directory)
    monkeypatch.setattr(video_wallpaper, "MPVPAPER_LOG_PATH", directory / "mpvpaper.log")
    # Players are found in /proc and stopped by signal: tests only ever see
    # an empty fake /proc (test_video_wallpaper.py adds fake processes), and
    # signals would only go to them.
    (directory / "proc").mkdir()
    monkeypatch.setattr(video_wallpaper, "PROC_DIR", directory / "proc")

    def refuse_signal(pid, sig):
        raise AssertionError(f"a test tried to signal process {pid}")

    monkeypatch.setattr(video_wallpaper, "send_signal", refuse_signal)
    # No Hyprland event socket: sound is refused unless a test provides one.
    monkeypatch.setattr(video_wallpaper, "hyprland_events_socket", lambda: None)
    yield directory
    shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Each test starts with no saved preferences (e.g. "Sound" unchecked)."""

    from wallpaper_manager import settings

    path = tmp_path / "settings.json"
    monkeypatch.setattr(settings, "SETTINGS_PATH", path)
    return path


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


type Waiter = Callable[..., bool]


@pytest.fixture
def wait_until(qapp) -> Waiter:
    """Run the Qt event loop until ``predicate()`` is true or time runs out."""

    from PySide6.QtCore import QEventLoop, QTimer

    def wait(predicate: Callable[[], bool], timeout_ms: int = 5000) -> bool:
        if predicate():
            return True

        loop = QEventLoop()
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(loop.quit)
        poll = QTimer()
        poll.timeout.connect(lambda: predicate() and loop.quit())
        deadline.start(timeout_ms)
        poll.start(5)
        loop.exec()
        poll.stop()
        deadline.stop()
        return predicate()

    return wait


@pytest.fixture
def videos_never_load(monkeypatch: pytest.MonkeyPatch) -> Callable[[], AbstractContextManager]:
    """Inside ``with videos_never_load():``, no video ever loads, so every
    time limit runs out.

    A short time limit alone is a race: without a GPU (a CI machine), the
    software decoder can deliver the first frame before a 1 ms timer fires.
    """

    from PySide6.QtMultimedia import QMediaPlayer

    @contextmanager
    def stalled() -> Iterator[None]:
        with monkeypatch.context() as patch:
            patch.setattr(QMediaPlayer, "setSource", lambda self, source: None)
            yield

    return stalled


@pytest.fixture
def sandbox() -> Path:
    return _SANDBOX


@pytest.fixture
def db(tmp_path: Path) -> Iterator[LibraryDatabase]:
    """A fresh, initialized database stored in a temporary directory."""

    database = LibraryDatabase(tmp_path / "library.db")
    database.init_schema()
    yield database
    database.close()


type ImageFactory = Callable[..., Path]


@pytest.fixture
def make_image() -> ImageFactory:
    """Return a function that writes a small real image file."""

    def factory(
        path: Path,
        color: tuple[int, int, int] = (40, 120, 200),
        frames: int = 1,
    ) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        images = [
            Image.new("RGB", (64, 40), (color[0], color[1], (color[2] + i) % 256))
            for i in range(frames)
        ]

        if frames > 1:
            images[0].save(path, save_all=True, append_images=images[1:])
        else:
            images[0].save(path)

        return path

    return factory
