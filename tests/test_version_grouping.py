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
