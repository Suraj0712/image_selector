# Installation Guide

## System Requirements

- **OS**: Linux (Ubuntu 20.04+ recommended)
- **Python**: 3.8, 3.9, 3.10, or 3.11
- **Display**: X11 or Wayland with Qt support

> **Note**: PyQt5 does not officially support Python 3.12+. Stick to Python 3.8–3.11.

## Prerequisites

Install system dependencies (Ubuntu/Debian):

```bash
sudo apt update
sudo apt install python3 python3-venv python3-pip
# Qt5 runtime libraries (usually pre-installed on desktop Ubuntu)
sudo apt install libqt5gui5 libqt5widgets5
```

For Fedora/RHEL:

```bash
sudo dnf install python3 python3-pip qt5-qtbase-gui
```

## Quick Install

```bash
# Clone or download the project
cd image_selector

# Make launcher executable
chmod +x run.sh

# Run (creates venv + installs deps automatically)
./run.sh
```

## Manual Install (step by step)

```bash
# 1. Create virtual environment
python3 -m venv .venv

# 2. Activate it
source .venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Run the application
python3 image_selector.py

# Or with a directory argument:
python3 image_selector.py /path/to/your/images
```

## Install as a command-line tool

```bash
source .venv/bin/activate
pip install -e .

# Now you can run from anywhere:
image-selector
image-selector ~/Pictures/vacation
```

## Troubleshooting

### "No module named PyQt5"

Make sure you're inside the virtual environment:

```bash
source .venv/bin/activate
pip install PyQt5>=5.15
```

### "qt.qpa.plugin: Could not load the Qt platform plugin"

Install the Qt platform plugin:

```bash
sudo apt install libxcb-xinerama0 libxkbcommon-x11-0
```

### Blank/black window on Wayland

Try forcing X11 backend:

```bash
QT_QPA_PLATFORM=xcb image-selector
```

### Slow performance with large directories (1000+ images)

- Reduce column count (fewer thumbnails loaded at once)
- The LRU cache holds up to 500 thumbnails; excess images load on-demand from disk

## Uninstall

```bash
# If installed with pip -e:
pip uninstall image-selector

# Remove the project folder:
rm -rf image_selector/
```
