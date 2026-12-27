# Wallpaper Manager

A desktop app for Hyprland that keeps your wallpapers in one library and
applies them in one click: still images, animations and videos. It can also
generate a colour theme from the wallpaper with Matugen.

![The gallery, with the details of the selected wallpaper](docs/screenshot.png)

With Matugen, the app takes the colours of the wallpaper you apply. The same
library after applying another one:

![The same window in red, after applying a red wallpaper](docs/screenshot-red.png)

## Features

- A gallery of your wallpapers with search, favorites, collections and an
  adjustable number of columns.
- A large preview with the proportions of your screen, showing how the
  wallpaper is cut before you apply it. GIFs and videos play in it, muted.
- Keyboard shortcuts for browsing, previewing and applying.
- Still images (PNG, JPEG, WebP, BMP) are shown with hyprpaper.
- Animations (GIF, animated WebP) are shown with awww.
- Videos (MP4, WebM, MKV, MOV) are shown with mpvpaper. They play muted by
  default. With the Sound option, a video plays with its sound and pauses
  while a window is active.
- Wallpapers are applied to every monitor, or to the one monitor you choose.
- With Matugen installed, applying a wallpaper generates your colour theme
  from it. The app takes the same colours, and shows the palette of any
  wallpaper before you apply it.
- The last wallpaper can be restored when Hyprland starts.
- Adding a file copies it into your wallpaper folder and skips duplicates.
  Deleting a wallpaper moves the file to the system Trash.

## Requirements

- Linux with Hyprland.
- Python 3.12 or later.
- [hyprpaper](https://github.com/hyprwm/hyprpaper), running, for still
  images.

Optional:

- [awww](https://codeberg.org/LGFae/awww) for animations. The app starts
  `awww-daemon` itself when needed.
- [mpvpaper](https://github.com/GhostNaN/mpvpaper) for videos.
- [Matugen](https://github.com/InioX/matugen) for colour themes.
- [FFmpeg](https://ffmpeg.org/) (the `ffmpeg` command) to generate a colour
  theme from a video.

A program that is not installed only disables what needs it. For example,
without mpvpaper you can still browse and organize your videos, but not
apply them.

## Installation

With [pipx](https://pipx.pypa.io/):

```sh
pipx install git+https://github.com/luka-tan/wallpaper-manager.git
```

Then run:

```sh
wallpaper-manager
```

## Usage

Click a wallpaper to see its details, then **Apply wallpaper**; or double-click
it to apply it at once. Right-click it for more actions: favorites, collections,
delete. Use **Add** to copy files into the library.

| Key | Action |
|---|---|
| Arrow keys | Browse |
| Enter | Apply |
| Space | Open or close the large preview |
| F | Add to or remove from favorites |
| / | Search |
| Esc | Leave the search, or close the preview, then the details |

In a narrow window, such as a half-screen tile, the sidebar is behind the menu
button at the top left.

The library lives in your wallpaper folder:

1. the folder set in the configuration file, if any;
2. otherwise `~/Pictures/Wallpapers`, if it exists;
3. otherwise a `Wallpapers` folder in your desktop's pictures folder
   (`XDG_PICTURES_DIR`).

New files in that folder are added to the library when the app starts. On
the first run, each top-level subfolder becomes a collection. The app never
moves, renames or deletes your files, except when you delete a wallpaper,
which moves the file to the Trash.

### Restore the wallpaper at login

`wallpaper-manager --restore` applies the last wallpaper you applied, then
exits. It waits up to 10 seconds for hyprpaper to start and does not
regenerate the colour theme.

In `hyprland.conf`:

```ini
exec-once = hyprpaper
exec-once = wallpaper-manager --restore
```

With a Lua configuration (`hyprland.lua`):

```lua
hl.on("hyprland.start", function()
    hl.exec_cmd("wallpaper-manager --restore")
end)
```

What the last restore did is logged in
`~/.cache/wallpaper-manager/restore.log`.

### Colour theme

The app runs Matugen with your own configuration, in dark mode, when you apply a
wallpaper: your templates and hooks work as usual. It never changes that
configuration. The palettes shown for other wallpapers are computed without it,
so browsing changes nothing on your desktop.

Without Matugen, the app keeps its default colours.

## Configuration

The configuration file is optional:
`~/.config/wallpaper-manager/config.toml` (or `$XDG_CONFIG_HOME` instead of
`~/.config`).

```toml
# Apply wallpapers to this monitor only (names from "hyprctl monitors").
# Leave it out to use every monitor.
monitor = "eDP-1"

# Where the library lives. Must be an absolute path; "~" is allowed.
wallpaper_dir = "~/Pictures/Wallpapers"
```

An invalid file or setting is reported in the log and ignored.

## Files

| Path | Content |
|---|---|
| `~/.local/share/wallpaper-manager/library.db` | The library: wallpapers, favorites, collections |
| `~/.local/share/wallpaper-manager/settings.json` | The Sound option, the number of columns, the last applied wallpaper and its colours |
| `~/.cache/wallpaper-manager/` | Thumbnails and logs |

`~/.local/share` is `$XDG_DATA_HOME` when that variable is set.

## Development

```sh
git clone https://github.com/luka-tan/wallpaper-manager.git
cd wallpaper-manager
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest -q
```

The tests never touch your desktop: they use a temporary home directory,
an offscreen Qt platform and fake versions of hyprctl, awww, mpvpaper and
Matugen.

Run the app from the source tree with `.venv/bin/python -m wallpaper_manager`.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).

The bundled [Inter](https://github.com/rsms/inter) font (version 4.1) is under the
SIL Open Font License 1.1. See
[LICENSE-Inter.txt](wallpaper_manager/fonts/LICENSE-Inter.txt).
