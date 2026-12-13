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
