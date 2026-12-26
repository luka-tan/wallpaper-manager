"""Video wallpapers with mpvpaper (Phase 5b).

mpvpaper plays the video with mpv on the desktop's background layer. It is
started detached ("setsid -f"), so the video keeps playing after the app is
closed, and the app then talks to it through mpv's JSON IPC socket:

- to check that the video really plays (mpvpaper does not report errors);
- to switch videos without restarting it ("loadfile"), so without a flash;
- to stop *its own* mpvpaper ("quit"), never another one the user started.

(Matugen's frame is read from the file by ffmpeg, see matugen.py: mpv cannot
capture a GPU-decoded frame from mpvpaper's surface.)

Sound is off unless asked for. Both modes pause when the wallpaper is hidden
("-p": a fullscreen window). With sound, sound_watcher.py also pauses the
video, and so its sound, whenever a window has the focus: mpvpaper 1.9 has no
such mode ("-a" only knows fullscreen and maximized windows). The two modes
use two sockets, so the app knows which mode the running player was started
in: mpv cannot turn sound on or off without a restart.
"""

import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .config import MONITOR, MPVPAPER_LOG_PATH, RUNTIME_DIR
from .sound_watcher import hyprland_events_socket


class MpvIpcError(OSError):
    """mpv refused a command, or the connection broke."""


# How long to wait for a video to show its first frame.
VIDEO_START_TIMEOUT = 5.0

# How much of mpvpaper's log an error message shows.
LOG_TAIL_LINES = 8

# How long a player gets to exit after "quit", then after SIGTERM.
STOP_TIMEOUT = 1.0

PROC_DIR = Path("/proc")

SOUND_WATCHER = Path(__file__).with_name("sound_watcher.py")


def socket_path(sound: bool) -> Path:
    mode = "sound" if sound else "muted"
    return RUNTIME_DIR / f"wallpaper-manager-mpvpaper-{mode}.sock"


def mpv_command(path: Path, *command: Any, timeout: float = 2.0) -> Any:
    """Send one command to mpv; return its "data" (OSError if unreachable)."""

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        connection.connect(str(path))
        request = {"command": list(command), "request_id": 1}
        connection.sendall(json.dumps(request).encode() + b"\n")

        buffer = b""
        while True:
            chunk = connection.recv(4096)
            if not chunk:
                raise MpvIpcError("mpv closed the connection")
            buffer += chunk

            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                try:
                    message = json.loads(line)
                except ValueError:
                    continue

                # Events (playback started, paused...) arrive on the same
                # socket; only the reply to this request matters.
                if message.get("request_id") != 1:
                    continue
                if message.get("error") != "success":
                    raise MpvIpcError(f"mpv: {message.get('error')}")
                return message.get("data")


def player_running(path: Path) -> bool:
    try:
        mpv_command(path, "get_property", "pid")
    except OSError:
        return False
    return True


def player_pids(path: Path) -> list[int]:
    """The mpvpaper processes started with this control socket.

    Found by their command line, which names the socket: only the app's own
    players match, whatever started them (this session or an earlier one).
    """

    option = f"input-ipc-server={path}"
    pids = []

    for entry in PROC_DIR.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().decode(errors="replace")
        except OSError:
            continue  # exited meanwhile, or not ours to read
        args = argv.split("\0")
        if Path(args[0]).name == "mpvpaper" and any(
            option in arg.split() for arg in args
        ):
            pids.append(int(entry.name))

    return pids


def send_signal(pid: int, sig: int) -> None:
    os.kill(pid, sig)


def wait_for_exit(path: Path, timeout: float) -> list[int]:
    """Wait until no player of this socket is left; return those still there."""

    deadline = time.monotonic() + timeout
    while (pids := player_pids(path)) and time.monotonic() < deadline:
        time.sleep(0.05)
    return pids


def stop_player(path: Path) -> None:
    """Stop the mpvpaper of this socket, if any.

    "quit" first. A player stuck on an unreadable file no longer answers its
    socket, and ignores SIGTERM (mpvpaper catches it and waits for mpv): so
    whatever is left gets SIGTERM, then SIGKILL.
    """

    try:
        mpv_command(path, "quit")
    except OSError:
        pass  # not running, stuck, or it quit before answering

    for sig in (signal.SIGTERM, signal.SIGKILL):
        pids = wait_for_exit(path, STOP_TIMEOUT)
        if not pids:
            return
        for pid in pids:
            try:
                send_signal(pid, sig)
            except ProcessLookupError:
                pass


def stop_videos() -> None:
    """Quit the app's mpvpaper, whichever sound mode it runs in."""

    for sound in (False, True):
        stop_player(socket_path(sound))


def mpvpaper_command(path: Path, sound: bool) -> list[str]:
    options = [
        "loop-file=inf",
        "hwdec=auto-safe",
        f"input-ipc-server={socket_path(sound)}",
        # No status line (it would grow the log forever), only problems.
        "quiet",
        "msg-level=all=warn",
    ]
    if not sound:
        options.append("no-audio")

    # "setsid -f", not mpvpaper's own "-f": that one detaches before checking
    # its options and loses everything it prints afterwards, errors included.
    # -p: pause when the wallpaper is hidden. "ALL": every monitor.
    return [
        "setsid", "-f", "mpvpaper", "-p",
        "-o", " ".join(options),
        MONITOR or "ALL", str(path),
    ]


# Printed on every start, and not the reason for any failure: hyprpaper always
# runs below the video by design, and libcuda is only for NVIDIA cards.
LOG_NOISE = ("hyprpaper is running", "Cannot load libcuda")

ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


def log_tail() -> str:
    try:
        text = MPVPAPER_LOG_PATH.read_text(errors="replace")
    except OSError:
        return ""

    lines = [
        line.strip()
        for line in ANSI_ESCAPE.sub("", text).splitlines()
        if line.strip() and not any(noise in line for noise in LOG_NOISE)
    ]
    return "\n".join(lines[-LOG_TAIL_LINES:])


def start_mpvpaper(path: Path, sound: bool) -> None:
    MPVPAPER_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

    # The log is a file, not a pipe: mpvpaper keeps writing to it once
    # detached, and run() returns as soon as setsid has forked.
    with MPVPAPER_LOG_PATH.open("w") as log:
        result = subprocess.run(
            mpvpaper_command(path, sound),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=10,
        )

    if result.returncode != 0:
        raise RuntimeError(f"mpvpaper did not start.\n\n{log_tail()}".strip())


def showing(path: Path, video: Path) -> bool:
    """Whether the player on this socket has decoded a frame of this video."""

    try:
        current = mpv_command(path, "get_property", "path")
        params = mpv_command(path, "get_property", "video-params")
    except OSError:
        return False  # not ready yet ("property unavailable")

    return (
        isinstance(current, str)
        and Path(current).expanduser().resolve() == video
        and bool(params)
    )


def start_sound_watcher(path: Path) -> None:
    """Start sound_watcher.py for the player of this socket (detached).

    A watcher already running for it makes the new one exit at once.
    """

    log_path = MPVPAPER_LOG_PATH.with_name("sound-watcher.log")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w") as log:
        subprocess.run(
            ["setsid", "-f", sys.executable, "-I", str(SOUND_WATCHER), str(path)],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=5,
        )


def apply_video(video: Path, sound: bool) -> None:
    """Play this video as the wallpaper, with or without sound."""

    if sound:
        events = hyprland_events_socket()
        if events is None or not events.exists():
            raise RuntimeError(
                "Sound needs Hyprland's event socket, to pause the video "
                "whenever a window is active, and it was not found.\n\n"
                "Uncheck Sound to apply this video without it."
            )

    target = socket_path(sound)

    if player_running(target):
        mpv_command(target, "loadfile", str(video), "replace")
    else:
        start_mpvpaper(video, sound)

    deadline = time.monotonic() + VIDEO_START_TIMEOUT
    while not showing(target, video):
        if time.monotonic() >= deadline:
            # Do not leave an idle player covering the wallpaper below it.
            stop_player(target)
            message = "mpvpaper could not play this video."
            details = log_tail()
            raise RuntimeError(f"{message}\n\n{details}" if details else message)
        time.sleep(0.1)

    if sound:
        start_sound_watcher(target)

    # Switching sound mode: the new player shows first, then the old one goes.
    stop_player(socket_path(not sound))
