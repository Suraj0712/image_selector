"""
Unit tests for image_selector core logic.
Run with: python -m pytest tests/ -v
"""
import os
import sys
import json
import tempfile
import shutil
from datetime import date, timedelta
from unittest.mock import patch

import pytest

# Ensure offscreen rendering for CI/headless environments
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PyQt5.QtWidgets import QApplication
from PyQt5.QtGui import QPixmap

# Create QApplication instance (required before any Qt widgets)
app = QApplication.instance() or QApplication(sys.argv)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from image_selector import (
    LRUPixmapCache, ActivityTracker, ImageSelectorApp,
    ImageThumbnail, STATS_FILE
)


# ---------------------------------------------------------------------------
# LRUPixmapCache tests
# ---------------------------------------------------------------------------
class TestLRUPixmapCache:
    def test_put_and_get(self):
        cache = LRUPixmapCache(5)
        pix = QPixmap(10, 10)
        cache.put("a.jpg", pix)
        assert cache.get("a.jpg") is pix

    def test_get_missing_returns_none(self):
        cache = LRUPixmapCache(5)
        assert cache.get("missing.jpg") is None

    def test_eviction_at_capacity(self):
        cache = LRUPixmapCache(3)
        for i in range(5):
            cache.put(f"img{i}.jpg", QPixmap(10, 10))
        # Oldest two should be evicted
        assert len(cache) == 3
        assert cache.get("img0.jpg") is None
        assert cache.get("img1.jpg") is None
        assert cache.get("img2.jpg") is not None
        assert cache.get("img3.jpg") is not None
        assert cache.get("img4.jpg") is not None

    def test_access_refreshes_lru_order(self):
        cache = LRUPixmapCache(3)
        cache.put("a.jpg", QPixmap(10, 10))
        cache.put("b.jpg", QPixmap(10, 10))
        cache.put("c.jpg", QPixmap(10, 10))
        # Access 'a' to make it most recent
        cache.get("a.jpg")
        # Add new item — should evict 'b' (oldest now)
        cache.put("d.jpg", QPixmap(10, 10))
        assert cache.get("b.jpg") is None
        assert cache.get("a.jpg") is not None

    def test_contains(self):
        cache = LRUPixmapCache(5)
        cache.put("x.jpg", QPixmap(10, 10))
        assert "x.jpg" in cache
        assert "y.jpg" not in cache

    def test_clear(self):
        cache = LRUPixmapCache(5)
        cache.put("a.jpg", QPixmap(10, 10))
        cache.put("b.jpg", QPixmap(10, 10))
        cache.clear()
        assert len(cache) == 0
        assert cache.get("a.jpg") is None


# ---------------------------------------------------------------------------
# Username sanitization tests
# ---------------------------------------------------------------------------
class TestUsernameSanitization:
    def setup_method(self):
        self.window = ImageSelectorApp()

    def test_lowercase(self):
        assert self.window._sanitize_username("Suraj") == "suraj"

    def test_strips_whitespace(self):
        assert self.window._sanitize_username("  bob  ") == "bob"

    def test_removes_special_chars(self):
        assert self.window._sanitize_username("hello world!") == "helloworld"

    def test_removes_path_traversal(self):
        assert self.window._sanitize_username("../../etc/passwd") == "etcpasswd"

    def test_allows_underscores(self):
        assert self.window._sanitize_username("bob_123") == "bob_123"

    def test_empty_after_sanitization(self):
        assert self.window._sanitize_username("!!!") == ""
        assert self.window._sanitize_username("") == ""

    def test_preserves_digits(self):
        assert self.window._sanitize_username("user42") == "user42"


# ---------------------------------------------------------------------------
# ActivityTracker tests
# ---------------------------------------------------------------------------
class TestActivityTracker:
    def setup_method(self):
        # Use a temp file for stats
        self.tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self.tmp.close()
        self._orig_stats = STATS_FILE

    def teardown_method(self):
        os.unlink(self.tmp.name)

    @patch('image_selector.STATS_FILE')
    def _make_tracker(self, mock_path):
        mock_path.__str__ = lambda s: self.tmp.name
        # Directly set the file path
        import image_selector
        original = image_selector.STATS_FILE
        image_selector.STATS_FILE = self.tmp.name
        tracker = ActivityTracker()
        image_selector.STATS_FILE = original
        return tracker

    def test_record_selections(self):
        import image_selector
        image_selector.STATS_FILE = self.tmp.name
        tracker = ActivityTracker()

        tracker.record_selections("alice", 5, "/path/to/photos")
        data = tracker.get_user_data("alice")
        assert data["total_selections"] == 5
        today = date.today().isoformat()
        assert today in data["activity"]
        assert data["activity"][today]["selections"] == 5
        assert "photos" in data["activity"][today]["directories"]

        image_selector.STATS_FILE = self._orig_stats

    def test_record_completion(self):
        import image_selector
        image_selector.STATS_FILE = self.tmp.name
        tracker = ActivityTracker()

        tracker.record_completion("alice", "/home/user/vacation")
        data = tracker.get_user_data("alice")
        assert data["total_completions"] == 1
        today = date.today().isoformat()
        assert data["activity"][today]["completions"] == 1
        assert "vacation" in data["activity"][today]["directories"]

        image_selector.STATS_FILE = self._orig_stats

    def test_current_streak_today(self):
        import image_selector
        image_selector.STATS_FILE = self.tmp.name

        # Write fake data with 3 consecutive days ending today
        today = date.today()
        activity = {}
        for i in range(3):
            d = (today - timedelta(days=i)).isoformat()
            activity[d] = {"selections": 1, "completions": 0, "directories": []}
        data = {"testuser": {"activity": activity, "total_completions": 0, "total_selections": 3}}
        with open(self.tmp.name, 'w') as f:
            json.dump(data, f)

        tracker = ActivityTracker()
        assert tracker.get_current_streak("testuser") == 3

        image_selector.STATS_FILE = self._orig_stats

    def test_current_streak_broken(self):
        import image_selector
        image_selector.STATS_FILE = self.tmp.name

        # Activity 3 days ago and 4 days ago, but not yesterday or today
        today = date.today()
        activity = {
            (today - timedelta(days=3)).isoformat(): {"selections": 1, "completions": 0, "directories": []},
            (today - timedelta(days=4)).isoformat(): {"selections": 1, "completions": 0, "directories": []},
        }
        data = {"testuser": {"activity": activity, "total_completions": 0, "total_selections": 2}}
        with open(self.tmp.name, 'w') as f:
            json.dump(data, f)

        tracker = ActivityTracker()
        assert tracker.get_current_streak("testuser") == 0

        image_selector.STATS_FILE = self._orig_stats

    def test_longest_streak(self):
        import image_selector
        image_selector.STATS_FILE = self.tmp.name

        today = date.today()
        activity = {}
        # 5-day streak ending 10 days ago
        for i in range(10, 5, -1):
            d = (today - timedelta(days=i)).isoformat()
            activity[d] = {"selections": 1, "completions": 0, "directories": []}
        # 2-day streak ending today
        for i in range(2):
            d = (today - timedelta(days=i)).isoformat()
            activity[d] = {"selections": 1, "completions": 0, "directories": []}

        data = {"testuser": {"activity": activity, "total_completions": 0, "total_selections": 7}}
        with open(self.tmp.name, 'w') as f:
            json.dump(data, f)

        tracker = ActivityTracker()
        assert tracker.get_longest_streak("testuser") == 5

        image_selector.STATS_FILE = self._orig_stats

    def test_nonexistent_user(self):
        import image_selector
        image_selector.STATS_FILE = self.tmp.name
        tracker = ActivityTracker()
        assert tracker.get_user_data("nobody") == {}
        assert tracker.get_current_streak("nobody") == 0
        assert tracker.get_longest_streak("nobody") == 0
        image_selector.STATS_FILE = self._orig_stats


# ---------------------------------------------------------------------------
# State file path security tests
# ---------------------------------------------------------------------------
class TestStateFileSecurity:
    def setup_method(self):
        self.window = ImageSelectorApp()
        self.window.image_dir = "/tmp/testdir"

    def test_normal_username(self):
        path = self.window._state_path_for_user("suraj")
        assert path == "/tmp/testdir/.image_selector_suraj.json"

    def test_empty_username_returns_empty(self):
        assert self.window._state_path_for_user("") == ""

    def test_special_chars_stripped(self):
        path = self.window._state_path_for_user("../../etc")
        assert path == "/tmp/testdir/.image_selector_etc.json"

    def test_no_image_dir_returns_empty(self):
        self.window.image_dir = ""
        assert self.window._state_path_for_user("suraj") == ""


# ---------------------------------------------------------------------------
# JSON validation tests
# ---------------------------------------------------------------------------
class TestJsonValidation:
    def setup_method(self):
        self.window = ImageSelectorApp()
        self.tmpdir = tempfile.mkdtemp()
        self.window.image_dir = self.tmpdir
        self.window.current_user = "testuser"

    def teardown_method(self):
        shutil.rmtree(self.tmpdir)

    def test_load_state_rejects_path_traversal_entries(self):
        state_path = self.window._state_path_for_user("testuser")
        data = {
            "user": "testuser",
            "selected": ["good.jpg", "../../../etc/passwd", "also/bad.jpg", "fine.png"],
        }
        with open(state_path, 'w') as f:
            json.dump(data, f)

        self.window._load_state()
        assert "good.jpg" in self.window.selected_set
        assert "fine.png" in self.window.selected_set
        assert "../../../etc/passwd" not in self.window.selected_set
        assert "also/bad.jpg" not in self.window.selected_set

    def test_load_state_rejects_non_string_entries(self):
        state_path = self.window._state_path_for_user("testuser")
        data = {
            "user": "testuser",
            "selected": ["valid.jpg", 123, None, ["list"], "ok.png"],
        }
        with open(state_path, 'w') as f:
            json.dump(data, f)

        self.window._load_state()
        assert "valid.jpg" in self.window.selected_set
        assert "ok.png" in self.window.selected_set
        assert len(self.window.selected_set) == 2
