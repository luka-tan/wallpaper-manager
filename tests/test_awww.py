"""Applying animations with awww (Phase 5a), and their Matugen theme.

No real program runs: subprocess.run is replaced by FakeDesktop, which
answers like awww, awww-daemon and hyprctl would.
"""

import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from src import matugen as matugen_module
from src import wallpaper as wallpaper_module
from src.matugen import generate_theme, theme_source
from src.wallpaper import MissingProgramError, apply_wallpaper

FIXTURES = Path(__file__).parent / "fixtures" / "media"

AWWW = ("awww", "awww-daemon")


class FakeDesktop:
    """Records commands and answers like the real programs."""

    def __init__(self) -> None:
        self.installed: set[str] = set(AWWW)
        self.daemon_running = False
        self.daemon_starts = True
        self.image_error = ""
        self.hyprctl_error = ""
        self.calls: list[list[str]] = []
        self.options: list[dict] = []

    def run(self, command, **kwargs):
        self.calls.append(command)
        self.options.append(kwargs)

        def answer(code: int, stderr: str = ""):
            return subprocess.CompletedProcess(command, code, "", stderr)

        match command:
            case ["awww", "query"]:
                if self.daemon_running:
                    return answer(0)
                return answer(1, "Socket file not found")
            case ["setsid", "-f", "awww-daemon", *_]:
                self.daemon_running = self.daemon_starts
                return answer(0)
            case ["awww", "img", *_]:
                return answer(1 if self.image_error else 0, self.image_error)
            case ["awww", "kill"]:
                was_running, self.daemon_running = self.daemon_running, False
                return answer(0 if was_running else 1)
            case ["hyprctl", "hyprpaper", "wallpaper", _]:
                return answer(1 if self.hyprctl_error else 0, self.hyprctl_error)

        raise AssertionError(f"unexpected command: {command}")


@pytest.fixture
def desktop(monkeypatch: pytest.MonkeyPatch) -> FakeDesktop:
    fake = FakeDesktop()
    monkeypatch.setattr(wallpaper_module.subprocess, "run", fake.run)
    monkeypatch.setattr(
        wallpaper_module, "program_installed", lambda name: name in fake.installed
    )
    # A daemon that never answers must not slow the suite down.
    monkeypatch.setattr(wallpaper_module, "AWWW_DAEMON_TIMEOUT", 0.3)
    return fake


def make_animation(path: Path, colors=((200, 0, 0), (0, 200, 0), (0, 0, 200))) -> Path:
    frames = [Image.new("RGB", (64, 40), color) for color in colors]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=40, loop=0)
    return path


def awww_img(path: Path) -> list[str]:
    return ["awww", "img", "--outputs", "eDP-1", "--resize", "crop", str(path.resolve())]


def hyprpaper(path: Path) -> list[str]:
    return ["hyprctl", "hyprpaper", "wallpaper", f"eDP-1, {path.resolve()}, cover"]


QUERY = ["awww", "query"]
START = ["setsid", "-f", "awww-daemon", "--quiet"]
KILL = ["awww", "kill"]


# --------------------------------------------------
# Animations go to awww
# --------------------------------------------------


@pytest.mark.parametrize("name", ["loop.gif", "LOOP.GIF", "anim.webp", "ANIM.WEBP"])
def test_animation_is_applied_with_awww(
    tmp_path: Path, desktop: FakeDesktop, name: str
) -> None:
    desktop.daemon_running = True
    path = make_animation(tmp_path / name)

    assert apply_wallpaper(path) is True

    assert desktop.calls == [QUERY, awww_img(path)]


def test_daemon_is_started_when_not_running(
    tmp_path: Path, desktop: FakeDesktop
) -> None:
    path = make_animation(tmp_path / "loop.gif")

    apply_wallpaper(path)

    assert desktop.calls == [QUERY, START, QUERY, awww_img(path)]

    # The daemon outlives the app: its output is not captured (it would
    # inherit the pipe and run() would never return).
    start_options = desktop.options[1]
    assert start_options["stdout"] is subprocess.DEVNULL
    assert start_options["stderr"] is subprocess.DEVNULL
    assert "capture_output" not in start_options


def test_daemon_that_never_starts_is_reported(
    tmp_path: Path, desktop: FakeDesktop
) -> None:
    desktop.daemon_starts = False
    path = make_animation(tmp_path / "loop.gif")

    with pytest.raises(RuntimeError, match="awww-daemon did not start"):
        apply_wallpaper(path)

    assert awww_img(path) not in desktop.calls


@pytest.mark.parametrize("missing", AWWW)
def test_missing_awww_is_reported_without_running_anything(
    tmp_path: Path, desktop: FakeDesktop, missing: str
) -> None:
    desktop.installed.discard(missing)
    path = make_animation(tmp_path / "loop.gif")

    with pytest.raises(MissingProgramError, match="Install the awww package"):
        apply_wallpaper(path)

    assert desktop.calls == []


def test_awww_error_is_reported(tmp_path: Path, desktop: FakeDesktop) -> None:
    desktop.daemon_running = True
    desktop.image_error = "Error: failed to decode image\n"
    path = make_animation(tmp_path / "loop.gif")

    with pytest.raises(RuntimeError, match="^Error: failed to decode image$"):
        apply_wallpaper(path)


@pytest.mark.parametrize("name", ["h264.mp4", "vp9.webm"])
def test_videos_are_still_refused(tmp_path: Path, desktop: FakeDesktop, name: str) -> None:
    desktop.daemon_running = True
    path = Path(shutil.copy(FIXTURES / name, tmp_path / name))

    with pytest.raises(ValueError, match="Videos cannot be applied yet"):
        apply_wallpaper(path)

    assert desktop.calls == []


# --------------------------------------------------
# Back to a still image: hyprpaper, then awww stops
# --------------------------------------------------


@pytest.mark.parametrize("name", ["moon.png", "still.webp"])
def test_still_image_stops_awww_after_hyprpaper(
    tmp_path: Path, desktop: FakeDesktop, make_image, name: str
) -> None:
    desktop.daemon_running = True
    path = make_image(tmp_path / name)

    apply_wallpaper(path)

    # hyprpaper first, so the screen never shows an older wallpaper.
    assert desktop.calls == [hyprpaper(path), KILL]
    assert not desktop.daemon_running


def test_still_image_without_awww_only_uses_hyprpaper(
    tmp_path: Path, desktop: FakeDesktop, make_image
) -> None:
    desktop.installed.clear()
    path = make_image(tmp_path / "moon.png")

    apply_wallpaper(path)

    assert desktop.calls == [hyprpaper(path)]


def test_still_image_when_awww_is_not_running(
    tmp_path: Path, desktop: FakeDesktop, make_image
) -> None:
    path = make_image(tmp_path / "moon.png")

    assert apply_wallpaper(path) is True  # "awww kill" failing is harmless

    assert desktop.calls == [hyprpaper(path), KILL]


def test_hyprpaper_failure_keeps_the_animation(
    tmp_path: Path, desktop: FakeDesktop, make_image
) -> None:
    desktop.daemon_running = True
    desktop.hyprctl_error = "hyprpaper is not running"
    path = make_image(tmp_path / "moon.png")

    with pytest.raises(RuntimeError, match="hyprpaper is not running"):
        apply_wallpaper(path)

    assert desktop.calls == [hyprpaper(path)]
    assert desktop.daemon_running


def test_tests_never_see_the_real_awww_by_default() -> None:
    # conftest.no_real_awww: whatever this machine has installed.
    assert wallpaper_module.program_installed("awww") is False


# --------------------------------------------------
# Matugen reads the first frame of an animation
# --------------------------------------------------


@pytest.fixture
def frame_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "data" / "animated-wallpaper-frame.png"
    monkeypatch.setattr(matugen_module, "ANIMATION_FRAME_PATH", path)
    return path


@pytest.mark.parametrize("name", ["loop.gif", "anim.webp", "ANIM.WEBP"])
def test_theme_source_of_an_animation_is_its_first_frame(
    tmp_path: Path, frame_path: Path, name: str
) -> None:
    path = make_animation(tmp_path / name)

    assert theme_source(path) == frame_path

    with Image.open(frame_path) as frame:
        assert frame.format == "PNG"
        assert getattr(frame, "is_animated", False) is False
        red, green, blue = frame.convert("RGB").getpixel((5, 5))
        assert red > 150 and green < 60 and blue < 60


@pytest.mark.parametrize("name", ["moon.png", "still.webp", "single.gif"])
def test_theme_source_of_a_still_image_is_the_image(
    tmp_path: Path, frame_path: Path, make_image, name: str
) -> None:
    path = make_image(tmp_path / name)

    assert theme_source(path) == path
    assert not frame_path.exists()


def test_theme_source_of_an_unreadable_file_is_the_file(
    tmp_path: Path, frame_path: Path
) -> None:
    path = tmp_path / "broken.gif"
    path.write_bytes(b"not an image at all")

    assert theme_source(path) == path


def test_matugen_receives_the_first_frame(
    tmp_path: Path, frame_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(matugen_module.subprocess, "run", fake_run)

    assert generate_theme(make_animation(tmp_path / "loop.gif")) is True

    assert commands == [[
        "matugen", "image", str(frame_path),
        "--mode", "dark", "--source-color-index", "0", "--quiet",
    ]]
