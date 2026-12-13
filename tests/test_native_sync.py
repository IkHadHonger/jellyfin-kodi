import importlib
from pathlib import Path
import sqlite3
import sys
import types
import unittest
from unittest.mock import Mock, patch


def load_kodi():
    # Load the actual SQL writers without requiring a running Kodi interpreter.
    root = Path(__file__).resolve().parents[1] / "jellyfin_kodi"
    with patch.dict(sys.modules):
        for suffix in ("", ".objects", ".objects.kodi"):
            name = "fixture" + suffix
            package = types.ModuleType(name)
            package.__path__ = [str(root.joinpath(*suffix.split(".")))]
            sys.modules[name] = package
        sys.modules["fixture.helper"] = Mock()
        return importlib.import_module("fixture.objects.kodi.kodi").Kodi


Kodi = load_kodi()
LAST = "2026-12-10 10:00:00"
NEW = "2026-12-11 10:00:00"


class NativeSync(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.cur = db.cursor()
        self.cur.executescript("""
            CREATE TABLE files(idFile INTEGER PRIMARY KEY, playCount, lastPlayed);
            CREATE TABLE bookmark(idBookmark INTEGER PRIMARY KEY, idFile,
                timeInSeconds, totalTimeInSeconds, player, type);
            CREATE TABLE art(media_id, media_type, type, url);
            INSERT INTO files VALUES(1,2,'2026-12-10 10:00:00'),(2,NULL,NULL);
            INSERT INTO bookmark VALUES(1,1,223.313,9000,'DVDPlayer',1),
                (2,1,50,9000,'DVDPlayer',0);
        """)
        self.k = Kodi.__new__(Kodi)
        self.k.cursor = self.cur
        Kodi.__init__(self.k)

    def write(self, count, date, pos, event=False, fid=1):
        self.k.add_playstate(fid, count, date, pos, 9000, "DVDPlayer", 1,
                             native=True, event=event)

    def state(self):
        return (self.cur.execute("SELECT * FROM files").fetchall(),
                self.cur.execute("SELECT * FROM bookmark").fetchall())

    def test_scans_are_idempotent(self):
        before = self.state()
        for _ in range(3):
            self.write(None, None, 0)
            self.write(5, NEW, 900)
        self.assertEqual(self.state(), before)

    def test_incomplete_or_stale_events(self):
        before = self.state()
        for date in (None, "bad", LAST, "2024-01-01 01:00:00"):
            self.write(4, date, 15, True)
        self.write(None, NEW, 0, True)
        self.write(2, NEW, None, True)
        self.assertEqual(self.state(), before)

    def test_progress_and_completion_keep_manual_bookmark(self):
        self.write(None, NEW, 450, True)
        self.assertEqual(self.state()[0][0], (1, 2, NEW))
        self.assertEqual(self.state()[1][-1][2], 450)
        self.write(3, "2026-12-12 10:00:00", 0, True)
        self.assertEqual(self.state()[1], [(2, 1, 50, 9000, "DVDPlayer", 0)])

    def test_empty_edition_imports_progress_independently(self):
        self.write(1, NEW, 50, fid=2)
        self.assertEqual(self.state()[0], [(1, 2, LAST), (2, 1, NEW)])
        self.assertEqual(self.state()[1][-1][1:3], (2, 50))

    def test_local_resume_without_timestamp(self):
        self.cur.execute("UPDATE files SET playCount=NULL,lastPlayed=NULL")
        before = self.state()
        self.write(1, NEW, None, True)
        self.assertEqual(self.state(), before)

    def test_non_native_unchanged(self):
        self.k.add_playstate(1, None, None, None, 9000, "DVDPlayer", 1)
        self.assertEqual(self.state()[1], [])

    def test_artwork_fills_gaps_without_replacing_local_images(self):
        for media in ("movie", "videoversion"):
            for key in ("poster", "fanart", "fanart1"):
                self.k.artwork.update("local", 1, media, key)
            for _ in range(2):
                self.k.artwork.add({"Primary": "remote", "Backdrop": ["remote"]},
                                   1, media, preserve=True)
            rows = self.cur.execute("SELECT type,url FROM art WHERE media_type=?", (media,))
            self.assertEqual(dict(rows), dict(poster="local", fanart="local",
                                              fanart1="local", thumb="remote"))
