import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

spec = spec_from_file_location("version_grouping", Path(__file__).resolve().parents[1] / "jellyfin_kodi" / "objects" / "version_grouping.py")
module = module_from_spec(spec)
spec.loader.exec_module(module)


def movie(id, ids, year=2020, **kwargs):
    return dict(Type="Movie", Id=id, Path="/movies/" + id, ProviderIds=ids, ProductionYear=year, **kwargs)


class IdentityGroupingTests(unittest.TestCase):
    def test_tmdb_and_imdb(self):
        a = movie("a", {"Tmdb": "123", "Imdb": "tt123"})
        b = movie("b", {"TMDB": "123"})
        self.assertTrue(module.matching_identity(a, b))
        self.assertEqual(len(module.candidate_groups([a, b])), 1)

    def test_conflict(self):
        a = movie("a", {"Tmdb": "123", "Imdb": "tt123"})
        b = movie("b", {"Tmdb": "123", "Imdb": "tt456"})
        self.assertFalse(module.matching_identity(a, b))

    def test_no_title_only_match(self):
        self.assertFalse(module.matching_identity(movie("a", {}), movie("b", {})))

    def test_extras_and_year(self):
        a = movie("a", {"Imdb": "tt123"})
        self.assertFalse(module.matching_identity(a, movie("b", {"Imdb": "tt123"}, ExtraType="Featurette")))
        self.assertFalse(module.matching_identity(a, movie("b", {"Imdb": "tt123"}, year=2021)))

    def test_ambiguous_bridge(self):
        a = movie("a", {"Tmdb": "123"})
        b = movie("b", {"Tmdb": "123", "Imdb": "tt123"})
        c = movie("c", {"Tmdb": "123", "Imdb": "tt456"})
        self.assertEqual(module.candidate_groups([a, b, c]), [])

    def test_source_for_item(self):
        item = movie("a", {"Tmdb": "123"}, VideoType="BluRay")
        self.assertEqual(module.source_for_item(item)["VideoType"], "BluRay")
        self.assertEqual(module.source_for_item(item)["Id"], "a")

    def test_choose_group(self):
        a = movie("a", {"Tmdb": "123"})
        b = movie("b", {"Tmdb": "123"})
        self.assertEqual(len(module.choose_group([a, b], "b")), 2)
        self.assertEqual(module.choose_group([a, b], "c"), [])

    def test_index_rejects_conflicting_component(self):
        a = movie("a", {"Tmdb": "123"})
        b = movie("b", {"Tmdb": "123", "Imdb": "tt123"})
        c = movie("c", {"Tmdb": "123", "Imdb": "tt456"})
        self.assertEqual(module.IdentityIndex([a, b, c]).get("a"), [])

    def test_index_reuses_group(self):
        a = movie("a", {"Tmdb": "123"})
        b = movie("b", {"Tmdb": "123"})
        index = module.IdentityIndex([a, b])
        self.assertIs(index.get("a"), index.get("b"))

    def test_stale_reference(self):
        import sqlite3
        with sqlite3.connect(":memory:") as db:
            cursor = db.cursor()
            cursor.executescript("CREATE TABLE movie(idMovie INTEGER, idFile INTEGER); CREATE TABLE files(idFile INTEGER); CREATE TABLE videoversion(idMedia INTEGER,idFile INTEGER,media_type TEXT);")
            self.assertFalse(module.valid_reference(cursor, (7, 9)))
            cursor.execute("INSERT INTO movie VALUES (7, 8)")
            cursor.execute("INSERT INTO files VALUES (8)")
            self.assertFalse(module.valid_reference(cursor, (7, 9)))
            self.assertTrue(module.valid_reference(cursor, (7, 8)))
            cursor.execute("INSERT INTO files VALUES (9)")
            cursor.execute("INSERT INTO videoversion VALUES (7, 9, 'movie')")
            self.assertTrue(module.valid_reference(cursor, (7, 9)))

    def test_merge_preserves_file_and_bookmark(self):
        import sqlite3
        with sqlite3.connect(":memory:") as video, sqlite3.connect(":memory:") as jf:
            v, j = video.cursor(), jf.cursor()
            v.executescript("CREATE TABLE movie(idMovie INTEGER,idFile INTEGER,idSet INTEGER); CREATE TABLE files(idFile INTEGER); CREATE TABLE videoversion(idFile INTEGER,idMedia INTEGER,media_type TEXT,itemType INTEGER); CREATE TABLE bookmark(idFile INTEGER, timeInSeconds REAL); INSERT INTO movie VALUES (1,11,NULL),(2,22,NULL); INSERT INTO files VALUES (11),(22); INSERT INTO videoversion VALUES (11,1,'movie',0),(22,2,'movie',0); INSERT INTO bookmark VALUES (22,123);")
            j.executescript("CREATE TABLE jellyfin(jellyfin_id TEXT,kodi_id INTEGER,media_type TEXT,jellyfin_parent_id TEXT); INSERT INTO jellyfin VALUES ('a',1,'movie',NULL),('b',2,'movie',NULL);")
            a = (1,11,0,None,'movie','Movie','lib',None)
            b = (2,22,0,None,'movie','Movie','lib',None)
            self.assertTrue(module.merge_existing_versions(v,j,'a',a,'b',b))
            self.assertEqual(v.execute("SELECT idMovie FROM movie").fetchall(), [(1,)])
            self.assertEqual(v.execute("SELECT idMedia FROM videoversion ORDER BY idFile").fetchall(), [(1,),(1,)])
            self.assertEqual(v.execute("SELECT * FROM bookmark").fetchall(), [(22,123.0)])
            self.assertEqual(j.execute("SELECT kodi_id,jellyfin_parent_id FROM jellyfin WHERE jellyfin_id='b'").fetchone(), (1,'a'))

    def test_collection_merge(self):
        import sqlite3
        for first, second, expected in ((7, 7, True), (None, 7, True), (7, None, True), (7, 8, False)):
            with self.subTest(first=first, second=second), sqlite3.connect(":memory:") as video, sqlite3.connect(":memory:") as jf:
                v, j = video.cursor(), jf.cursor()
                v.executescript("CREATE TABLE movie(idMovie INTEGER,idFile INTEGER,idSet INTEGER); CREATE TABLE sets(idSet INTEGER); INSERT INTO sets VALUES (7),(8); CREATE TABLE files(idFile INTEGER); CREATE TABLE videoversion(idFile INTEGER,idMedia INTEGER,media_type TEXT,itemType INTEGER); CREATE TABLE bookmark(idFile INTEGER,timeInSeconds REAL); INSERT INTO files VALUES (11),(22),(33); INSERT INTO videoversion VALUES (11,1,'movie',0),(22,2,'movie',0),(33,3,'movie',0); INSERT INTO bookmark VALUES (22,123); CREATE TRIGGER delete_version AFTER DELETE ON movie BEGIN DELETE FROM videoversion WHERE idMedia=OLD.idMovie AND media_type='movie'; END;")
                v.executemany("INSERT INTO movie VALUES (?,?,?)", [(1,11,first),(2,22,second),(3,33,7)])
                j.executescript("CREATE TABLE jellyfin(jellyfin_id TEXT,kodi_id INTEGER,media_type TEXT,jellyfin_parent_id TEXT,parent_id INTEGER);")
                j.executemany("INSERT INTO jellyfin VALUES (?,?,'movie',NULL,?)", [('a',1,first),('b',2,second),('c',3,7)])
                a = (1,11,0,first,'movie','Movie','lib',None)
                b = (2,22,0,second,'movie','Movie','lib',None)
                self.assertEqual(module.merge_existing_versions(v,j,'a',a,'b',b), expected)
                if expected:
                    self.assertEqual(v.execute("SELECT idMovie,idSet FROM movie ORDER BY idMovie").fetchall(), [(1,7),(3,7)])
                    self.assertEqual(v.execute("SELECT idFile,idMedia FROM videoversion ORDER BY idFile").fetchall(), [(11,1),(22,1),(33,3)])
                    self.assertEqual(j.execute("SELECT kodi_id,parent_id FROM jellyfin WHERE jellyfin_id='b'").fetchone(), (1,7))
                    self.assertEqual(v.execute("SELECT * FROM bookmark").fetchall(), [(22,123.0)])
                else:
                    self.assertEqual(v.execute("SELECT COUNT(*) FROM movie").fetchone(), (3,))
