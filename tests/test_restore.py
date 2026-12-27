"""Restoring the last wallpaper at login ("wallpaper-manager --restore").

No real program runs: apply_wallpaper and hyprctl are faked.
"""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from wallpaper_manager import main as main_module
from wallpaper_manager import restore as restore_module
from wallpaper_manager import settings
from wallpaper_manager.restore import hyprpaper_ready, restore
from wallpaper_manager.window import WallpaperWindow

from tests.test_window import card_named, record_applies


@pytest.fixture(autouse=True)
def keep_root_logging():
    """--restore reconfigures logging (a log file): undo it after each test."""

    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture
def applied(monkeypatch: pytest.MonkeyPatch) -> list:
    calls = []
    monkeypatch.setattr(
        restore_module,
        "apply_wallpaper",
        lambda path, *, sound: calls.append((path, sound)),
    )
    return calls


@pytest.fixture
def hyprpaper(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Answers of "is hyprpaper ready?", in order (then: ready)."""

    answers: list[bool] = []
    monkeypatch.setattr(
        restore_module, "hyprpaper_ready", lambda: answers.pop(0) if answers else True
    )
    monkeypatch.setattr(restore_module, "POLL_INTERVAL", 0.01)
    return answers


# --------------------------------------------------
# Remembering what was applied
# --------------------------------------------------


def test_remembered_wallpaper_reads_back(tmp_path: Path) -> None:
    settings.remember_wallpaper(tmp_path / "clip.mp4", True)

    assert settings.last_wallpaper() == (tmp_path / "clip.mp4", True)


@pytest.mark.parametrize(
    "saved",
    [None, "clip.mp4", {"sound": True}, {"path": ""}, {"path": 3}, {"path": "a.png", "sound": "yes"}],
)
def test_bad_saved_wallpaper_is_ignored(isolated_settings: Path, saved) -> None:
    isolated_settings.write_text(json.dumps({"last_wallpaper": saved}))

    assert settings.last_wallpaper() is None


def test_remembering_keeps_other_settings(isolated_settings: Path, tmp_path: Path) -> None:
    settings.set_value(settings.VIDEO_SOUND, True)

    settings.remember_wallpaper(tmp_path / "a.png", False)

    assert settings.get_bool(settings.VIDEO_SOUND) is True


@pytest.fixture
def media_window_for_restore(qapp, db, tmp_path: Path, make_image):
    import shutil

    from tests.test_window import MEDIA_FIXTURES, flush_deferred_deletes

    db.add_wallpaper(make_image(tmp_path / "still.png"), "image")
    clip = tmp_path / "clip.mp4"
    shutil.copy(MEDIA_FIXTURES / "h264.mp4", clip)
    db.add_wallpaper(clip, "video")

    window = WallpaperWindow(db)
    yield window
    window.close()
    window.deleteLater()
    flush_deferred_deletes()


def test_apply_remembers_the_wallpaper_and_its_sound(
    media_window_for_restore: WallpaperWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = media_window_for_restore
    record_applies(monkeypatch)

    window.select_wallpaper(card_named(window, "clip.mp4").wallpaper)
    window.details.sound_check.setChecked(True)
    window.apply_selected()
    assert settings.last_wallpaper() == (card_named(window, "clip.mp4").wallpaper.path, True)

    # Only a video has sound, whatever the checkbox says.
    window.select_wallpaper(card_named(window, "still.png").wallpaper)
    window.apply_selected()
    assert settings.last_wallpaper() == (card_named(window, "still.png").wallpaper.path, False)


def test_failed_apply_is_not_remembered(
    media_window_for_restore: WallpaperWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    import wallpaper_manager.window as window_module

    def fail(path, *, sound):
        raise RuntimeError("hyprpaper is not running")

    monkeypatch.setattr(window_module, "apply_wallpaper", fail)
    monkeypatch.setattr(window_module.QMessageBox, "critical", lambda *args: None)

    window = media_window_for_restore
    window.select_wallpaper(card_named(window, "still.png").wallpaper)
    window.apply_selected()

    assert settings.last_wallpaper() is None


def test_theme_failure_still_remembers(
    media_window_for_restore: WallpaperWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    import wallpaper_manager.window as window_module

    record_applies(monkeypatch)

    def fail(path):
        raise RuntimeError("Matugen failed")

    monkeypatch.setattr(window_module, "generate_theme", fail)
    monkeypatch.setattr(window_module.QMessageBox, "warning", lambda *args: None)

    window = media_window_for_restore
    window.select_wallpaper(card_named(window, "still.png").wallpaper)
    window.apply_selected()

    assert settings.last_wallpaper() is not None  # the wallpaper itself is applied


# --------------------------------------------------
# Restoring
# --------------------------------------------------


def test_nothing_saved_nothing_restored(applied: list, hyprpaper: list) -> None:
    assert restore() == 0
    assert applied == []


def test_last_wallpaper_is_restored_with_its_sound(
    tmp_path: Path, applied: list, hyprpaper: list
) -> None:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"video")
    settings.remember_wallpaper(clip, True)

    assert restore() == 0
    assert applied == [(clip, True)]


def test_missing_wallpaper_is_reported_and_skipped(
    tmp_path: Path, applied: list, hyprpaper: list, caplog: pytest.LogCaptureFixture
) -> None:
    settings.remember_wallpaper(tmp_path / "deleted.png", False)

    assert restore() == 1
    assert applied == []
    assert "The last wallpaper is gone" in caplog.text


def test_restore_waits_for_hyprpaper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hyprpaper: list
) -> None:
    image = tmp_path / "a.png"
    image.write_bytes(b"png")
    settings.remember_wallpaper(image, False)
    hyprpaper.extend([False, False, False])

    order = []
    monkeypatch.setattr(
        restore_module, "apply_wallpaper",
        lambda path, *, sound: order.append(("apply", len(hyprpaper))),
    )

    assert restore() == 0
    # Applied only once hyprpaper answered: started after it, a video or an
    # animation shows above hyprpaper's wallpaper.
    assert order == [("apply", 0)]


def test_restore_goes_on_when_hyprpaper_never_answers(
    tmp_path: Path, applied: list, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    image = tmp_path / "a.png"
    image.write_bytes(b"png")
    settings.remember_wallpaper(image, False)
    monkeypatch.setattr(restore_module, "hyprpaper_ready", lambda: False)
    monkeypatch.setattr(restore_module, "HYPRPAPER_WAIT", 0.05)
    monkeypatch.setattr(restore_module, "POLL_INTERVAL", 0.01)

    assert restore() == 0
    assert applied == [(image, False)]
    assert "hyprpaper did not answer" in caplog.text


def test_restore_failure_is_reported(
    tmp_path: Path, hyprpaper: list, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"video")
    settings.remember_wallpaper(clip, False)

    def fail(path, *, sound):
        raise RuntimeError("mpvpaper could not play this video.")

    monkeypatch.setattr(restore_module, "apply_wallpaper", fail)

    assert restore() == 1
    assert "Could not restore" in caplog.text and "could not play" in caplog.text


@pytest.mark.parametrize(
    "result, ready",
    [
        (subprocess.CompletedProcess([], 0, "eDP-1: /walls/a.png\n", ""), True),
        (subprocess.CompletedProcess([], 0, "", ""), True),  # running, nothing shown yet
        (subprocess.CompletedProcess([], 1, "Error: can't send: failed to connect to hyprpaper", ""), False),
        (subprocess.CompletedProcess([], 0, "error: invalid hyprpaper request", ""), False),
        (FileNotFoundError("hyprctl"), False),
    ],
)
def test_hyprpaper_readiness(monkeypatch: pytest.MonkeyPatch, result, ready: bool) -> None:
    def fake_run(command, **kwargs):
        assert command == ["hyprctl", "hyprpaper", "listactive"]
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(restore_module.subprocess, "run", fake_run)

    assert hyprpaper_ready() is ready


# --------------------------------------------------
# The command line
# --------------------------------------------------


def test_restore_option_opens_no_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = tmp_path / "restore.log"
    monkeypatch.setattr(main_module, "RESTORE_LOG_PATH", log)
    monkeypatch.setattr(main_module, "QApplication", pytest.fail)
    monkeypatch.setattr(main_module, "open_library", pytest.fail)

    def fake_restore():
        logging.getLogger("wallpaper_manager.restore").info("Restored /walls/a.png")
        return 0

    monkeypatch.setattr(main_module, "restore", fake_restore)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main(["--restore"])

    assert exit_info.value.code == 0
    for handler in logging.getLogger().handlers:
        handler.flush()
    assert "Restored /walls/a.png" in log.read_text()


def test_restore_exit_status_is_kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(main_module, "RESTORE_LOG_PATH", tmp_path / "restore.log")
    monkeypatch.setattr(main_module, "restore", lambda: 1)

    with pytest.raises(SystemExit) as exit_info:
        main_module.main(["--restore"])

    assert exit_info.value.code == 1


def test_qt_options_are_left_to_qt() -> None:
    args, qt_args = main_module.parse_args(["-platform", "offscreen"])

    assert args.restore is False
    assert qt_args == ["-platform", "offscreen"]


def test_help_describes_restore() -> None:
    # A real run (no window: --help exits first), in the test sandbox.
    result = subprocess.run(
        [sys.executable, "-m", "wallpaper_manager", "--help"],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=Path(__file__).parent.parent,
        env=os.environ.copy(),
    )

    assert result.returncode == 0
    assert "--restore" in result.stdout
    assert "Hyprland starts" in result.stdout
