#!/usr/bin/env python3
"""
Fast Image Selection Viewer
============================
A high-performance multi-user image selection tool with:
- Lazy loading with LRU cache for RAM safety
- Auto-sized grid (column-based, no horizontal scroll)
- Ctrl+Click / Shift+Click selection (file-manager style)
- Per-user selection state (JSON per user)
- Colored badges showing each user's selections
- Filter view by user
- Export selected images on demand
"""

import sys
import os
import re
import json
import shutil
import glob
from collections import OrderedDict
from datetime import date, timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QScrollArea, QLabel, QPushButton, QFileDialog,
    QSpinBox, QProgressBar, QMessageBox, QFrame,
    QSizePolicy, QDialog, QShortcut, QComboBox, QListWidget,
    QListWidgetItem, QDialogButtonBox, QLineEdit, QAbstractItemView
)
from PyQt5.QtCore import (
    Qt, QThread, pyqtSignal, QSize, QTimer
)
from PyQt5.QtGui import (
    QPixmap, QImage, QColor, QKeySequence, QPainter,
    QPen, QBrush, QImageReader
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
IMAGE_EXTENSIONS = {
    '.jpg', '.jpeg', '.png', '.bmp', '.gif', '.tiff', '.tif',
    '.webp', '.ico', '.svg', '.ppm', '.pgm', '.pbm',
}
STATE_FILE_PREFIX = ".image_selector_"
STATE_FILE_SUFFIX = ".json"
DEFAULT_GRID_COLS = 5
MAX_PRELOAD_WORKERS = 8
MAX_CACHE_SIZE = 500  # Max thumbnails in LRU cache

# User badge colors — dark saturated colors
USER_COLORS = [
    "#e53935",  # red
    "#fdd835",  # yellow
    "#d500f9",  # magenta
    "#00e676",  # green
    "#2979ff",  # blue
    "#ff6d00",  # orange
    "#00e5ff",  # cyan
    "#c51162",  # deep pink
]


# ---------------------------------------------------------------------------
# LRU Cache for pixmaps
# ---------------------------------------------------------------------------
class LRUPixmapCache:
    """Bounded LRU cache for QPixmaps to prevent RAM exhaustion."""

    def __init__(self, max_size: int = MAX_CACHE_SIZE):
        self.max_size = max_size
        self._cache = OrderedDict()

    def get(self, key: str):
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        return None

    def put(self, key: str, pixmap: QPixmap):
        if key in self._cache:
            self._cache.move_to_end(key)
        else:
            if len(self._cache) >= self.max_size:
                self._cache.popitem(last=False)
        self._cache[key] = pixmap

    def clear(self):
        self._cache.clear()

    def __len__(self):
        return len(self._cache)

    def __contains__(self, key):
        return key in self._cache


# ---------------------------------------------------------------------------
# Activity tracker (global stats for heatmap)
# ---------------------------------------------------------------------------
STATS_FILE = os.path.join(os.path.expanduser("~"), ".image_selector_stats.json")


class ActivityTracker:
    """Tracks per-user daily activity across all directories."""

    def __init__(self):
        self._data = self._load()

    def _load(self) -> dict:
        if os.path.exists(STATS_FILE):
            try:
                with open(STATS_FILE, 'r') as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _save(self):
        try:
            with open(STATS_FILE, 'w') as f:
                json.dump(self._data, f, indent=2)
        except Exception as e:
            print(f"Warning: could not save stats: {e}")

    def _ensure_user(self, username: str):
        if username not in self._data:
            self._data[username] = {
                "activity": {},
                "total_completions": 0,
                "total_selections": 0,
            }

    def record_selections(self, username: str, count: int, directory: str):
        """Record that a user made selections today."""
        self._ensure_user(username)
        today = date.today().isoformat()
        activity = self._data[username]["activity"]
        if today not in activity:
            activity[today] = {"selections": 0, "completions": 0, "directories": []}
        activity[today]["selections"] += count
        dir_name = os.path.basename(directory.rstrip(os.sep))
        if dir_name and dir_name not in activity[today]["directories"]:
            activity[today]["directories"].append(dir_name)
        self._data[username]["total_selections"] += count
        self._save()

    def record_completion(self, username: str, directory: str):
        """Record that a user completed a directory today."""
        self._ensure_user(username)
        today = date.today().isoformat()
        activity = self._data[username]["activity"]
        if today not in activity:
            activity[today] = {"selections": 0, "completions": 0, "directories": []}
        activity[today]["completions"] += 1
        dir_name = os.path.basename(directory.rstrip(os.sep))
        if dir_name and dir_name not in activity[today]["directories"]:
            activity[today]["directories"].append(dir_name)
        self._data[username]["total_completions"] += 1
        self._save()

    def get_user_data(self, username: str) -> dict:
        return self._data.get(username, {})

    def get_current_streak(self, username: str) -> int:
        """Count consecutive days of activity ending today or yesterday."""
        user_data = self._data.get(username, {})
        activity = user_data.get("activity", {})
        if not activity:
            return 0
        today = date.today()
        # Start from today; if no activity today, start from yesterday
        check = today
        if check.isoformat() not in activity:
            check = today - timedelta(days=1)
            if check.isoformat() not in activity:
                return 0
        streak = 0
        while check.isoformat() in activity:
            streak += 1
            check -= timedelta(days=1)
        return streak

    def get_longest_streak(self, username: str) -> int:
        """Find the longest streak of consecutive active days."""
        user_data = self._data.get(username, {})
        activity = user_data.get("activity", {})
        if not activity:
            return 0
        active_dates = sorted(date.fromisoformat(d) for d in activity.keys())
        longest = 1
        current = 1
        for i in range(1, len(active_dates)):
            if (active_dates[i] - active_dates[i - 1]).days == 1:
                current += 1
                longest = max(longest, current)
            else:
                current = 1
        return longest


# ---------------------------------------------------------------------------
# Activity Heatmap Dialog
# ---------------------------------------------------------------------------
class HeatmapDialog(QDialog):
    """Shows a GitHub-style activity heatmap for the past 90 days."""

    def __init__(self, tracker: ActivityTracker, username: str, parent=None):
        super().__init__(parent)
        self.tracker = tracker
        self.username = username
        self.setWindowTitle(f"Activity — {username}")
        self.setMinimumSize(700, 340)
        self.setStyleSheet("")

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        # Stats summary
        user_data = tracker.get_user_data(username)
        total_completions = user_data.get("total_completions", 0)
        total_selections = user_data.get("total_selections", 0)
        current_streak = tracker.get_current_streak(username)
        longest_streak = tracker.get_longest_streak(username)
        activity = user_data.get("activity", {})
        days_active = len(activity)

        summary = QLabel(
            f"<b>🔥 Current Streak:</b> {current_streak} days &nbsp;&nbsp;"
            f"<b>📈 Longest Streak:</b> {longest_streak} days &nbsp;&nbsp;"
            f"<b>📅 Days Active:</b> {days_active}<br>"
            f"<b>✅ Completions:</b> {total_completions} &nbsp;&nbsp;"
            f"<b>🖼 Total Selections:</b> {total_selections}"
        )
        summary.setStyleSheet("font-size: 13px; padding: 8px; color: #222;")
        layout.addWidget(summary)

        # Heatmap label
        layout.addWidget(QLabel("<b>Last 90 days:</b>"))

        # Heatmap widget
        self.heatmap_widget = HeatmapWidget(activity, parent=self)
        layout.addWidget(self.heatmap_widget, 1)

        # Legend
        legend = QHBoxLayout()
        legend.addWidget(QLabel("Less"))
        for level in range(5):
            swatch = QLabel()
            swatch.setFixedSize(14, 14)
            color = self._level_color(level)
            swatch.setStyleSheet(
                f"background: {color}; border: 1px solid #ccc; border-radius: 2px;"
            )
            legend.addWidget(swatch)
        legend.addWidget(QLabel("More"))
        legend.addStretch()
        layout.addLayout(legend)

        # Close
        QShortcut(QKeySequence(Qt.Key_Escape), self, self.close)

    @staticmethod
    def _level_color(level: int) -> str:
        colors = ["#161b22", "#0e4429", "#006d32", "#26a641", "#39d353"]
        return colors[min(level, 4)]


class HeatmapWidget(QWidget):
    """Custom widget that paints a 90-day activity grid."""

    def __init__(self, activity: dict, parent=None):
        super().__init__(parent)
        self.activity = activity
        self.setMinimumHeight(120)
        self._cell_size = 13
        self._gap = 3

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        cell = self._cell_size
        gap = self._gap
        today = date.today()

        # Build 90-day grid: columns = weeks, rows = weekdays (Mon=0 .. Sun=6)
        # Start from 89 days ago
        start_date = today - timedelta(days=89)
        # Align to Monday
        start_date -= timedelta(days=start_date.weekday())

        # Draw day labels
        day_labels = ["M", "", "W", "", "F", "", "S"]
        painter.setPen(QColor("#555"))
        for row, label in enumerate(day_labels):
            if label:
                y = row * (cell + gap) + cell - 2
                painter.drawText(0, y, label)

        x_offset = 18  # space for day labels

        # Find max activity for color scaling
        max_val = 1
        for v in self.activity.values():
            val = v.get("selections", 0) + v.get("completions", 0) * 10
            if val > max_val:
                max_val = val

        # Draw cells
        col = 0
        current = start_date
        while current <= today:
            row = current.weekday()
            x = x_offset + col * (cell + gap)
            y = row * (cell + gap)

            day_str = current.isoformat()
            if day_str in self.activity:
                entry = self.activity[day_str]
                val = entry.get("selections", 0) + entry.get("completions", 0) * 10
                level = min(4, max(1, int((val / max_val) * 4)))
            else:
                level = 0

            color = self._level_color(level)
            painter.setBrush(QBrush(QColor(color)))
            painter.setPen(QPen(QColor("#ccc"), 1))
            painter.drawRoundedRect(x, y, cell, cell, 2, 2)

            # Advance to next day
            current += timedelta(days=1)
            if current.weekday() == 0:
                col += 1

        painter.end()

    @staticmethod
    def _level_color(level: int) -> str:
        colors = ["#ebedf0", "#9be9a8", "#40c463", "#30a14e", "#216e39"]
        return colors[min(level, 4)]


# ---------------------------------------------------------------------------
# Image preloader thread
# ---------------------------------------------------------------------------
class ImagePreloader(QThread):
    """Background thread that loads images into RAM as QPixmaps."""
    progress = pyqtSignal(int, int)
    image_ready = pyqtSignal(str, QImage)
    finished_all = pyqtSignal()

    def __init__(self, image_paths: list, thumb_size: int, parent=None):
        super().__init__(parent)
        self.image_paths = image_paths
        self.thumb_size = thumb_size
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        total = len(self.image_paths)

        def _load(path):
            if self._cancel:
                return path, None
            try:
                # Use QImageReader with auto-transform to respect EXIF orientation
                reader = QImageReader(path)
                reader.setAutoTransform(True)
                img = reader.read()
                if img.isNull():
                    return path, None
                # Scale to fit within square, keeping aspect ratio (QImage is thread-safe)
                img = img.scaled(
                    self.thumb_size, self.thumb_size,
                    Qt.KeepAspectRatio,
                    Qt.SmoothTransformation,
                )
                return path, img
            except Exception:
                return path, None

        loaded = 0
        with ThreadPoolExecutor(max_workers=MAX_PRELOAD_WORKERS) as pool:
            futures = {pool.submit(_load, p): p for p in self.image_paths}
            for future in as_completed(futures):
                if self._cancel:
                    break
                path, img = future.result()
                loaded += 1
                if img is not None:
                    self.image_ready.emit(path, img)
                self.progress.emit(loaded, total)

        self.finished_all.emit()


# ---------------------------------------------------------------------------
# User selection dialog
# ---------------------------------------------------------------------------
class UserSelectDialog(QDialog):
    """Dialog to pick or create a username."""

    def __init__(self, existing_users: list, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Select User")
        self.setMinimumWidth(350)
        self.setStyleSheet("""
            QDialog { background: #2b2b2b; color: #eee; }
            QLabel { color: #eee; font-size: 13px; }
            QLineEdit {
                background: #3a3a3a; color: #eee; border: 1px solid #555;
                border-radius: 4px; padding: 6px; font-size: 13px;
            }
            QListWidget {
                background: #3a3a3a; color: #eee; border: 1px solid #555;
                border-radius: 4px; font-size: 13px;
            }
            QListWidget::item:selected { background: #0288d1; }
            QListWidget::item:hover { background: #444; }
        """)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        layout.addWidget(QLabel("Who is selecting images?"))

        if existing_users:
            layout.addWidget(QLabel("Existing users (click to select):"))
            self.user_list = QListWidget()
            self.user_list.setSelectionMode(QAbstractItemView.SingleSelection)
            for u in sorted(existing_users):
                self.user_list.addItem(u)
            self.user_list.itemDoubleClicked.connect(self._on_list_double_click)
            layout.addWidget(self.user_list)
        else:
            self.user_list = None

        layout.addWidget(QLabel("Or type a new username:"))
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("e.g. suraj, shweta...")
        layout.addWidget(self.name_input)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.setStyleSheet("""
            QPushButton {
                background: #0288d1; color: white; border: none;
                border-radius: 4px; padding: 6px 20px; font-weight: bold;
            }
            QPushButton:hover { background: #0277bd; }
        """)
        layout.addWidget(buttons)

    def _on_list_double_click(self, item):
        self.name_input.setText(item.text())
        self.accept()

    def get_username(self) -> str:
        text = self.name_input.text().strip().lower()
        if text:
            return text
        if self.user_list and self.user_list.currentItem():
            return self.user_list.currentItem().text().strip().lower()
        return ""


# ---------------------------------------------------------------------------
# Full-resolution image viewer dialog
# ---------------------------------------------------------------------------
class ImageViewerDialog(QDialog):
    """Shows the full-resolution image in a scrollable, zoomable dialog."""

    def __init__(self, image_path: str, parent=None):
        super().__init__(parent)
        self.image_path = image_path
        self.zoom_factor = 1.0

        self.setWindowTitle(os.path.basename(image_path))
        self.setMinimumSize(800, 600)
        self.resize(1200, 900)
        self.setStyleSheet("background: #111;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # Info bar
        self.info_label = QLabel()
        self.info_label.setAlignment(Qt.AlignCenter)
        self.info_label.setStyleSheet(
            "background: #222; color: #ccc; padding: 4px; font-size: 12px;"
        )
        layout.addWidget(self.info_label)

        # Scroll area for the image
        self.scroll = QScrollArea()
        self.scroll.setAlignment(Qt.AlignCenter)
        self.scroll.setWidgetResizable(False)
        self.scroll.setStyleSheet(
            "QScrollArea { border: none; background: #111; }"
        )
        layout.addWidget(self.scroll, 1)

        # Image label
        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignCenter)
        self.image_label.setStyleSheet("background: #111;")
        self.scroll.setWidget(self.image_label)

        # Load full-res image with EXIF orientation
        reader = QImageReader(image_path)
        reader.setAutoTransform(True)
        img = reader.read()
        self.original_pixmap = QPixmap.fromImage(img) if not img.isNull() else QPixmap()
        if self.original_pixmap.isNull():
            self.info_label.setText("Failed to load image.")
            return

        w, h = self.original_pixmap.width(), self.original_pixmap.height()
        self.info_label.setText(
            f"{os.path.basename(image_path)}  |  {w} x {h} px  |  "
            f"Scroll to zoom  |  Esc to close"
        )

        self._fit_to_window()

        QShortcut(QKeySequence(Qt.Key_Escape), self, self.close)
        QShortcut(QKeySequence(Qt.Key_Plus), self, self._zoom_in)
        QShortcut(QKeySequence(Qt.Key_Minus), self, self._zoom_out)
        QShortcut(QKeySequence(Qt.Key_0), self, self._fit_to_window)

    def _fit_to_window(self):
        if self.original_pixmap.isNull():
            return
        available = self.scroll.size() - QSize(4, 4)
        scaled = self.original_pixmap.scaled(
            available, Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        self.zoom_factor = scaled.width() / self.original_pixmap.width()
        self.image_label.setPixmap(scaled)
        self.image_label.resize(scaled.size())

    def _apply_zoom(self):
        if self.original_pixmap.isNull():
            return
        new_size = self.original_pixmap.size() * self.zoom_factor
        scaled = self.original_pixmap.scaled(
            new_size, Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        self.image_label.setPixmap(scaled)
        self.image_label.resize(scaled.size())

    def _zoom_in(self):
        self.zoom_factor = min(self.zoom_factor * 1.25, 10.0)
        self._apply_zoom()

    def _zoom_out(self):
        self.zoom_factor = max(self.zoom_factor / 1.25, 0.05)
        self._apply_zoom()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta > 0:
            self._zoom_in()
        elif delta < 0:
            self._zoom_out()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.original_pixmap and not self.original_pixmap.isNull():
            if self.zoom_factor <= 1.0:
                self._fit_to_window()


# ---------------------------------------------------------------------------
# Clickable image thumbnail widget
# ---------------------------------------------------------------------------
class ImageThumbnail(QFrame):
    """A single square thumbnail — image centered, hearts show selection."""

    clicked = pyqtSignal(object, object)  # (self, QMouseEvent)

    def __init__(self, image_path: str, thumb_size: int, index: int,
                 selected: bool = False, user_badges: list = None, parent=None):
        super().__init__(parent)
        self.image_path = image_path
        self.thumb_size = thumb_size
        self.index = index
        self._selected = selected
        self._user_badges = user_badges or []  # list of (username, color)
        self._pixmap = None

        # Fixed square cell
        self.setFixedSize(thumb_size, thumb_size)
        self.setCursor(Qt.PointingHandCursor)
        self.setFrameShape(QFrame.NoFrame)
        self.setStyleSheet("ImageThumbnail { background: #f0f0f0; border: none; }")

    @property
    def selected(self):
        return self._selected

    @selected.setter
    def selected(self, val: bool):
        self._selected = val
        self.update()

    @property
    def user_badges(self):
        return self._user_badges

    @user_badges.setter
    def user_badges(self, badges: list):
        self._user_badges = badges
        self.update()

    def set_pixmap(self, pixmap: QPixmap):
        self._pixmap = pixmap
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        h = self.height()

        # Fill background
        painter.fillRect(0, 0, w, h, QColor("#f0f0f0"))

        # Draw image centered in the square
        if self._pixmap and not self._pixmap.isNull():
            px_w = self._pixmap.width()
            px_h = self._pixmap.height()
            x = (w - px_w) // 2
            y = (h - px_h) // 2
            painter.drawPixmap(x, y, self._pixmap)
        else:
            painter.setPen(QColor("#bbb"))
            painter.drawText(self.rect(), Qt.AlignCenter, "...")

        # If selected by current user, draw a subtle highlight overlay only
        if self._selected:
            overlay = QColor(2, 136, 209, 30)
            painter.fillRect(0, 0, w, h, overlay)

        # Draw colored rectangles for user selections in the bottom-right corner
        if self._user_badges:
            rect_w = max(10, min(14, self.thumb_size // 14))
            rect_h = max(8, min(12, self.thumb_size // 16))
            margin = 6
            x_pos = w - margin
            y_pos = h - margin - rect_h
            for i, (username, color) in enumerate(self._user_badges):
                rx = x_pos - (i + 1) * (rect_w + 3)
                painter.setBrush(QBrush(QColor(color)))
                painter.setPen(QPen(QColor("#fff"), 1))
                painter.drawRoundedRect(rx, y_pos, rect_w, rect_h, 2, 2)

        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self, event)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            viewer = ImageViewerDialog(self.image_path, parent=self.window())
            viewer.exec_()
        super().mouseDoubleClickEvent(event)


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------
class ImageSelectorApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Image Selector")
        self.resize(1400, 900)

        # State
        self.image_dir: str = ""
        self.image_paths: list = []
        self.current_user: str = ""
        self.selected_set: set = set()           # current user's selections (basenames)
        self.all_user_selections: dict = {}      # {username: set(basenames)}
        self.user_colors: dict = {}              # {username: color}
        self.pixmap_cache = LRUPixmapCache(MAX_CACHE_SIZE)
        self.thumbnails: list = []
        self.thumbnail_map: dict = {}            # {path: ImageThumbnail}
        self.preloader: ImagePreloader = None
        self._last_clicked_index: int = -1       # for shift+click range select
        self._thumb_size: int = 200              # computed from columns
        self._filter_user: str = ""              # "" = show all, else filter

        # Debounce timer for resize events
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(150)
        self._resize_timer.timeout.connect(self._on_resize_debounced)

        # Activity tracker
        self.activity_tracker = ActivityTracker()

        self._build_ui()

    # ---- UI construction --------------------------------------------------
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(6, 6, 6, 4)
        root_layout.setSpacing(4)

        # === Top toolbar ===
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)

        btn_open = QPushButton("Open Directory")
        btn_open.setFixedHeight(34)
        btn_open.setStyleSheet(self._btn_style("#0288d1"))
        btn_open.clicked.connect(self.open_directory)
        toolbar.addWidget(btn_open)

        # Grid columns
        toolbar.addWidget(self._make_label("Columns:"))
        self.spin_cols = QSpinBox()
        self.spin_cols.setRange(2, 15)
        self.spin_cols.setValue(DEFAULT_GRID_COLS)
        self.spin_cols.setFixedWidth(55)
        self.spin_cols.valueChanged.connect(self._on_columns_changed)
        toolbar.addWidget(self.spin_cols)

        toolbar.addStretch()

        # User selection dropdown
        toolbar.addWidget(self._make_label("User:"))
        self.combo_user = QComboBox()
        self.combo_user.setFixedWidth(150)
        self.combo_user.setEditable(True)
        self.combo_user.setInsertPolicy(QComboBox.NoInsert)
        self.combo_user.lineEdit().setPlaceholderText("Type new or select...")
        self.combo_user.currentIndexChanged.connect(self._on_user_changed)
        self.combo_user.lineEdit().returnPressed.connect(self._on_user_typed)
        toolbar.addWidget(self.combo_user)

        # Delete user button
        btn_del_user = QPushButton("✕")
        btn_del_user.setFixedSize(28, 28)
        btn_del_user.setToolTip("Delete selected user")
        btn_del_user.setStyleSheet(
            "QPushButton { background: #d32f2f; color: white; border: none; "
            "border-radius: 4px; font-weight: bold; font-size: 14px; }"
            "QPushButton:hover { background: #b71c1c; }"
        )
        btn_del_user.clicked.connect(self.delete_user)
        toolbar.addWidget(btn_del_user)

        toolbar.addSpacing(12)

        # Filter by user
        toolbar.addWidget(self._make_label("View:"))
        self.combo_filter = QComboBox()
        self.combo_filter.setFixedWidth(140)
        self.combo_filter.addItem("All Images")
        self.combo_filter.currentIndexChanged.connect(self._on_filter_changed)
        toolbar.addWidget(self.combo_filter)

        toolbar.addSpacing(8)

        # Start Fresh button
        btn_fresh = QPushButton("Start Fresh")
        btn_fresh.setFixedHeight(34)
        btn_fresh.setStyleSheet(self._btn_style("#c62828"))
        btn_fresh.clicked.connect(self.start_fresh)
        toolbar.addWidget(btn_fresh)

        # Export button
        btn_complete = QPushButton("Mark Complete")
        btn_complete.setFixedHeight(34)
        btn_complete.setStyleSheet(self._btn_style("#2e7d32"))
        btn_complete.clicked.connect(self.mark_complete)
        toolbar.addWidget(btn_complete)

        # Stats button
        btn_stats = QPushButton("📊 Stats")
        btn_stats.setFixedHeight(34)
        btn_stats.setStyleSheet(self._btn_style("#6a1b9a"))
        btn_stats.clicked.connect(self.show_stats)
        toolbar.addWidget(btn_stats)

        root_layout.addLayout(toolbar)

        # === Status / progress bar ===
        status_layout = QHBoxLayout()
        self.lbl_status = QLabel("No directory loaded.")
        self.lbl_status.setStyleSheet("font-size: 12px;")
        status_layout.addWidget(self.lbl_status)

        status_layout.addStretch()

        self.lbl_selected_count = QLabel("")
        self.lbl_selected_count.setStyleSheet(
            "font-size: 12px; font-weight: bold;"
        )
        status_layout.addWidget(self.lbl_selected_count)

        root_layout.addLayout(status_layout)

        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedHeight(4)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setStyleSheet("")
        self.progress_bar.hide()
        root_layout.addWidget(self.progress_bar)

        # === Scroll area with grid ===
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.scroll.setStyleSheet("QScrollArea { border: none; }")

        self.grid_container = QWidget()
        self.grid_layout = QGridLayout(self.grid_container)
        self.grid_layout.setHorizontalSpacing(0)
        self.grid_layout.setVerticalSpacing(0)
        self.grid_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll.setWidget(self.grid_container)
        root_layout.addWidget(self.scroll, 1)

        # === Legend bar (bottom) ===
        self.legend_layout = QHBoxLayout()
        self.legend_layout.setContentsMargins(4, 2, 4, 2)
        self.lbl_legend = QLabel("")
        self.lbl_legend.setStyleSheet("font-size: 11px;")
        self.legend_layout.addWidget(self.lbl_legend)
        self.legend_layout.addStretch()
        self.lbl_hint = QLabel("Click=toggle | Ctrl+Click=multi | Shift+Click=range | DblClick=zoom")
        self.lbl_hint.setStyleSheet("font-size: 11px; color: #888;")
        self.legend_layout.addWidget(self.lbl_hint)
        root_layout.addLayout(self.legend_layout)

    # ---- Helpers ----------------------------------------------------------
    @staticmethod
    def _btn_style(bg: str) -> str:
        return (
            f"QPushButton {{ background: {bg}; color: white; border: none; "
            f"border-radius: 5px; padding: 6px 14px; font-size: 12px; font-weight: bold; }}"
            f"QPushButton:hover {{ background: {bg}; opacity: 0.85; }}"
            f"QPushButton:pressed {{ background: {bg}; }}"
        )

    @staticmethod
    def _make_label(text):
        lbl = QLabel(text)
        lbl.setStyleSheet("font-size: 12px;")
        return lbl

    def _compute_thumb_size(self) -> int:
        """Compute thumbnail size based on scroll area width and column count."""
        available_width = self.scroll.viewport().width()
        if available_width < 100:
            available_width = self.width() - 20
        cols = self.spin_cols.value()
        thumb = max(80, available_width // cols)
        return thumb

    # ---- User management --------------------------------------------------
    @staticmethod
    def _sanitize_username(name: str) -> str:
        """Normalize and sanitize username to prevent path traversal."""
        name = name.strip().lower()
        name = re.sub(r'[^a-z0-9_]', '', name)
        return name

    def _get_existing_users(self) -> list:
        """Scan directory for existing user state files."""
        if not self.image_dir:
            return []
        users = []
        pattern = os.path.join(self.image_dir, STATE_FILE_PREFIX + "*" + STATE_FILE_SUFFIX)
        for path in glob.glob(pattern):
            fname = os.path.basename(path)
            # Extract username from .image_selector_<user>.json
            user = fname[len(STATE_FILE_PREFIX):-len(STATE_FILE_SUFFIX)]
            if user:
                users.append(user)
        return users

    def _assign_user_colors(self):
        """Assign a color to each known user."""
        all_users = sorted(self.all_user_selections.keys())
        self.user_colors = {}
        for i, user in enumerate(all_users):
            self.user_colors[user] = USER_COLORS[i % len(USER_COLORS)]

    def _load_all_user_selections(self):
        """Load selections from all user JSON files in the directory."""
        self.all_user_selections = {}
        if not self.image_dir:
            return
        users = self._get_existing_users()
        for user in users:
            path = self._state_path_for_user(user)
            if os.path.exists(path):
                try:
                    with open(path, 'r') as f:
                        data = json.load(f)
                    raw = data.get("selected", [])
                    self.all_user_selections[user] = {
                        s for s in raw
                        if isinstance(s, str) and os.sep not in s and '/' not in s and '..' not in s
                    }
                except Exception:
                    self.all_user_selections[user] = set()
        self._assign_user_colors()

    def _update_filter_combo(self):
        """Rebuild the filter dropdown with current users."""
        self.combo_filter.blockSignals(True)
        self.combo_filter.clear()
        self.combo_filter.addItem("All Images")
        for user in sorted(self.all_user_selections.keys()):
            color = self.user_colors.get(user, "#fff")
            self.combo_filter.addItem(f"● {user}", user)
        self.combo_filter.blockSignals(False)

    def _update_legend(self):
        """Update the bottom legend showing user colors."""
        parts = []
        for user in sorted(self.user_colors.keys()):
            color = self.user_colors[user]
            parts.append(f'<span style="color:{color};">●</span> {user}')
        self.lbl_legend.setText("  ".join(parts) if parts else "")

    # ---- Directory loading ------------------------------------------------
    def open_directory(self):
        directory = QFileDialog.getExistingDirectory(
            self, "Select Image Directory", os.path.expanduser("~")
        )
        if not directory:
            return
        self.load_directory(directory)

    def load_directory(self, directory: str):
        self.image_dir = directory

        # Find images first
        self.image_paths = sorted([
            os.path.join(directory, f)
            for f in os.listdir(directory)
            if os.path.splitext(f)[1].lower() in IMAGE_EXTENSIONS
               and os.path.isfile(os.path.join(directory, f))
        ])

        if not self.image_paths:
            QMessageBox.warning(self, "No images", "No image files found in the selected directory.")
            return

        # Reset state
        self.selected_set = set()
        self.all_user_selections = {}
        self.current_user = ""
        self.pixmap_cache.clear()
        self._last_clicked_index = -1
        self._filter_user = ""

        # Populate user combo with existing users for this directory
        self._populate_user_combo()

        # Start preloading images right away
        self._thumb_size = self._compute_thumb_size()
        self._start_preload()
        self.rebuild_grid(reset_scroll=True)
        self._update_status()

    def _populate_user_combo(self):
        """Fill the user combo box with existing users from this directory."""
        self.combo_user.blockSignals(True)
        self.combo_user.clear()
        existing_users = self._get_existing_users()
        for user in sorted(existing_users):
            self.combo_user.addItem(user, user)
        self.combo_user.setCurrentIndex(-1)
        self.combo_user.lineEdit().clear()
        self.combo_user.lineEdit().setPlaceholderText("Type new or select...")
        self.combo_user.blockSignals(False)

    def _on_user_changed(self, index):
        """User selected from dropdown."""
        if index < 0:
            return
        username = self.combo_user.itemData(index)
        if username:
            self._activate_user(username)

    def _on_user_typed(self):
        """User typed a new name and pressed Enter."""
        username = self._sanitize_username(self.combo_user.lineEdit().text())
        if not username:
            return
        self._activate_user(username)
        # Add to combo if not already there
        found = False
        for i in range(self.combo_user.count()):
            if self.combo_user.itemData(i) == username:
                found = True
                self.combo_user.blockSignals(True)
                self.combo_user.setCurrentIndex(i)
                self.combo_user.blockSignals(False)
                break
        if not found:
            self.combo_user.blockSignals(True)
            self.combo_user.addItem(username, username)
            self.combo_user.setCurrentIndex(self.combo_user.count() - 1)
            self.combo_user.blockSignals(False)

    def _activate_user(self, username: str):
        """Switch to a user — load their state and update the grid."""
        username = self._sanitize_username(username)
        if not username or not self.image_dir or not self.image_paths:
            return

        # Save current user's state before switching
        if self.current_user:
            self._save_state()

        self.current_user = username

        # Load this user's state
        self.selected_set = set()
        self._load_state()

        # Load all users' selections for badge display
        self._load_all_user_selections()
        self.all_user_selections[self.current_user] = self.selected_set
        self._assign_user_colors()

        self._update_filter_combo()
        self._update_legend()

        # Check if already marked complete
        if self._is_completed():
            reply = QMessageBox.question(
                self, "Already Complete",
                f"This directory is already marked complete by '{username}'.\n\n"
                f"Do you want to continue editing selections?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply != QMessageBox.Yes:
                self.current_user = ""
                self.selected_set = set()
                self.combo_user.blockSignals(True)
                self.combo_user.setCurrentIndex(-1)
                self.combo_user.blockSignals(False)
                return

        self.rebuild_grid()
        self._update_status()
        self._recalc_and_rebuild()

    def delete_user(self):
        """Delete the currently selected user's data for this directory."""
        if not self.image_dir:
            QMessageBox.information(self, "No directory", "No directory is currently loaded.")
            return

        username = ""
        idx = self.combo_user.currentIndex()
        if idx >= 0:
            username = self.combo_user.itemData(idx) or ""
        if not username:
            username = self._sanitize_username(self.combo_user.lineEdit().text())
        if not username:
            QMessageBox.information(self, "No user", "No user selected to delete.")
            return

        reply = QMessageBox.question(
            self, "Delete User",
            f"This will permanently delete all selections and exported images "
            f"for user '{username}' in this directory.\n\nAre you sure?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if reply != QMessageBox.Yes:
            return

        # Delete state file
        state_path = self._state_path_for_user(username)
        if state_path and os.path.exists(state_path):
            os.remove(state_path)

        # Delete exported directory
        dir_basename = os.path.basename(self.image_dir.rstrip(os.sep))
        export_dir = os.path.join(
            self.image_dir, f"{username}_selected_{dir_basename}"
        )
        if os.path.isdir(export_dir) and not os.path.islink(export_dir):
            shutil.rmtree(export_dir)

        # If this was the current user, clear state
        if username == self.current_user:
            self.current_user = ""
            self.selected_set = set()

        # Remove from all_user_selections
        self.all_user_selections.pop(username, None)
        self._assign_user_colors()

        # Refresh combo
        self._populate_user_combo()
        self._update_filter_combo()
        self._update_legend()
        self.rebuild_grid()
        self._update_status()

    # ---- Thumb size & grid ------------------------------------------------
    def _recalc_and_rebuild(self):
        self._thumb_size = self._compute_thumb_size()
        self._start_preload()
        self.rebuild_grid()

    def _on_columns_changed(self):
        if not self.image_paths:
            return
        self._thumb_size = self._compute_thumb_size()
        self.pixmap_cache.clear()
        self._start_preload()
        self.rebuild_grid()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.image_paths:
            self._resize_timer.start()

    def _on_resize_debounced(self):
        if self.image_paths:
            new_size = self._compute_thumb_size()
            if abs(new_size - self._thumb_size) > 5:
                self._thumb_size = new_size
                self.pixmap_cache.clear()
                self._start_preload()
                self.rebuild_grid()

    # ---- Preloader --------------------------------------------------------
    def _start_preload(self):
        if self.preloader and self.preloader.isRunning():
            self.preloader.cancel()
            self.preloader.wait()

        self.progress_bar.show()
        self.progress_bar.setMaximum(len(self.image_paths))
        self.progress_bar.setValue(0)

        self.preloader = ImagePreloader(
            self.image_paths, self._thumb_size, parent=self
        )
        self.preloader.progress.connect(self._on_preload_progress)
        self.preloader.image_ready.connect(self._on_image_ready)
        self.preloader.finished_all.connect(self._on_preload_done)
        self.preloader.start()

    def _on_preload_progress(self, loaded, total):
        self.progress_bar.setValue(loaded)

    def _on_image_ready(self, path, image: QImage):
        pixmap = QPixmap.fromImage(image)
        self.pixmap_cache.put(path, pixmap)
        thumb = self.thumbnail_map.get(path)
        if thumb:
            thumb.set_pixmap(pixmap)

    def _on_preload_done(self):
        self.progress_bar.hide()
        self._update_status()

    # ---- Grid building ----------------------------------------------------
    def rebuild_grid(self, reset_scroll=False):
        for thumb in self.thumbnails:
            thumb.setParent(None)
            thumb.deleteLater()
        self.thumbnails.clear()
        self.thumbnail_map.clear()

        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not self.image_paths:
            return

        cols = self.spin_cols.value()
        thumb_size = self._thumb_size

        # Determine which images to show based on filter
        if self._filter_user and self._filter_user in self.all_user_selections:
            filtered_basenames = self.all_user_selections[self._filter_user]
            display_paths = [
                p for p in self.image_paths
                if os.path.basename(p) in filtered_basenames
            ]
        else:
            display_paths = self.image_paths

        for idx, path in enumerate(display_paths):
            row, col = divmod(idx, cols)
            basename = os.path.basename(path)
            is_selected = basename in self.selected_set

            # Build user badges for this image
            badges = []
            if self._filter_user:
                # When filtering by user, only show that user's badge
                if self._filter_user in self.all_user_selections:
                    if basename in self.all_user_selections[self._filter_user]:
                        color = self.user_colors.get(self._filter_user, "#fff")
                        badges.append((self._filter_user, color))
            else:
                # Show all users who selected this image
                for user, selections in self.all_user_selections.items():
                    if basename in selections:
                        color = self.user_colors.get(user, "#fff")
                        badges.append((user, color))

            thumb = ImageThumbnail(
                path, thumb_size, index=idx,
                selected=is_selected, user_badges=badges
            )
            # Set cached pixmap if available
            cached_pix = self.pixmap_cache.get(path)
            if cached_pix is not None:
                thumb.set_pixmap(cached_pix)

            thumb.clicked.connect(self._on_thumb_clicked)
            self.grid_layout.addWidget(thumb, row, col)
            self.thumbnails.append(thumb)
            self.thumbnail_map[path] = thumb

        self._update_status()
        if reset_scroll:
            self.scroll.verticalScrollBar().setValue(0)

    # ---- Selection (Ctrl+Click / Shift+Click) -----------------------------
    def _on_thumb_clicked(self, thumb: ImageThumbnail, event):
        if not self.current_user:
            QMessageBox.information(self, "No user", "Please select or create a user first.")
            return

        modifiers = event.modifiers()

        if modifiers & Qt.ShiftModifier and self._last_clicked_index >= 0:
            # Range select: select all between last clicked and this
            start = min(self._last_clicked_index, thumb.index)
            end = max(self._last_clicked_index, thumb.index)
            for t in self.thumbnails:
                if start <= t.index <= end:
                    if not t.selected:
                        t.selected = True
                        basename = os.path.basename(t.image_path)
                        self.selected_set.add(basename)
        elif modifiers & Qt.ControlModifier:
            # Toggle this one only (multi-select)
            thumb.selected = not thumb.selected
            basename = os.path.basename(thumb.image_path)
            if thumb.selected:
                self.selected_set.add(basename)
            else:
                self.selected_set.discard(basename)
        else:
            # Plain click: toggle just this one
            thumb.selected = not thumb.selected
            basename = os.path.basename(thumb.image_path)
            if thumb.selected:
                self.selected_set.add(basename)
            else:
                self.selected_set.discard(basename)

        self._last_clicked_index = thumb.index

        # Update all_user_selections and badges
        self.all_user_selections[self.current_user] = self.selected_set.copy()
        self._refresh_badges()
        self._update_status()
        self._save_state()

        # Track activity
        self.activity_tracker.record_selections(
            self.current_user, 1, self.image_dir
        )

    def _refresh_badges(self):
        """Refresh user badges on all visible thumbnails."""
        for thumb in self.thumbnails:
            basename = os.path.basename(thumb.image_path)
            badges = []
            for user, selections in self.all_user_selections.items():
                if basename in selections:
                    color = self.user_colors.get(user, "#fff")
                    badges.append((user, color))
            thumb.user_badges = badges

    # ---- Filter -----------------------------------------------------------
    def _on_filter_changed(self, index):
        if index <= 0:
            self._filter_user = ""
        else:
            self._filter_user = self.combo_filter.itemData(index) or ""
        self.rebuild_grid(reset_scroll=True)

    # ---- Start Fresh ------------------------------------------------------
    def start_fresh(self):
        if not self.image_dir or not self.current_user:
            QMessageBox.information(self, "No directory", "No directory is currently loaded.")
            return

        reply = QMessageBox.question(
            self, "Start Fresh",
            f"This will delete ALL selections and exported images for user "
            f"'{self.current_user}' in this directory.\n\nAre you sure?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if reply != QMessageBox.Yes:
            return

        # Clear current user's selections
        self.selected_set.clear()
        self.all_user_selections[self.current_user] = set()

        # Delete the user's state file
        state_path = self._state_path_for_user(self.current_user)
        if state_path and os.path.exists(state_path):
            os.remove(state_path)

        # Delete exported directory for this user
        dir_basename = os.path.basename(self.image_dir.rstrip(os.sep))
        export_dir = os.path.join(
            self.image_dir, f"{self.current_user}_selected_{dir_basename}"
        )
        if os.path.isdir(export_dir) and not os.path.islink(export_dir):
            shutil.rmtree(export_dir)

        # Save empty state
        self._save_state()
        self._refresh_badges()
        self.rebuild_grid()
        self._update_status()

    # ---- Mark Complete ----------------------------------------------------
    def mark_complete(self):
        if not self.image_dir or not self.current_user:
            QMessageBox.information(self, "No directory", "No directory is currently loaded.")
            return

        if not self.selected_set:
            QMessageBox.information(self, "No selections", "You haven't selected any images yet.")
            return

        # Create <username>_selected_<dirname> inside the working directory
        dir_basename = os.path.basename(self.image_dir.rstrip(os.sep))
        export_dir = os.path.join(
            self.image_dir, f"{self.current_user}_selected_{dir_basename}"
        )

        # If export dir exists, clear it and recreate (update)
        if os.path.isdir(export_dir) and not os.path.islink(export_dir):
            shutil.rmtree(export_dir)
        os.makedirs(export_dir, exist_ok=True)

        copied = 0
        for basename in sorted(self.selected_set):
            src = os.path.join(self.image_dir, basename)
            dst = os.path.join(export_dir, basename)
            if os.path.isfile(src):
                try:
                    shutil.copy2(src, dst)
                    copied += 1
                except Exception as e:
                    print(f"Warning: could not copy {basename}: {e}")

        # Save completed flag in state
        self._save_state(completed=True)

        # Track completion
        self.activity_tracker.record_completion(
            self.current_user, self.image_dir
        )

        QMessageBox.information(
            self, "Marked Complete",
            f"Directory marked complete for '{self.current_user}'.\n\n"
            f"Exported {copied} images to:\n{export_dir}"
        )

    # ---- Status -----------------------------------------------------------
    def show_stats(self):
        """Open the activity heatmap dialog for the current user."""
        username = self.current_user
        if not username:
            # Try to get from combo
            idx = self.combo_user.currentIndex()
            if idx >= 0:
                username = self.combo_user.itemData(idx) or ""
            if not username:
                username = self._sanitize_username(self.combo_user.lineEdit().text())
        if not username:
            QMessageBox.information(self, "No user", "Please select a user first to view stats.")
            return
        dlg = HeatmapDialog(self.activity_tracker, username, parent=self)
        dlg.exec_()

    def _update_status(self):
        total = len(self.image_paths)
        selected = len(self.selected_set)
        cached = len(self.pixmap_cache)

        dir_name = os.path.basename(self.image_dir) if self.image_dir else "—"
        complete_tag = "  ✅ COMPLETE" if self._is_completed() else ""
        streak = ""
        if self.current_user:
            s = self.activity_tracker.get_current_streak(self.current_user)
            if s > 0:
                streak = f"  |  🔥 {s} day streak"
        self.lbl_status.setText(
            f"{dir_name}  |  {total} images  |  Cached: {cached}{complete_tag}{streak}"
        )
        self.lbl_selected_count.setText(
            f"Your selections: {selected} / {total}"
        )

    # ---- State persistence ------------------------------------------------
    def _state_path_for_user(self, username: str) -> str:
        if not self.image_dir or not username:
            return ""
        safe_user = re.sub(r'[^a-z0-9_]', '', username.lower())
        if not safe_user:
            return ""
        filename = STATE_FILE_PREFIX + safe_user + STATE_FILE_SUFFIX
        return os.path.join(self.image_dir, filename)

    def _save_state(self, completed=None):
        path = self._state_path_for_user(self.current_user)
        if not path:
            return
        data = {
            "user": self.current_user,
            "directory": self.image_dir,
            "selected": sorted(self.selected_set),
            "grid_cols": self.spin_cols.value(),
        }
        # Preserve or set completed flag
        if completed is not None:
            data["completed"] = completed
        else:
            # Preserve existing completed flag if present
            if os.path.exists(path):
                try:
                    with open(path, 'r') as f:
                        existing = json.load(f)
                    if "completed" in existing:
                        data["completed"] = existing["completed"]
                except Exception:
                    pass
        try:
            with open(path, 'w') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            print(f"Warning: could not save state: {e}")

    def _is_completed(self) -> bool:
        """Check if current user has marked this directory as complete."""
        if not self.image_dir or not self.current_user:
            return False
        path = self._state_path_for_user(self.current_user)
        if not path or not os.path.exists(path):
            return False
        try:
            with open(path, 'r') as f:
                data = json.load(f)
            return data.get("completed", False)
        except Exception:
            return False

    def _load_state(self):
        path = self._state_path_for_user(self.current_user)
        if not path or not os.path.exists(path):
            return
        try:
            with open(path, 'r') as f:
                data = json.load(f)
            raw = data.get("selected", [])
            self.selected_set = {
                s for s in raw
                if isinstance(s, str) and os.sep not in s and '/' not in s and '..' not in s
            }
            if "grid_cols" in data:
                self.spin_cols.blockSignals(True)
                self.spin_cols.setValue(data["grid_cols"])
                self.spin_cols.blockSignals(False)
        except Exception as e:
            print(f"Warning: could not load state: {e}")

    # ---- Cleanup ----------------------------------------------------------
    def closeEvent(self, event):
        if self.current_user:
            self._save_state()
        if self.preloader and self.preloader.isRunning():
            self.preloader.cancel()
            self.preloader.wait()
        event.accept()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    app.setApplicationName("Image Selector")

    window = ImageSelectorApp()
    window.show()

    # If a directory was passed as CLI argument, load it
    if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]):
        # Use a timer to allow the window to render first
        QTimer.singleShot(100, lambda: window.load_directory(sys.argv[1]))

    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
