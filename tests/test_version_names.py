import unittest

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

# Load the pure helper without importing Kodi runtime modules.
spec = spec_from_file_location("version_names", Path(__file__).resolve().parents[1] / "jellyfin_kodi" / "objects" / "version_names.py")
module = module_from_spec(spec)
spec.loader.exec_module(module)
version_label = module.version_label
distinct_label = module.distinct_label


class VersionNamesTest(unittest.TestCase):
    def test_one_server_source_with_native_discs(self):
        import sqlite3
        with sqlite3.connect(":memory:") as db:
            c = db.cursor()
            c.executescript("""
                CREATE TABLE videoversion(idFile,idMedia,media_type,itemType,idType);
                CREATE TABLE videoversiontype(id,name);
                CREATE TABLE files(idFile,strFilename);
                CREATE TABLE streamdetails(idFile,iStreamType,iVideoWidth);
                CREATE TABLE tag(tag_id,name);
                CREATE TABLE tag_link(tag_id,media_id,media_type);
                INSERT INTO tag VALUES(1,'local'),(2,'Favorite movies');
                INSERT INTO tag_link VALUES(1,18,'movie'),(2,18,'movie');
                INSERT INTO files VALUES(1,'film.mkv'),(2,'00800.mpls'),(3,'index.bdmv');
                INSERT INTO streamdetails VALUES(1,0,3840),(2,0,1920),(3,0,3840),(3,0,0);
                INSERT INTO videoversion VALUES(1,18,'movie',1,1),(2,18,'movie',1,2),(3,18,'movie',1,3);
            """)
            def tags():
                return set(module.grouped_tags(c, 18, 1, ['REMUX'], False))
            self.assertEqual(tags(), {'REMUX','local','Blu-ray','UHD-BD'})
            c.execute("UPDATE videoversion SET itemType=2 WHERE idFile=3")
            self.assertEqual(tags(), {'REMUX','local','Blu-ray'})
            c.execute("UPDATE videoversion SET idMedia=19 WHERE idFile=2")
            self.assertEqual(tags(), {'REMUX'})

    def test_disc_and_remux(self):
        obj = {"Video": [{"width": 3840, "hdrtype": "hdr10"}],
               "Audio": [{"codec": "dtshd_ma", "channels": 6}]}
        self.assertEqual(version_label({"Container": "bluray", "Path": "/films/Tenet/BDMV/index.bdmv"}, {}, obj),
                         "4K - HDR10 - BDMV - DTS-HD MA 5.1")
        self.assertEqual(version_label({"Path": "/films/Tenet.REMUX.mkv"}, {}, obj),
                         "4K - HDR10 - REMUX - DTS-HD MA 5.1")

    def test_dolby_vision(self):
        self.assertEqual(version_label({"Path": "/films/Troy.mkv"}, {},
                         {"Video": [{"width": 3840, "hdrtype": "dolbyvision", "hdrdetail": "7MEL"}]}),
                         "4K - Dolby Vision MEL - MKV")

    def test_duplicates(self):
        used = set()
        first = distinct_label("4K", "a", used)
        second = distinct_label("4K", "b", used)
        self.assertNotEqual(first, second)
        self.assertEqual(second, "4K (2)")

    def test_missing_metadata(self):
        self.assertEqual(version_label({}, {}, {}), "Standard Edition")

    def test_bluray_type_and_resolved_path(self):
        self.assertEqual(version_label({"VideoType": "BluRay"}, {}, {}), "BDMV")
        self.assertEqual(version_label({}, {}, {"Path": "nfs://nas/film/BDMV/", "SourceFilename": "index.bdmv"}), "BDMV")
        self.assertEqual(version_label({"Path": "/films/Troy.mkv"}, {}, {}), "MKV")

    def test_bonus_requires_evidence(self):
        obj = {"Video": [{"width": 1920, "VideoRangeType": "SDR"}]}
        self.assertEqual(version_label({"VideoType": "BluRay", "Path": "/films/Troy/Disc2"}, {}, obj), "Disc 2 - 1080p - SDR - BDMV")
        self.assertEqual(version_label({"VideoType": "BluRay", "Path": "/films/Troy/Extras"}, {}, obj), "Bonus Disc - 1080p - SDR - BDMV")
        self.assertEqual(version_label({"VideoType": "BluRay"}, {}, dict(obj, VersionEdition="Bonus Disc")), "Bonus Disc - 1080p - SDR - BDMV")

    def test_readable_duplicate_details(self):
        used = {"4K"}
        self.assertEqual(distinct_label("4K", "a", used, {"Size": 25000000000}, {"Video": [{"codec": "hevc"}]}), "4K (HEVC, 25.0 GB)")
        self.assertEqual(distinct_label("4K", "b", used, {"Size": 25000000000}, {"Video": [{"codec": "hevc"}]}), "4K (HEVC, 25.0 GB) (2)")

    def test_disc_number_metadata_and_path(self):
        self.assertEqual(version_label({"DiscNumber": 1, "VideoType": "BluRay"}, {}, {}), "Disc 1 - BDMV")
        self.assertEqual(version_label({"Path": "/films/Justice League/Disc 2/BDMV/index.bdmv"}, {}, {}), "Disc 2 - BDMV")
        self.assertEqual(version_label({"VideoType": "BluRay", "RunTimeTicks": 100}, {}, {}), "BDMV")

    def test_edition_tags(self):
        disc = {"VideoType": "BluRay", "Path": "/films/Film/BDMV/index.bdmv"}
        remux = {"Path": "/films/Film.REMUX.mkv", "Tags": ["Dolby Vision Hybrid"]}
        video = {"Video": [{"width": 3840, "hdrtype": "dolbyvision", "hdrdetail": "7FEL"}]}
        self.assertEqual(module.edition_tags(disc, {}, video), {"UHD-BD", "Dolby Vision FEL"})
        self.assertEqual(module.edition_tags(remux, {}, video), {"REMUX", "Dolby Vision Hybrid", "Dolby Vision FEL"})
        self.assertEqual(module.edition_tags(disc, {}, {"Video":[{"width":1920}]}), {"Blu-ray"})
        self.assertEqual(module.edition_tags(dict(disc, ExtraType="BonusDisc"), {}, video), set())
