"""Matugen's colours: read, kept, and shown without blocking the window."""

import json
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

import wallpaper_manager.window as window_module
from tests.test_theme import contrast
from tests.test_window import card_named
from wallpaper_manager import matugen, settings, theming
from wallpaper_manager.matugen import ROLES, generate_theme, parse_palette, read_palette
from wallpaper_manager.theme import FALLBACK, Colors
from wallpaper_manager.window import WallpaperWindow

RED = {
    "background": "#181211", "surface": "#211a19", "container": "#322826",
    "accent": "#ffb4a8", "on_accent": "#561e16", "text": "#f1dfdc",
    "text_secondary": "#d8c2be",
}
BLUE = RED | {"accent": "#96cdf8"}


def matugen_json(palette: dict[str, str]) -> str:
    return json.dumps({
        "base16": {},
        "colors": {
            name: {"dark": {"color": palette[role]}, "light": {"color": "#ffffff"}}
            for role, name in ROLES.items()
        },
    }, indent=2)


# Reading what Matugen prints


def test_palette_is_read_whatever_the_hooks_print() -> None:
    assert parse_palette(matugen_json(RED)) == RED
    assert parse_palette(matugen_json(RED) + "\nok {reloaded}\n") == RED
    assert Colors.from_mapping(RED).accent == "#ffb4a8"


@pytest.mark.parametrize("output", ["", "ok", "{", "[]", "{}", '{"colors": []}', '{"colors": {"surface": 1}}'])
def test_unexpected_output_gives_no_colours(output: str) -> None:
    assert parse_palette(output) == {}


def test_reading_a_palette_never_uses_the_users_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def run(command, **options):
        calls.append((command, options))
        return subprocess.CompletedProcess(command, 0, matugen_json(RED), "")

    monkeypatch.setattr(matugen.subprocess, "run", run)

    assert read_palette(tmp_path / "a.jpg") == RED

    (command, options), = calls
    assert "--dry-run" in command
    assert command[command.index("--config") + 1] == "/dev/stdin"
    assert options["input"] == "[config]\n[templates]\n"


def test_generating_the_theme_returns_its_colours(
    tmp_path: Path, make_image, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(matugen, "matugen_installed", lambda: True)
    monkeypatch.setattr(
        matugen.subprocess, "run",
        lambda command, **_: subprocess.CompletedProcess(command, 0, matugen_json(RED), ""),
    )
    assert generate_theme(make_image(tmp_path / "a.png")) == RED


# In the window


class FakeMatugen:
    """Answers like Matugen, when allowed to."""

    def __init__(self) -> None:
        self.allowed = threading.Event()
        self.allowed.set()
        self.generated: list[str] = []
        self.read: list[str] = []
        self.threads: set[str] = set()
        self.colours: dict[str, dict | None] = {}
        self.error = ""

    def _answer(self, path: Path) -> dict | None:
        self.threads.add(threading.current_thread().name.split("_")[0])
        assert self.allowed.wait(5)
        if self.error:
            raise RuntimeError(self.error)
        return self.colours.get(path.name, RED)

    def generate(self, path: Path) -> dict | None:
        self.generated.append(path.name)
        return self._answer(path)

    def palette(self, path: Path) -> dict | None:
        self.read.append(path.name)
        return self._answer(path)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeMatugen]:
    fake = FakeMatugen()
    monkeypatch.setattr(matugen, "matugen_installed", lambda: True)
    monkeypatch.setattr(window_module, "generate_theme", fake.generate)
    monkeypatch.setattr(window_module, "apply_wallpaper", lambda path, *, sound: None)
    monkeypatch.setattr(theming, "wallpaper_palette", fake.palette)
    monkeypatch.setattr(theming, "read_palette", fake.palette)
    yield fake
    fake.allowed.set()


@pytest.fixture
def open_library(qapp, db, tmp_path: Path, make_image, fake) -> Iterator:
    for name in ("a", "b", "c"):
        db.add_wallpaper(make_image(tmp_path / f"{name}.png"))
    opened = []

    def factory() -> WallpaperWindow:
        opened.append(WallpaperWindow(db))
        opened[-1].show()
        return opened[-1]

    yield factory
    fake.allowed.set()
    for window in opened:
        window.close()
        window.deleteLater()


def apply(window: WallpaperWindow, name: str) -> None:
    window.select_wallpaper(card_named(window, name).wallpaper)
    window.apply_selected()


def test_applying_never_waits_for_matugen(open_library, fake, wait_until) -> None:
    window = open_library()
    fake.allowed.clear()

    apply(window, "a.png")  # would last 5 s

    assert window.details.apply_button.text() == "Applied!"
    assert window.status_bar.message() == "Applied “a”"
    assert window.colors == FALLBACK

    fake.allowed.set()
    assert wait_until(lambda: window.colors == Colors.from_mapping(RED))
    assert RED["accent"] in window.styleSheet()
    assert fake.threads == {"theme", "palette"}


def test_only_the_last_applied_wallpaper_gives_its_colours(
    open_library, fake, wait_until
) -> None:
    window = open_library()
    fake.colours["c.png"] = BLUE
    fake.allowed.clear()
    seen = []
    window.theming.theme_ready.connect(lambda path, _: seen.append(path.name))

    apply(window, "a.png")
    assert wait_until(lambda: fake.generated == ["a.png"])
    apply(window, "b.png")
    apply(window, "c.png")
    fake.allowed.set()

    assert wait_until(lambda: window.colors == Colors.from_mapping(BLUE))
    assert seen == ["c.png"]
    assert fake.generated == ["a.png", "c.png"]  # "b" was skipped


def test_colours_are_there_at_once_next_time(open_library, fake, wait_until) -> None:
    window = open_library()
    apply(window, "a.png")
    assert wait_until(lambda: window.colors != FALLBACK)

    assert open_library().colors == Colors.from_mapping(RED)
    assert fake.generated == ["a.png"] and fake.read.count("a.png") == 1  # the panel


def test_wallpaper_applied_by_an_older_version(
    open_library, fake, wait_until, tmp_path: Path
) -> None:
    settings.remember_wallpaper(tmp_path / "a.png", False)

    window = open_library()

    assert wait_until(lambda: window.colors == Colors.from_mapping(RED))
    assert fake.generated == []  # the desktop is left alone


@pytest.mark.parametrize("saved", [
    {"accent": "red"}, {}, None, "text", RED | {"surface": 3},
])
def test_damaged_saved_colours(open_library, fake, tmp_path: Path, saved) -> None:
    fake.error = "nothing"
    path = tmp_path / "a.png"
    settings.remember_wallpaper(path, False)
    settings.set_value(settings.THEME_COLORS, {"path": str(path), "colors": saved})

    assert open_library().colors == FALLBACK


def test_failure_goes_back_to_the_default_colours(
    open_library, fake, wait_until, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings = []
    monkeypatch.setattr(
        window_module.QMessageBox, "warning", lambda *args: warnings.append(args[-1])
    )
    window = open_library()
    apply(window, "a.png")
    assert wait_until(lambda: window.colors != FALLBACK)

    fake.error = "Matugen failed: bad template"
    apply(window, "b.png")

    assert wait_until(lambda: warnings)
    assert "bad template" in warnings[0]
    assert window.colors == FALLBACK
    assert window.sidebar.applied_name.text() == "b"


def test_without_matugen(open_library, fake, monkeypatch: pytest.MonkeyPatch, wait_until) -> None:
    window = open_library()
    apply(window, "a.png")
    assert wait_until(lambda: window.colors != FALLBACK)

    monkeypatch.setattr(matugen, "matugen_installed", lambda: False)
    fake.read.clear()
    window = open_library()
    window.select_wallpaper(card_named(window, "b.png").wallpaper)

    assert window.colors == FALLBACK
    assert not window.details.swatches.isVisible()
    assert not window.details.palette_label.isVisible()
    assert fake.read == []


def test_closing_lets_the_desktops_theme_finish(open_library, fake) -> None:
    window = open_library()
    done = []
    monkey = fake.generate

    def slow(path):
        monkey(path)
        done.append(path.name)

    window_module.generate_theme, original = slow, window_module.generate_theme
    try:
        apply(window, "a.png")
        window.close()
        assert done == ["a.png"]
    finally:
        window_module.generate_theme = original


# The palette in the details


def test_palette_of_the_selected_wallpaper(open_library, fake, wait_until) -> None:
    window = open_library()
    swatches = window.details.swatches
    fake.colours["b.png"] = BLUE
    fake.allowed.clear()

    window.select_wallpaper(card_named(window, "a.png").wallpaper)
    assert swatches.isVisible() and swatches.colors is None  # keeps its place
    window.select_wallpaper(card_named(window, "b.png").wallpaper)
    fake.allowed.set()

    assert wait_until(lambda: swatches.colors is not None)
    assert swatches.shades() == [
        BLUE[role] for role in ("accent", "text", "container", "surface", "background")
    ]
    assert window.colors == FALLBACK  # only the applied one colours the window

    # Known now: no second run.
    window.select_wallpaper(card_named(window, "c.png").wallpaper)
    assert wait_until(lambda: swatches.colors is not None)
    window.select_wallpaper(card_named(window, "b.png").wallpaper)
    assert swatches.colors == Colors.from_mapping(BLUE)
    assert fake.read.count("b.png") == 1


def test_no_palette_is_hidden(open_library, fake, wait_until) -> None:
    window = open_library()
    fake.error = "unreadable"
    window.select_wallpaper(card_named(window, "a.png").wallpaper)

    assert wait_until(lambda: not window.details.swatches.isVisible())


def test_palettes_are_only_read_for_the_open_panel(open_library, fake) -> None:
    window = open_library()
    window.follow_selection(card_named(window, "a.png").wallpaper)
    window.open_viewer()
    window.close_viewer()
    assert fake.read == []


def test_palette_source(tmp_path: Path, make_image, monkeypatch: pytest.MonkeyPatch) -> None:
    """The gallery's thumbnail; a video without one has no palette."""

    from wallpaper_manager import wallpaper as wallpaper_module

    monkeypatch.setattr(wallpaper_module, "THUMBNAIL_DIR", tmp_path / "thumbnails")
    read = []
    monkeypatch.setattr(theming, "read_palette", lambda path: read.append(path) or RED)

    assert theming.wallpaper_palette(make_image(tmp_path / "a.png")) == RED
    assert read[0].is_relative_to(tmp_path / "thumbnails")

    (tmp_path / "clip.mp4").write_bytes(b"")
    assert theming.wallpaper_palette(tmp_path / "clip.mp4") is None


def test_theme_colours_are_readable() -> None:
    colors = Colors.from_mapping(RED)
    for back in (colors.background, colors.surface, colors.container):
        assert contrast(colors.text_secondary, back) >= 4.5
