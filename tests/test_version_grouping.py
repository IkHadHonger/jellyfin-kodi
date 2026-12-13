import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

spec = spec_from_file_location("version_grouping", Path(__file__).resolve().parents[1] / "jellyfin_kodi" / "objects" / "version_grouping.py")
module = module_from_spec(spec)
spec.loader.exec_module(module)


def movie(id, ids, year=2020, **kwargs):
    return dict(Type="Movie", Id=id, Path="/movies/" + id, ProviderIds=ids, ProductionYear=year, **kwargs)


def named_row(cursor, row):
    from collections import namedtuple
    return namedtuple("Row", [col[0] for col in cursor.description])(*row)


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

    def test_recover_stale_primary_file_reference(self):
        import sqlite3
        with sqlite3.connect(":memory:") as video, sqlite3.connect(":memory:") as jf:
            v, j = video.cursor(), jf.cursor()
            v.executescript("CREATE TABLE movie(idMovie INTEGER,idFile INTEGER); CREATE TABLE files(idFile INTEGER,idPath INTEGER); CREATE TABLE videoversion(idMedia INTEGER,idFile INTEGER,media_type TEXT); INSERT INTO movie VALUES(681,5103); INSERT INTO files VALUES(5103,1315);")
            j.executescript("CREATE TABLE jellyfin(jellyfin_id TEXT,kodi_id INTEGER,kodi_fileid INTEGER,kodi_pathid INTEGER,media_type TEXT); INSERT INTO jellyfin VALUES('alien',681,5102,1314,'movie');")
            j.row_factory = named_row
            ref = (681,5102,1314,None,'movie','Movie','lib',None)
            self.assertEqual(module.recover_primary_reference(v,j,'alien',ref)[:3], (681,5103,1315))
            self.assertEqual(j.execute("SELECT kodi_fileid,kodi_pathid FROM jellyfin").fetchone(), (5103,1315))

    def test_folder_parent_is_not_grouped_movie(self):
        import sqlite3
        with sqlite3.connect(":memory:") as jf:
            j = jf.cursor()
            j.executescript("CREATE TABLE jellyfin(jellyfin_id TEXT,media_type TEXT); INSERT INTO jellyfin VALUES('movie-a','movie');")
            j.row_factory = named_row
            external = (1, 11, 1, None, 'movie', 'Movie', 'lib', 'folder-a')
            grouped = (1, 11, 1, None, 'movie', 'Movie', 'lib', 'movie-a')
            self.assertFalse(module.grouped_reference(j, external))
            self.assertTrue(module.grouped_reference(j, grouped))

    def test_merge_three_existing_versions(self):
        import sqlite3
        with sqlite3.connect(":memory:") as video, sqlite3.connect(":memory:") as jf:
            v, j = video.cursor(), jf.cursor()
            v.executescript("CREATE TABLE movie(idMovie INTEGER,idFile INTEGER,idSet INTEGER); CREATE TABLE files(idFile INTEGER); CREATE TABLE videoversion(idFile INTEGER,idMedia INTEGER,media_type TEXT,itemType INTEGER); CREATE TABLE bookmark(idFile INTEGER,timeInSeconds REAL); INSERT INTO movie VALUES(1,11,NULL),(2,22,NULL),(3,33,NULL); INSERT INTO files VALUES(11),(22),(33); INSERT INTO videoversion VALUES(11,1,'movie',1),(22,2,'movie',1),(33,3,'movie',1); CREATE TRIGGER delete_version AFTER DELETE ON movie BEGIN DELETE FROM videoversion WHERE idMedia=OLD.idMovie AND media_type='movie'; END;")
            j.executescript("CREATE TABLE jellyfin(jellyfin_id TEXT,kodi_id INTEGER,media_type TEXT,jellyfin_parent_id TEXT,parent_id INTEGER); INSERT INTO jellyfin VALUES('a',1,'movie',NULL,NULL),('b',2,'movie',NULL,NULL),('c',3,'movie',NULL,NULL);")
            a=(1,11,0,None,'movie','Movie','lib',None)
            b=(2,22,0,None,'movie','Movie','lib',None)
            c=(3,33,0,None,'movie','Movie','lib',None)
            self.assertTrue(module.merge_existing_versions(v,j,'a',a,'b',b))
            self.assertTrue(module.merge_existing_versions(v,j,'a',a,'c',c))
            self.assertEqual(v.execute("SELECT idFile,idMedia FROM videoversion ORDER BY idFile").fetchall(), [(11,1),(22,1),(33,1)])
            self.assertEqual(j.execute("SELECT kodi_id,jellyfin_parent_id FROM jellyfin ORDER BY jellyfin_id").fetchall(), [(1,None),(1,'a'),(1,'a')])

    def test_merge_preserves_movie_metadata(self):
        import sqlite3
        with sqlite3.connect(":memory:") as video, sqlite3.connect(":memory:") as jf:
            v, j = video.cursor(), jf.cursor()
            v.executescript("""
                CREATE TABLE movie(idMovie INTEGER,idFile INTEGER,idSet INTEGER);
                CREATE TABLE files(idFile INTEGER); CREATE TABLE videoversion(idFile INTEGER,idMedia INTEGER,media_type TEXT,itemType INTEGER);
                CREATE TABLE tag_link(tag_id INTEGER,media_id INTEGER,media_type TEXT,UNIQUE(tag_id,media_type,media_id));
                CREATE TABLE uniqueid(uniqueid_id INTEGER PRIMARY KEY,media_id INTEGER,media_type TEXT,value TEXT,type TEXT);
                CREATE TABLE rating(rating_id INTEGER PRIMARY KEY,media_id INTEGER,media_type TEXT,rating_type TEXT,rating REAL,votes INTEGER);
                CREATE TABLE art(art_id INTEGER PRIMARY KEY,media_id INTEGER,media_type TEXT,type TEXT,url TEXT);
                INSERT INTO movie VALUES(1,11,NULL),(2,22,NULL); INSERT INTO files VALUES(11),(22);
                INSERT INTO videoversion VALUES(11,1,'movie',1),(22,2,'movie',1);
                INSERT INTO tag_link VALUES(7,2,'movie'); INSERT INTO uniqueid VALUES(NULL,2,'movie','tt2','imdb');
                INSERT INTO rating VALUES(NULL,2,'movie','imdb',8.1,100); INSERT INTO art VALUES(NULL,2,'movie','poster','old-poster');
                CREATE TRIGGER delete_movie AFTER DELETE ON movie BEGIN DELETE FROM tag_link WHERE media_id=OLD.idMovie AND media_type='movie'; DELETE FROM uniqueid WHERE media_id=OLD.idMovie AND media_type='movie'; DELETE FROM rating WHERE media_id=OLD.idMovie AND media_type='movie'; DELETE FROM art WHERE media_id=OLD.idMovie AND media_type='movie'; DELETE FROM videoversion WHERE idMedia=OLD.idMovie AND media_type='movie'; END;
            """)
            j.executescript("CREATE TABLE jellyfin(jellyfin_id TEXT,kodi_id INTEGER,media_type TEXT,jellyfin_parent_id TEXT,parent_id INTEGER); INSERT INTO jellyfin VALUES('a',1,'movie',NULL,NULL),('b',2,'movie',NULL,NULL);")
            self.assertTrue(module.merge_existing_versions(v,j,'a',(1,11,0,None,'movie','Movie','lib',None),'b',(2,22,0,None,'movie','Movie','lib',None)))
            self.assertEqual(v.execute("SELECT tag_id,media_id FROM tag_link").fetchall(), [(7,1)])
            self.assertEqual(v.execute("SELECT media_id,type,value FROM uniqueid").fetchall(), [(1,'imdb','tt2')])
            self.assertEqual(v.execute("SELECT media_id,rating_type,rating FROM rating").fetchall(), [(1,'imdb',8.1)])
            self.assertEqual(v.execute("SELECT media_id,type,url FROM art").fetchall(), [(1,'poster','old-poster')])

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

    def test_orphan_duplicate_repair(self):
        import sqlite3
        for conflict in (None, "episode_id_collision", "song_file_collision", "episode_file_reference", "identity", "resume", "collection", "reference", "path", "extra"):
            with self.subTest(conflict=conflict), sqlite3.connect(":memory:") as video, sqlite3.connect(":memory:") as jf:
                v,j=video.cursor(),jf.cursor()
                v.executescript("""
                    CREATE TABLE movie(idMovie INTEGER,idFile INTEGER,idSet INTEGER);
                    CREATE TABLE files(idFile INTEGER,idPath INTEGER,strFilename TEXT,playCount INTEGER,lastPlayed TEXT);
                    CREATE TABLE path(idPath INTEGER,strPath TEXT);
                    CREATE TABLE videoversion(idFile INTEGER,idMedia INTEGER,media_type TEXT,itemType INTEGER);
                    CREATE TABLE uniqueid(media_id INTEGER,media_type TEXT,type TEXT,value TEXT);
                    CREATE TABLE bookmark(idFile INTEGER,timeInSeconds REAL,totalTimeInSeconds REAL,player TEXT,type INTEGER);
                    INSERT INTO movie VALUES (230,230,17),(669,5056,17);
                    INSERT INTO path VALUES (1,'nfs://movies/remux/'),(2,'nfs://movies/disc/BDMV/'),(3,'nfs://movies/disc/BDMV/');
                    INSERT INTO files VALUES (230,1,'film.mkv',4,'2026-08-16'),(5056,2,'index.bdmv',NULL,'2026-12-09'),(5133,3,'index.bdmv',NULL,'2026-12-09');
                    INSERT INTO videoversion VALUES (230,230,'movie',1),(5133,230,'movie',1),(5056,669,'movie',1);
                    INSERT INTO uniqueid VALUES (230,'movie','imdb','tt9218128'),(669,'movie','imdb','tt9218128');
                    CREATE TRIGGER delete_movie AFTER DELETE ON movie BEGIN DELETE FROM videoversion WHERE idMedia=OLD.idMovie AND idFile=OLD.idFile AND media_type='movie'; END;
                """)
                j.executescript("CREATE TABLE jellyfin(kodi_id INTEGER,kodi_fileid INTEGER,media_type TEXT,media_folder TEXT); INSERT INTO jellyfin VALUES (230,230,'movie','lib'),(230,5133,'movie','lib');")
                if conflict=="episode_id_collision": j.execute("INSERT INTO jellyfin VALUES (669,9000,'episode','tv')")
                if conflict=="song_file_collision": j.execute("INSERT INTO jellyfin VALUES (669,5056,'song','music')")
                if conflict=="episode_file_reference": j.execute("INSERT INTO jellyfin VALUES (669,5056,'episode','tv')")
                if conflict=="identity": v.execute("UPDATE uniqueid SET value='tt123' WHERE media_id=669")
                if conflict=="resume": v.execute("INSERT INTO bookmark VALUES (5056,123,500,'VideoPlayer',1)")
                if conflict=="collection": v.execute("UPDATE movie SET idSet=18 WHERE idMovie=669")
                if conflict=="reference": j.execute("INSERT INTO jellyfin VALUES (669,5056,'movie','lib')")
                if conflict=="path": v.execute("UPDATE path SET strPath='nfs://other/' WHERE idPath=2")
                if conflict=="extra": v.execute("INSERT INTO videoversion VALUES (999,669,'movie',2)")
                blocked = conflict not in (None, "episode_id_collision", "song_file_collision")
                messages = []
                self.assertEqual(module.repair_orphan_versions(v,j,'lib', lambda mid, reason: messages.append((mid,reason))), [] if blocked else [(669,230)])
                if blocked and conflict != "reference": self.assertTrue(any(mid == 669 for mid, reason in messages))
                self.assertEqual(v.execute("SELECT COUNT(*) FROM files").fetchone(),(3,))
                self.assertEqual(v.execute("SELECT COUNT(*) FROM movie").fetchone(),(2 if blocked else 1,))
                if not blocked:
                    self.assertEqual(module.repair_orphan_versions(v,j,'lib'),[])
                    self.assertEqual(v.execute("SELECT idFile FROM videoversion ORDER BY idFile").fetchall(),[(230,),(5133,)])
