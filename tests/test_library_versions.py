import sqlite3
import sys
import types
import unittest
from pathlib import Path

package = types.ModuleType("native_test_objects")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "jellyfin_kodi" / "objects")]
sys.modules[package.__name__] = package
from native_test_objects.library_versions import reconcile, native_conflict, prefer_disc
from native_test_objects.version_grouping import recover_primary_reference, repair_orphan_versions


class LibraryVersions(unittest.TestCase):
    def test_disc_after_web_uses_own_streams(self):
        from native_test_objects.version_grouping import own_source
        web = dict(Id="a", Path="/a.mkv", MediaStreams=[dict(DvProfile=8)])
        disc = dict(Id="z", Path="/disc", MediaStreams=[dict(DvProfile=7)])
        item = dict(Id="z", Path="/disc", MediaSources=[web, disc])
        self.assertEqual(own_source(item)["MediaSources"], [disc, web])
        self.assertEqual(item["MediaSources"], [web, disc])
        self.assertIsNone(own_source(dict(item, Id="other", Path="/unknown")))

    def test_mediainfo_only_refines_matching_disc(self):
        from native_test_objects.ratings import disc_info
        from unittest.mock import Mock
        vfs = Mock()
        data = (b"<MediaInfo><CompleteName>/film/BDMV/PLAYLIST/00800.mpls</CompleteName>"
                b"<HDR_Format_String>Dolby Vision, 7.6 (MEL)</HDR_Format_String>"
                b"<Format_Commercial>Dolby TrueHD with Dolby Atmos</Format_Commercial></MediaInfo>")
        vfs.File.return_value.size.return_value = len(data)
        vfs.File.return_value.readBytes.return_value = data
        video = [dict(DvProfile=7), dict(DvProfile=8)]
        audio = [dict(Codec="atmos", Channels=8)]
        disc_info(dict(VideoType="BluRay"), "/other", True, video, audio, vfs)
        self.assertNotIn("Profile", audio[0])
        disc_info(dict(VideoType="BluRay"), "/film", True, video, audio, vfs)
        self.assertEqual(video[0]["hdrdetail"], "7MEL")
        self.assertNotIn("hdrdetail", video[1])
        self.assertEqual(audio[0]["Profile"], "TrueHD Atmos")

    def test_tmm_unknown_channels_only_match_unique_language(self):
        from native_test_objects import ratings
        from unittest.mock import patch
        from xml.etree import ElementTree
        root = ElementTree.fromstring('<movie><fileinfo><streamdetails><audio><codec>dtshd_ma</codec>'
                                      '<language>eng</language><channels>0</channels></audio>'
                                      '</streamdetails></fileinfo></movie>')
        eng = dict(Language='eng', Codec='dts', Channels=8)
        with patch.object(ratings, 'read_adjacent_nfos', return_value=[root]):
            def identify(tracks):
                return ratings.collect_bluray_audio(dict(VideoType='BluRay'), '/film', True, tracks)
            self.assertEqual(identify([eng]), {('dts','eng',8): 'dtshd_ma'})
            self.assertEqual(identify([eng, eng]), {})
            self.assertEqual(identify([dict(eng, Language='fra')]), {})

    def test_3d_playlist_repair(self):
        from native_test_objects.version_names import version_label, is_3d_disc
        url = 'bluray://%2Ffilm%203D%2F/BDMV/PLAYLIST/00020.mpls'
        self.assertIn('3D - BDMV', version_label({'Path': url}, {}, {}))
        self.assertFalse(is_3d_disc('/3D/Film (2020) BD/BDMV/index.bdmv'))
        self.assertFalse(is_3d_disc('/Film 3Days/BDMV/index.bdmv'))
        self.v.executescript("""
            ALTER TABLE movie ADD COLUMN c22;
            ALTER TABLE movie ADD COLUMN c23;
            ALTER TABLE videoversiontype ADD COLUMN itemType;
            ALTER TABLE videoversiontype ADD COLUMN owner;
            UPDATE videoversiontype SET itemType=1,name='1080p - SDR - BDMV';
            UPDATE movie SET idFile=22 WHERE idMovie=1;
            UPDATE videoversion SET idMedia=1 WHERE idFile=22;
            UPDATE path SET strPath='/film BD/BDMV/' WHERE idPath=1;
            UPDATE path SET strPath='bluray://%2Ffilm%203D%2F/BDMV/PLAYLIST/' WHERE idPath=2;
            INSERT INTO path VALUES(4,'/film 3D/BDMV/');
            UPDATE files SET strFilename='index.bdmv' WHERE idFile=11;
            UPDATE files SET strFilename='00020.mpls' WHERE idFile=22;
            INSERT INTO videoversiontype VALUES(4,'1080p - SDR - 3D - BDMV',1,1);
        """)
        self.j.execute("UPDATE jellyfin SET kodi_id=1,kodi_fileid=99,kodi_pathid=4 WHERE jellyfin_id='b'")
        for _ in range(2):
            prefer_disc(self.v, 1, self.j)
            self.assertEqual(self.j.execute("SELECT kodi_fileid,kodi_pathid FROM jellyfin WHERE jellyfin_id='b'").fetchone(), (22,2))
            self.assertEqual(self.v.execute("SELECT idFile FROM movie WHERE idMovie=1").fetchone(), (11,))
            self.assertEqual(self.v.execute("SELECT idType FROM videoversion WHERE idFile=22").fetchone(), (4,))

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

    def test_native_default_priority(self):
        self.v.executescript("""
            ALTER TABLE movie ADD COLUMN c22;
            ALTER TABLE movie ADD COLUMN c23;
            UPDATE videoversion SET idMedia=1;
            UPDATE files SET strFilename='film.REMUX.mkv' WHERE idFile=22;
            UPDATE path SET strPath='/c/BDMV/' WHERE idPath=3;
            UPDATE files SET strFilename='index.bdmv' WHERE idFile=33;
        """)
        for label, expected in [('Bonus Disc',22), ('1080p - BDMV',33), ('BDMV',33)]:
            self.v.execute("UPDATE videoversiontype SET name=? WHERE id=3",(label,))
            prefer_disc(self.v,1)
            self.assertEqual(self.v.execute("SELECT idFile FROM movie WHERE idMovie=1").fetchone(),(expected,))
        self.v.executescript("""
            UPDATE path SET strPath='bluray://%2Fb%2F/BDMV/PLAYLIST/' WHERE idPath=2;
            UPDATE files SET strFilename='00807.mpls' WHERE idFile=22;
            UPDATE videoversiontype SET name='Disc 1' WHERE id=2;
            UPDATE videoversiontype SET name='Disc 2' WHERE id=3;
        """)
        prefer_disc(self.v,1)
        self.assertEqual(self.v.execute("SELECT idFile FROM movie WHERE idMovie=1").fetchone(),(22,))

    def test_uhd_disc_beats_hd_playlist_and_rejects_stream_downgrade(self):
        self.v.executescript("""
            ALTER TABLE movie ADD COLUMN c22;
            ALTER TABLE movie ADD COLUMN c23;
            UPDATE videoversion SET idMedia=1 WHERE idFile=22;
            UPDATE path SET strPath='bluray://%2Fa%2F/BDMV/PLAYLIST/' WHERE idPath=1;
            UPDATE path SET strPath='bluray://%2Fb%2F/BDMV/PLAYLIST/' WHERE idPath=2;
            UPDATE files SET strFilename='00800.mpls';
            UPDATE videoversiontype SET name='4K - Blu-ray - MPLS' WHERE id=2;
            CREATE TABLE streamdetails(idFile,iStreamType,iVideoWidth);
            INSERT INTO streamdetails VALUES(22,0,3840);
        """)
        prefer_disc(self.v,1)
        self.assertEqual(self.v.execute("SELECT idFile FROM movie WHERE idMovie=1").fetchone(),(22,))
        self.assertTrue(native_conflict(self.v,1,22,'/b/BDMV/index.bdmv',[{'width':1920}]))
        self.v.execute("UPDATE path SET strPath='/b/BDMV/' WHERE idPath=2")
        self.v.execute("UPDATE files SET strFilename='index.bdmv' WHERE idFile=22")
        self.assertTrue(native_conflict(self.v,1,22,'/b/BDMV/index.bdmv',[{'width':1920}]))
        self.assertFalse(native_conflict(self.v,1,22,'/b/BDMV/index.bdmv',[{'width':3840}]))

    def test_startup_cross_library_once(self):
        self.assertEqual(reconcile(self.v, self.j, None, self.fail), [(1, 2, 3)])
        self.assertEqual(reconcile(self.v, self.j, None, self.fail), [])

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

    def test_release_year_difference_requires_imdb_and_matching_title(self):
        self.v.execute("UPDATE movie SET c07='2025' WHERE idMovie=2")
        self.v.execute("UPDATE uniqueid SET type='tmdb',value='99'")
        self.assertEqual(self.merge(), [])
        self.v.execute("UPDATE uniqueid SET type='imdb',value='tt99'")
        self.v.execute("UPDATE movie SET c07='2026' WHERE idMovie=2")
        self.assertEqual(self.merge(), [])
        self.v.execute("UPDATE movie SET c07='2025' WHERE idMovie=2")
        self.v.executescript("""
            CREATE TABLE rating(media_id,media_type,rating_type,rating,votes);
            INSERT INTO rating VALUES (1,'movie','imdb',8,20),(2,'movie','imdb',7,10);
        """)
        self.assertEqual(self.merge(), [(1,2,3)])
        self.assertEqual(self.v.execute("SELECT rating FROM rating WHERE media_type='videoversion' AND media_id=22").fetchall(), [(7,)])
        self.assertEqual(self.merge(), [])

    def test_disc_recovery_does_not_claim_primary(self):
        self.v.executescript("""
            UPDATE videoversion SET idMedia=1 WHERE idFile=22;
            UPDATE path SET strPath='bluray://%2Fb%2F/' WHERE idPath=2;
            UPDATE files SET strFilename='menu' WHERE idFile=22;
            INSERT INTO path VALUES(4,'/b/BDMV/');
        """)
        self.j.execute("UPDATE jellyfin SET kodi_id=1,kodi_fileid=99,kodi_pathid=4 WHERE jellyfin_id='b'")
        self.assertIsNone(recover_primary_reference(self.v,self.j,'b',(1,99,3)))
        self.assertEqual(recover_primary_reference(self.v,self.j,'b',(1,99,4)), (1,22,2))
        self.assertTrue(native_conflict(self.v,1,None,'/b/BDMV/index.bdmv'))

    def test_shared_file_orphan_preserves_version(self):
        self.v.executescript("""
            ALTER TABLE files ADD COLUMN playCount;
            ALTER TABLE files ADD COLUMN lastPlayed;
            CREATE TABLE bookmark(idFile,timeInSeconds,totalTimeInSeconds,player,type);
            INSERT INTO bookmark VALUES(22,120,3600,'DVDPlayer',1);
            UPDATE videoversion SET idMedia=1 WHERE idFile=22;
        """)
        self.j.execute("UPDATE jellyfin SET kodi_id=1 WHERE kodi_id=2")
        self.v.execute("UPDATE movie SET userrating=9 WHERE idMovie=2")
        self.assertEqual(repair_orphan_versions(self.v,self.j,'Disc'), [])
        self.v.execute("UPDATE movie SET userrating=NULL WHERE idMovie=2")
        self.assertEqual(repair_orphan_versions(self.v,self.j,'Disc'), [(2,1)])
        self.assertEqual(self.v.execute("SELECT idMedia FROM videoversion WHERE idFile=22").fetchall(), [(1,)])
        self.assertEqual(self.v.execute("SELECT timeInSeconds FROM bookmark").fetchall(), [(120,)])
        self.assertEqual(repair_orphan_versions(self.v,self.j,'Disc'), [])
