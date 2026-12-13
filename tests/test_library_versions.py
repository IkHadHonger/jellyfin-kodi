import sqlite3
import sys
import types
import unittest
from pathlib import Path

package = types.ModuleType("native_test_objects")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "jellyfin_kodi" / "objects")]
sys.modules[package.__name__] = package
from native_test_objects.library_versions import reconcile, native_conflict


class LibraryVersions(unittest.TestCase):
    def setUp(self):
        self.v, self.j = [sqlite3.connect(":memory:").cursor() for _ in range(2)]
        self.v.executescript("""
            CREATE TABLE movie(idMovie,idFile,c00,c07,idSet,userrating);
            CREATE TABLE files(idFile,idPath,strFilename);
            CREATE TABLE path(idPath,strPath);
            CREATE TABLE uniqueid(media_id,media_type,type,value);
            CREATE TABLE videoversion(idMedia,idFile,media_type,itemType,idType);
            CREATE TABLE videoversiontype(id,name);
            CREATE TABLE art(media_id,media_type,type,url);
            INSERT INTO movie VALUES(1,11,'Film','2024',NULL,NULL),(2,22,'Film','2024',NULL,NULL),(3,33,'Film','2024',NULL,NULL);
            INSERT INTO path VALUES(1,'/a/'),(2,'/b/'),(3,'/c/');
            INSERT INTO files VALUES(11,1,'a.mkv'),(22,2,'b.mkv'),(33,3,'c.mkv');
            INSERT INTO uniqueid VALUES(1,'movie','imdb','tt99'),(2,'movie','imdb','tt99'),(3,'movie','imdb','tt99');
            INSERT INTO videoversion VALUES(1,11,'movie',1,1),(2,22,'movie',1,2),(3,33,'movie',1,3);
            INSERT INTO videoversiontype VALUES(1,'A'),(2,'B'),(3,'C');
        """)
        self.j.executescript("""
            CREATE TABLE jellyfin(kodi_id,jellyfin_id,kodi_fileid,kodi_pathid,media_folder,parent_id,jellyfin_parent_id,media_type,jellyfin_type);
            INSERT INTO jellyfin VALUES(1,'a',11,1,'Films',NULL,'folder','movie','Movie'),
            (2,'b',22,2,'Disc',NULL,'folder','movie','Movie'),(3,'c',33,3,'Disc',NULL,'folder','movie','Movie');
        """)

    def merge(self):
        return reconcile(self.v, self.j, 'Disc', lambda mid, reason: None)

    def test_partial_group(self):
        self.v.execute("UPDATE videoversion SET idMedia=2 WHERE idFile=33")
        self.v.execute("DELETE FROM movie WHERE idMovie=3")
        self.j.execute("UPDATE jellyfin SET kodi_id=2,jellyfin_parent_id='b' WHERE kodi_id=3")
        self.assertEqual(self.merge(), [(1,2)])
        self.assertEqual(self.j.execute("SELECT kodi_id,media_folder,jellyfin_parent_id FROM jellyfin ORDER BY kodi_fileid").fetchall(),
                         [(1,'Films','folder'),(1,'Disc','a'),(1,'Disc','a')])
        self.assertEqual(self.merge(), [])

    def test_rollback(self):
        self.v.execute("CREATE TRIGGER fail BEFORE DELETE ON movie WHEN old.idMovie=3 BEGIN SELECT RAISE(ABORT,'test'); END")
        self.assertEqual(self.merge(), [])
        self.assertEqual(self.v.execute("SELECT idMedia FROM videoversion").fetchall(), [(1,),(2,),(3,)])
        self.assertEqual(self.j.execute("SELECT kodi_id FROM jellyfin").fetchall(), [(1,),(2,),(3,)])
        self.v.execute("DROP TRIGGER fail")
        self.assertEqual(self.merge(), [(1,2,3)])

    def test_title_conflict(self):
        self.v.execute("UPDATE movie SET c00='Premiere' WHERE idMovie=3")
        self.assertEqual(self.merge(), [])

    def test_playlist_and_remux_guards(self):
        self.v.execute("UPDATE path SET strPath='bluray://smb%3a%2f%2fhost%2fDisc%202%2f/BDMV/PLAYLIST/' WHERE idPath=1")
        self.v.execute("UPDATE files SET strFilename='00800.mpls' WHERE idFile=11")
        self.assertTrue(native_conflict(self.v, 1, None, 'smb://host/Disc 2/BDMV/index.bdmv'))
        self.assertFalse(native_conflict(self.v, 1, None, 'smb://host/Disc 1/BDMV/index.bdmv'))
        self.assertTrue(native_conflict(self.v, 1, 11, '/b/b.mkv'))
        self.assertFalse(native_conflict(self.v, 2, 22, '/b/b.mkv'))

    def test_unmapped_file(self):
        self.j.execute("UPDATE jellyfin SET kodi_fileid=11 WHERE kodi_id=3")
        self.assertEqual(self.merge(), [])
