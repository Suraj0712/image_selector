# Image Selector

A high-performance multi-user image selection tool built with PyQt5.

## Features

- **Grid Viewer** — auto-sized thumbnail grid with configurable columns
- **Multi-User Support** — per-user selection state saved as JSON
- **Selection Modes** — Click, Ctrl+Click (multi), Shift+Click (range)
- **User Badges** — colored indicators showing which users selected each image
- **Full-Resolution Viewer** — double-click to open zoomable full-res view
- **Export** — copies selected images to a dedicated output folder
- **Filter by User** — view only images selected by a specific user
- **LRU Cache** — bounded pixmap cache to prevent RAM exhaustion
- **EXIF Orientation** — images displayed with correct rotation

## Requirements

- Python 3.8–3.11
- Linux (tested on Ubuntu)
- PyQt5 >= 5.15

## Installation

### Option 1: Using the launcher script (recommended)

```bash
git clone <repo-url> image_selector
cd image_selector
chmod +x run.sh
./run.sh
```

The `run.sh` script automatically creates a virtual environment, installs dependencies, and launches the app.

### Option 2: pip install (editable)

```bash
cd image_selector
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Then run:

```bash
image-selector
# or with a directory:
image-selector /path/to/images
```

### Option 3: Manual

```bash
cd image_selector
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 image_selector.py [/path/to/images]
```

## Usage

1. **Open a directory** — click "Open Directory" or pass a path as CLI argument
2. **Select/create a user** — type a username in the User field and press Enter
3. **Select images** — click thumbnails to toggle selection
   - `Ctrl+Click` to add/remove individual images
   - `Shift+Click` to select a range
4. **Double-click** any thumbnail to open the full-resolution viewer
5. **Mark Complete** — exports selected images to `<username>_selected_<dirname>/`
6. **Start Fresh** — clears all selections for the current user

## State Files

Per-user selections are stored as `.image_selector_<username>.json` in the image directory. These are portable and can be shared between machines.

## Keyboard Shortcuts (Full-Res Viewer)

| Key | Action |
|-----|--------|
| `+` | Zoom in |
| `-` | Zoom out |
| `0` | Fit to window |
| `Esc` | Close viewer |
| Scroll wheel | Zoom in/out |
