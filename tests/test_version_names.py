import unittest

from jellyfin_kodi.objects.version_names import version_label, distinct_label


class VersionNamesTest(unittest.TestCase):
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
        self.assertTrue(second.startswith("4K ["))

    def test_missing_metadata(self):
        self.assertEqual(version_label({}, {}, {}), "Standard Edition")
