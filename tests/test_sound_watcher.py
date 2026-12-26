"""The sound watcher: pause a video with sound while a window is active.

Hyprland's event socket is faked by FakeHyprland (a real Unix socket that
sends the event lines a test asks for), and the player by FakeMpv.
"""

import fcntl
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from wallpaper_manager import sound_watcher
from wallpaper_manager.sound_watcher import active_from_event, watch, window_is_active
from tests.fake_mpv import FakeMpv


class FakeHyprland:
    """Accepts the watcher's connection and sends it event lines."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen()
        self.connection: socket.socket | None = None
        self.connected = threading.Event()
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self) -> None:
        self.connection, _ = self.server.accept()
        self.connected.set()

    def send(self, data: str) -> None:
        assert self.connected.wait(2), "the watcher never connected"
        self.connection.sendall(data.encode())

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
        self.server.close()


def wait_for(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


@pytest.fixture
def player(mpv_runtime_dir: Path):
    fake = FakeMpv(mpv_runtime_dir / "mpv.sock", "/videos/clip.mp4")
    yield fake
    fake.stop()


@pytest.fixture
def hyprland(mpv_runtime_dir: Path):
    fake = FakeHyprland(mpv_runtime_dir / "socket2.sock")
    yield fake
    fake.close()


def start_watching(player: FakeMpv, hyprland: FakeHyprland, active: bool) -> threading.Thread:
    thread = threading.Thread(
        target=watch,
        args=(player.path, hyprland.path, active),
        kwargs={"check_interval": 0.1},
        daemon=True,
    )
    thread.start()
    return thread


# --------------------------------------------------
# Reading Hyprland
# --------------------------------------------------


@pytest.mark.parametrize(
    "line, active",
    [
        ("activewindowv2>>55d1e2a0b3c0", True),
        ("activewindowv2>>", False),  # empty workspace: no focused window
        ("activewindowv2>>,", False),
        ("activewindow>>kitty,~/Projects", None),  # the v1 event is ignored
        ("workspace>>2", None),
        ("openwindow>>55d1,2,kitty,title", None),
    ],
)
def test_active_window_events(line: str, active: bool | None) -> None:
    assert active_from_event(line) is active


@pytest.mark.parametrize(
    "answer, active",
    [
        (subprocess.CompletedProcess([], 0, '{"address": "0x55d1e2a0b3c0"}', ""), True),
        (subprocess.CompletedProcess([], 0, "{}", ""), False),
        (subprocess.CompletedProcess([], 1, "not json", ""), True),  # unsure: no sound
        (FileNotFoundError("hyprctl"), True),
    ],
)
def test_window_is_active_at_start(
    monkeypatch: pytest.MonkeyPatch, answer, active: bool
) -> None:
    def fake_run(command, **kwargs):
        assert command == ["hyprctl", "activewindow", "-j"]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(sound_watcher.subprocess, "run", fake_run)

    assert window_is_active() is active


def test_events_socket_comes_from_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "abc_123")

    assert sound_watcher.hyprland_events_socket() == Path(
        "/run/user/1000/hypr/abc_123/.socket2.sock"
    )

    monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE")
    assert sound_watcher.hyprland_events_socket() is None


# --------------------------------------------------
# Pausing the player
# --------------------------------------------------


def test_video_pauses_while_a_window_is_active(
    player: FakeMpv, hyprland: FakeHyprland
) -> None:
    thread = start_watching(player, hyprland, active=True)

    # Applied from the app's window, which has the focus: paused at once.
    assert wait_for(lambda: player.paused is True)

    hyprland.send("activewindowv2>>\n")  # an empty workspace
    assert wait_for(lambda: player.paused is False)

    hyprland.send("activewindow>>kitty,shell\nactivewindowv2>>55d1e2a0b3c0\n")
    assert wait_for(lambda: player.paused is True)

    player.exit()  # the video is stopped or replaced: the watcher ends
    thread.join(timeout=2)
    assert not thread.is_alive()


def test_events_split_across_reads(player: FakeMpv, hyprland: FakeHyprland) -> None:
    start_watching(player, hyprland, active=True)
    assert wait_for(lambda: player.paused is True)

    hyprland.send("activewindo")
    hyprland.send("wv2>>\nworkspace>>3\n")

    assert wait_for(lambda: player.paused is False)


def test_unchanged_state_sends_nothing(player: FakeMpv, hyprland: FakeHyprland) -> None:
    start_watching(player, hyprland, active=False)
    assert wait_for(lambda: player.commands == [["set_property", "pause", False]])

    hyprland.send("activewindowv2>>\n")  # still no window
    time.sleep(0.2)

    assert [c for c in player.commands if c[0] == "set_property"] == [
        ["set_property", "pause", False]
    ]


def test_watcher_ends_with_hyprland(player: FakeMpv, hyprland: FakeHyprland) -> None:
    thread = start_watching(player, hyprland, active=True)
    assert wait_for(lambda: hyprland.connected.is_set())

    hyprland.close()

    thread.join(timeout=2)
    assert not thread.is_alive()


def test_no_player_no_watching(mpv_runtime_dir: Path, hyprland: FakeHyprland) -> None:
    watch(mpv_runtime_dir / "gone.sock", hyprland.path, active=True, check_interval=0.1)

    assert not hyprland.connected.is_set()


# --------------------------------------------------
# Running it
# --------------------------------------------------


def test_second_watcher_for_the_same_player_exits(
    player: FakeMpv, monkeypatch: pytest.MonkeyPatch, mpv_runtime_dir: Path
) -> None:
    monkeypatch.setattr(
        sound_watcher, "hyprland_events_socket", lambda: mpv_runtime_dir / "socket2.sock"
    )
    monkeypatch.setattr(sound_watcher, "watch", pytest.fail)  # must not get there
    lock = player.path.with_name(player.path.name + ".watcher.lock")

    with open(lock, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the first watcher

        assert sound_watcher.main(["sound_watcher.py", str(player.path)]) == 0


def run_script(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    script = Path(sound_watcher.__file__)
    return subprocess.run(
        [sys.executable, "-I", str(script), *args],
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
        cwd="/",  # standalone: no import from the app's package
    )


def test_script_runs_standalone(mpv_runtime_dir: Path) -> None:
    env = {key: value for key, value in os.environ.items() if key != "HYPRLAND_INSTANCE_SIGNATURE"}

    usage = run_script(env=env)
    assert usage.returncode == 2 and "usage" in usage.stderr

    outside = run_script(str(mpv_runtime_dir / "mpv.sock"), env=env)
    assert outside.returncode == 1 and "not running under Hyprland" in outside.stderr
