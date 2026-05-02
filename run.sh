#!/usr/bin/env bash
# Fast Image Selector — launcher script
# Usage:
#   ./run.sh              # opens GUI with directory picker
#   ./run.sh /path/to/dir # opens directly on that directory

set -e
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Create venv if missing
if [ ! -d "$SCRIPT_DIR/.venv" ]; then
    echo "Creating virtual environment..."
    python3 -m venv "$SCRIPT_DIR/.venv"
fi

source "$SCRIPT_DIR/.venv/bin/activate"

# Install deps if needed
pip install -q -r "$SCRIPT_DIR/requirements.txt" 2>/dev/null

python3 "$SCRIPT_DIR/image_selector.py" "$@"
