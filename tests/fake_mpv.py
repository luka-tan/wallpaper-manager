"""A fake mpv (as run by mpvpaper) for the video wallpaper tests.

It answers mpv's JSON IPC protocol on a real Unix socket, from a thread, and
can show up in a fake /proc directory with mpvpaper's command line, like the
real process the app looks for when it stops a player.

It reproduces what the real mpvpaper 1.9 did on this machine: on an
unreadable file it gets stuck, closes every connection to its socket without
answering, and ignores SIGTERM; only SIGKILL ends it.
"""

import itertools
import json
import socket
import threading
from pathlib import Path

_pids = itertools.count(40000)


class FakeMpv:
    def __init__(
        self,
        path: Path,
        video: str,
        unplayable: set[str] | None = None,
        proc_dir: Path | None = None,
        argv: list[str] | None = None,
    ) -> None:
        self.path = path
        self.current = video
        self.unplayable = unplayable if unplayable is not None else set()
        self.paused = False
        self.commands: list[list] = []
        self.running = True
        self.pid = next(_pids)
        # exit() can run from the socket thread (a "quit" command) and from
        # the test (a signal, the teardown) at the same time.
        self._exit_lock = threading.Lock()

        self.proc_entry = None
        if proc_dir is not None:
            self.proc_entry = proc_dir / str(self.pid)
            self.proc_entry.mkdir()
            command_line = argv or ["mpvpaper", "-o", f"input-ipc-server={path}"]
            (self.proc_entry / "cmdline").write_bytes(
                "\0".join(command_line).encode() + b"\0"
            )

        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen()
        self.server.settimeout(0.05)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    @property
    def stuck(self) -> bool:
        return Path(self.current).name in self.unplayable

    def serve(self) -> None:
        while self.running:
            try:
                connection, _ = self.server.accept()
            except TimeoutError:
                continue
            with connection:
                if not self.stuck:
                    self.handle(connection)
                # A stuck player closes the connection without answering.
        self.server.close()
        self.path.unlink(missing_ok=True)

    def handle(self, connection: socket.socket) -> None:
        connection.settimeout(1)
        data = b""
        while b"\n" not in data:
            chunk = connection.recv(4096)
            if not chunk:
                return
            data += chunk

        request = json.loads(data.split(b"\n")[0])
        command = request["command"]
        self.commands.append(command)

        # mpv sends events on the same socket, before or after replies.
        connection.sendall(b'{"event":"playback-restart"}\n')
        reply = {**self.answer(command), "request_id": request["request_id"]}
        connection.sendall(json.dumps(reply).encode() + b"\n")

        if command == ["quit"]:
            self.exit()

    def answer(self, command: list) -> dict:
        ok = {"error": "success", "data": None}

        match command:
            case ["get_property", "pid"]:
                return {**ok, "data": self.pid}
            case ["get_property", "path"]:
                return {**ok, "data": self.current}
            case ["get_property", "video-params"]:
                return {**ok, "data": {"w": 64, "h": 40}}
            case ["set_property", "pause", bool(paused)]:
                self.paused = paused
                return ok
            case ["loadfile", video, "replace"]:
                self.current = video
                return ok
            case ["quit"]:
                return ok

        return {"error": "invalid parameter"}

    def exit(self) -> None:
        """The process ends: no more socket, no more /proc entry."""

        with self._exit_lock:
            self.running = False
            if self.proc_entry is not None:
                (self.proc_entry / "cmdline").unlink(missing_ok=True)
                self.proc_entry.rmdir()
                self.proc_entry = None

    def signal(self, sig: int) -> None:
        import signal

        # mpvpaper catches SIGTERM and waits for mpv: a stuck one stays.
        if sig == signal.SIGKILL or not self.stuck:
            self.exit()

    def stop(self) -> None:
        self.exit()
        self.thread.join(timeout=2)
