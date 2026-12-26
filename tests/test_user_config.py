"""The optional config file (~/.config/wallpaper-manager/config.toml)."""

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from wallpaper_manager import user_config


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    return path


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# --------------------------------------------------
# Reading the file
# --------------------------------------------------


def test_missing_file_is_normal(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    assert user_config.load(tmp_path / "config.toml") == {}
    assert caplog.text == ""


def test_settings_are_read(tmp_path: Path) -> None:
    path = write(tmp_path / "config.toml", 'monitor = "DP-2"\nwallpaper_dir = "~/Walls"\n')

    assert user_config.load(path) == {"monitor": "DP-2", "wallpaper_dir": "~/Walls"}


def test_broken_file_is_reported_and_ignored(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = write(tmp_path / "config.toml", 'monitor = "DP-2\n')

    with caplog.at_level(logging.WARNING):
        assert user_config.load(path) == {}

    assert f"Ignoring {path}" in caplog.text


def test_unknown_setting_is_reported(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = write(tmp_path / "config.toml", 'monitr = "DP-2"\n')

    with caplog.at_level(logging.WARNING):
        user_config.load(path)

    assert "Unknown setting 'monitr'" in caplog.text


# --------------------------------------------------
# Monitor
# --------------------------------------------------


@pytest.mark.parametrize(
    "config, monitor",
    [({}, None), ({"monitor": ""}, None), ({"monitor": "  "}, None), ({"monitor": " eDP-1 "}, "eDP-1")],
)
def test_monitor(config: dict, monitor: str | None) -> None:
    assert user_config.monitor(config) == monitor


def test_monitor_must_be_text(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert user_config.monitor({"monitor": 1}) is None

    assert "must be a text value" in caplog.text


# --------------------------------------------------
# Wallpaper folder
# --------------------------------------------------


def test_configured_folder_wins(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(home))
    (home / "Pictures" / "Wallpapers").mkdir(parents=True)

    folder = user_config.wallpaper_dir({"wallpaper_dir": "~/Walls"}, home, tmp_path)

    assert folder == home / "Walls"


@pytest.mark.parametrize("value", ["Walls", 3])
def test_bad_configured_folder_falls_back(
    home: Path, tmp_path: Path, value, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        folder = user_config.wallpaper_dir({"wallpaper_dir": value}, home, tmp_path)

    assert folder == home / "Pictures" / "Wallpapers"
    assert "must be an absolute path" in caplog.text


def test_existing_library_folder_is_kept(home: Path, tmp_path: Path) -> None:
    # Libraries made before the setting existed live in ~/Pictures/Wallpapers,
    # even on desktops whose pictures folder is elsewhere (e.g. ~/Images).
    (home / "Pictures" / "Wallpapers").mkdir(parents=True)
    write(tmp_path / "user-dirs.dirs", 'XDG_PICTURES_DIR="$HOME/Images"\n')

    assert user_config.wallpaper_dir({}, home, tmp_path) == home / "Pictures" / "Wallpapers"


def test_new_library_goes_to_the_desktop_pictures_folder(home: Path, tmp_path: Path) -> None:
    write(
        tmp_path / "user-dirs.dirs",
        '# written by xdg-user-dirs-update\nXDG_DESKTOP_DIR="$HOME/Bureau"\n'
        'XDG_PICTURES_DIR="$HOME/Images"\n',
    )

    assert user_config.wallpaper_dir({}, home, tmp_path) == home / "Images" / "Wallpapers"


@pytest.mark.parametrize(
    "content, expected",
    [
        (None, "Pictures"),  # no user-dirs.dirs
        ('XDG_MUSIC_DIR="$HOME/Music"\n', "Pictures"),
        ('XDG_PICTURES_DIR="$HOME/"\n', "Pictures"),  # disabled: home itself
        ('XDG_PICTURES_DIR="/data/photos"\n', "/data/photos"),
    ],
)
def test_pictures_folder(home: Path, tmp_path: Path, content: str | None, expected: str) -> None:
    if content is not None:
        write(tmp_path / "user-dirs.dirs", content)

    assert user_config.pictures_dir(home, tmp_path) == home / expected


def test_relative_xdg_values_are_ignored(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative/config")

    assert user_config.xdg_dir("XDG_CONFIG_HOME", tmp_path) == tmp_path


# --------------------------------------------------
# What the app ends up using
# --------------------------------------------------


def test_app_uses_the_config_file(home: Path) -> None:
    write(
        home / ".config" / "wallpaper-manager" / "config.toml",
        'monitor = "HDMI-A-1"\nwallpaper_dir = "~/Walls"\n',
    )
    env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}

    # A fresh interpreter: wallpaper_manager.config reads the file when it is imported.
    result = subprocess.run(
        [sys.executable, "-c", "from wallpaper_manager import config; print(config.MONITOR, config.WALLPAPER_DIR)"],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=Path(__file__).parent.parent,
        env=env,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["HDMI-A-1", str(home / "Walls")]


def test_app_defaults_without_a_config_file(home: Path) -> None:
    env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}

    result = subprocess.run(
        [sys.executable, "-c", "from wallpaper_manager import config; print(config.MONITOR, config.WALLPAPER_DIR)"],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=Path(__file__).parent.parent,
        env=env,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["None", str(home / "Pictures" / "Wallpapers")]
