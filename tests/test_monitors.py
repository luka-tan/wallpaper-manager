"""Every monitor by default, or the one in the config; Matugen optional.

No real program runs: subprocess.run is faked.
"""

import json
import subprocess
from pathlib import Path

import pytest

from wallpaper_manager import matugen as matugen_module
from wallpaper_manager import video_wallpaper
from wallpaper_manager import wallpaper as wallpaper_module
from wallpaper_manager.matugen import generate_theme
from wallpaper_manager.wallpaper import apply_wallpaper, target_monitors

TWO_MONITORS = json.dumps([{"name": "eDP-1", "id": 0}, {"name": "HDMI-A-1", "id": 1}])


class FakeHyprctl:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.monitors = subprocess.CompletedProcess([], 0, TWO_MONITORS, "")

    def run(self, command, **kwargs):
        self.calls.append(command)
        if command == ["hyprctl", "monitors", "-j"]:
            return self.monitors
        if command[:3] == ["hyprctl", "hyprpaper", "wallpaper"]:
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(f"unexpected command: {command}")


@pytest.fixture
def hyprctl(monkeypatch: pytest.MonkeyPatch) -> FakeHyprctl:
    fake = FakeHyprctl()
    monkeypatch.setattr(wallpaper_module.subprocess, "run", fake.run)
    return fake


@pytest.fixture
def every_monitor(monkeypatch: pytest.MonkeyPatch) -> None:
    """No monitor in the config (conftest pins one for the other tests)."""

    monkeypatch.setattr(wallpaper_module, "MONITOR", None)
    monkeypatch.setattr(video_wallpaper, "MONITOR", None)


# --------------------------------------------------
# Still images: one hyprpaper request per monitor
# --------------------------------------------------


def test_still_image_goes_to_every_monitor(
    tmp_path: Path, make_image, hyprctl: FakeHyprctl, every_monitor
) -> None:
    path = make_image(tmp_path / "moon.png").resolve()

    apply_wallpaper(path)

    # hyprpaper ignores an empty monitor name: no "all monitors" request.
    assert hyprctl.calls == [
        ["hyprctl", "monitors", "-j"],
        ["hyprctl", "hyprpaper", "wallpaper", f"eDP-1, {path}, cover"],
        ["hyprctl", "hyprpaper", "wallpaper", f"HDMI-A-1, {path}, cover"],
    ]


def test_configured_monitor_only(tmp_path: Path, make_image, hyprctl: FakeHyprctl) -> None:
    path = make_image(tmp_path / "moon.png").resolve()

    apply_wallpaper(path)  # conftest: monitor = "eDP-1"

    assert hyprctl.calls == [["hyprctl", "hyprpaper", "wallpaper", f"eDP-1, {path}, cover"]]


@pytest.mark.parametrize(
    "answer, message",
    [
        (subprocess.CompletedProcess([], 1, "", "Couldn't connect to Hyprland"), "Could not list the monitors"),
        (subprocess.CompletedProcess([], 0, "not json", ""), "Could not read the monitor list"),
        (subprocess.CompletedProcess([], 0, '[{"id": 0}]', ""), "Could not read the monitor list"),
        (subprocess.CompletedProcess([], 0, "[]", ""), "no monitor"),
    ],
)
def test_monitor_list_problems_are_reported(
    tmp_path: Path, make_image, hyprctl: FakeHyprctl, every_monitor, answer, message: str
) -> None:
    hyprctl.monitors = answer

    with pytest.raises(RuntimeError, match=message):
        apply_wallpaper(make_image(tmp_path / "moon.png"))

    assert hyprctl.calls == [["hyprctl", "monitors", "-j"]]  # nothing applied


def test_target_monitors(hyprctl: FakeHyprctl, every_monitor) -> None:
    assert target_monitors() == ["eDP-1", "HDMI-A-1"]


# --------------------------------------------------
# Animations and videos: the tools' own "every monitor"
# --------------------------------------------------


def test_animation_goes_to_every_monitor(
    tmp_path: Path, make_image, monkeypatch: pytest.MonkeyPatch, every_monitor
) -> None:
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(wallpaper_module.subprocess, "run", fake_run)
    monkeypatch.setattr(wallpaper_module, "program_installed", lambda name: True)
    monkeypatch.setattr(wallpaper_module, "start_awww_daemon", lambda: None)
    path = make_image(tmp_path / "loop.gif", frames=3).resolve()

    apply_wallpaper(path)

    # No --outputs: awww shows it on every monitor.
    assert calls[0] == ["awww", "img", "--resize", "crop", str(path)]


def test_video_goes_to_every_monitor(tmp_path: Path, every_monitor) -> None:
    command = video_wallpaper.mpvpaper_command(tmp_path / "clip.mp4", sound=False)

    assert command[-2:] == ["ALL", str(tmp_path / "clip.mp4")]


def test_video_on_the_configured_monitor(tmp_path: Path) -> None:
    command = video_wallpaper.mpvpaper_command(tmp_path / "clip.mp4", sound=False)

    assert command[-2] == "eDP-1"


# --------------------------------------------------
# Matugen is optional
# --------------------------------------------------


def test_no_theme_without_matugen(tmp_path: Path, make_image, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(matugen_module.subprocess, "run", pytest.fail)  # nothing runs

    assert generate_theme(make_image(tmp_path / "moon.png")) is None  # conftest: not installed


def test_theme_with_matugen(tmp_path: Path, make_image, monkeypatch: pytest.MonkeyPatch) -> None:
    commands = []
    monkeypatch.setattr(matugen_module, "matugen_installed", lambda: True)
    monkeypatch.setattr(
        matugen_module.subprocess,
        "run",
        lambda command, **kwargs: commands.append(command) or subprocess.CompletedProcess(command, 0, "", ""),
    )

    assert generate_theme(make_image(tmp_path / "moon.png")) is not None
    assert commands[0][:2] == ["matugen", "image"]
