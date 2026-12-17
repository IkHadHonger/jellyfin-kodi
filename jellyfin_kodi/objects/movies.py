# -*- coding: utf-8 -*-

##################################################################################################

from urllib.parse import urlencode

from .. import downloader as server
from ..database import jellyfin_db, queries as QUEM
from ..helper import (
    api,
    stop,
    validate,
    validate_bluray_dir,
    validate_dvd_dir,
    jellyfin_item,
    values,
    Local,
    settings,
)
from ..helper import LazyLogger
from ..helper.utils import find_library
from ..helper.exceptions import PathValidationException

from .obj import Objects
from .version_grouping import own_source, disc_root
from .ratings import disc_info
from .library_versions import native_conflict, prefer_disc
from .version_names import version_label, distinct_label, edition_tags, grouped_tags
from .version_grouping import eligible, source_for_item, IdentityIndex, valid_reference, recover_primary_reference, grouped_reference, merge_existing_versions
from .ratings import collect_bluray_audio, collect_source_ratings, sync_source_ratings, nfo_candidates, read_adjacent_nfos
from .kodi import Movies as KodiDb, queries as QU

##################################################################################################

LOG = LazyLogger(__name__)

##################################################################################################


class Movies(KodiDb):

    def __init__(self, server, jellyfindb, videodb, direct_path, library=None):

        self.server = server
        self.jellyfin = jellyfindb
        self.video = videodb
        self.direct_path = direct_path

        self.jellyfin_db = jellyfin_db.JellyfinDatabase(jellyfindb.cursor)
        self.objects = Objects()
        self.item_ids = []
        self.library = library
        self.identity_indexes = {}
        self.migrated_file_ids = set()

        KodiDb.__init__(self, videodb.cursor)

    def sync_playstate(self, obj, event=False):
        self.add_playstate(*values(obj, QU.add_bookmark_obj),
                           native=self.direct_path and self.versions_enabled(), event=event)

    def sync_art(self, obj, key, media):
        self.artwork.add(obj["Artwork"], obj[key], media,
                         preserve=self.direct_path and self.versions_enabled())

    @stop
    @jellyfin_item
    def movie(self, item, e_item):
        """If item does not exist, entry will be added.
        If item exists, entry will be updated.
        """
        if self.versions_enabled() and e_item and not valid_reference(self.cursor, e_item):
            e_item = recover_primary_reference(
                self.cursor, self.jellyfin_db.cursor, item["Id"], e_item)
            if e_item is None:
                LOG.warning("No unique free native version for %s", item["Id"])
                return
        if self.versions_enabled() and e_item and not valid_reference(self.cursor, e_item):
            # Do not reuse stale Kodi IDs: another movie may have acquired them.
            LOG.info("Discarding stale mapping for %s", item["Id"])
            self.jellyfin_db.remove_item(item["Id"])
            e_item = None
        if self.direct_path and self.versions_enabled() and settings("autoGroupVersions") == "true":
            if e_item and not self.check_movie_file_primary(e_item[0], e_item[1]):
                # The server primary may be a secondary Kodi file (manual grouping).
                # Never write that file's path and playstate to Kodi's primary.
                return
            item, skip = self.auto_group_item(item, e_item)
            if skip:
                return
        server_address = self.server.auth.get_server_info(self.server.auth.server_id)[
            "address"
        ]
        if self.direct_path and self.versions_enabled():
            item = own_source(item)
            if item is None:
                LOG.warning("Skipping ambiguous native sources")
                return
        API = api.API(item, server_address)
        obj = self.objects.map(item, "Movie")
        update = True

        try:
            obj["MovieId"] = e_item[0]
            obj["FileId"] = e_item[1]
            obj["PathId"] = e_item[2]
            obj["LibraryId"] = e_item[6]
            obj["LibraryName"] = self.jellyfin_db.get_view_name(obj["LibraryId"])

            if self.versions_enabled():
                # Only process primary movie files, not versions and extras; those are processed in add_versions.
                if self.get(*values(obj, QU.get_movie_obj)) is not None and not self.check_movie_file_primary(obj["MovieId"], obj["FileId"]):
                    # A manually grouped secondary can still be the server primary.
                    if e_item[7] and any(s.get("Id") == e_item[7] for s in (item.get("MediaSources") or []) if isinstance(s, dict)):
                        return
                    self.cursor.execute("SELECT idFile FROM movie WHERE idMovie = ?", (obj["MovieId"],))
                    obj["FileId"] = self.cursor.fetchone()[0]
                    self.cursor.execute("SELECT idPath FROM files WHERE idFile = ?", (obj["FileId"],))
                    row = self.cursor.fetchone()
                    if row:
                        obj["PathId"] = row[0]
        except TypeError:
            update = False
            LOG.debug("MovieId %s not found", obj["Id"])

            library = self.library or find_library(self.server, item)
            if not library:
                # This item doesn't belong to a whitelisted library
                return

            obj["MovieId"] = self.create_entry()
            obj["LibraryId"] = library["Id"]
            obj["LibraryName"] = library["Name"]
        else:
            if self.get(*values(obj, QU.get_movie_obj)) is None:

                update = False
                LOG.info(
                    "MovieId %s missing from kodi. repairing the entry.", obj["MovieId"]
                )

        obj["Path"] = API.get_file_path(obj["Path"])
        source_ratings = collect_source_ratings(
            item, obj["Path"], "movie", self.direct_path
        )
        obj["Genres"] = obj["Genres"] or []
        obj["Studios"] = [
            API.validate_studio(studio) for studio in (obj["Studios"] or [])
        ]
        obj["People"] = obj["People"] or []
        obj["Genre"] = " / ".join(obj["Genres"])
        obj["Writers"] = " / ".join(obj["Writers"] or [])
        obj["Directors"] = " / ".join(obj["Directors"] or [])
        obj["Plot"] = API.get_overview(obj["Plot"])
        obj["Mpaa"] = API.get_mpaa(obj["Mpaa"])
        obj["Resume"] = API.adjust_resume((obj["Resume"] or 0) / 10000000.0)
        obj["Runtime"] = round(float((obj["Runtime"] or 0) / 10000000.0), 6)
        obj["People"] = API.get_people_artwork(obj["People"])
        obj["DateAdded"] = Local(obj["DateAdded"]).split(".")[0].replace("T", " ")
        obj["DatePlayed"] = (
            None
            if not obj["DatePlayed"]
            else Local(obj["DatePlayed"]).split(".")[0].replace("T", " ")
        )
        obj["PlayCount"] = API.get_playcount(obj["Played"], obj["PlayCount"])
        obj["Artwork"] = API.get_all_artwork(self.objects.map(item, "Artwork"))
        obj["Video"] = API.video_streams(obj["Video"] or [], obj["Container"])
        audio = obj["Audio"] or []
        disc_audio = (
            collect_bluray_audio(item, obj["Path"], self.direct_path, audio)
            if any(
                (track.get("Codec") or "").lower() in ("atmos", "dts")
                for track in audio
            )
            else None
        )
        disc_info(item, obj["Path"], self.direct_path, obj["Video"], audio)
        obj["Audio"] = API.audio_streams(audio, disc_audio)
        obj["Streams"] = API.media_streams(obj["Video"], obj["Audio"], obj["Subtitles"])
        if obj["Premiere"] is not None:
            obj["Premiere"] = str(obj["Premiere"]).split("T")[0]

        obj["VersionSourcePath"] = obj["Path"]
        self.get_path_filename(obj)
        if (update and self.direct_path and self.versions_enabled() and item.get("ParentId")
                and self.check_movie_file_primary(obj["MovieId"], obj["FileId"])):
            self.jellyfin_db.cursor.execute("""
                UPDATE jellyfin SET jellyfin_parent_id=?
                WHERE jellyfin_id=? AND kodi_id=? AND kodi_fileid=? AND media_type='movie'
                AND EXISTS (SELECT 1 FROM jellyfin b WHERE b.jellyfin_id=jellyfin.jellyfin_parent_id
                            AND b.jellyfin_parent_id=jellyfin.jellyfin_id AND b.kodi_id=jellyfin.kodi_id
                            AND b.media_type='movie' AND b.jellyfin_id<>?)""",
                (item["ParentId"], obj["Id"], obj["MovieId"], obj["FileId"], item["ParentId"]))
        if (update and self.direct_path and self.versions_enabled()
                and native_conflict(self.cursor, obj["MovieId"], obj["FileId"], obj["Path"] + obj["Filename"], obj["Video"])):
            self.refresh_playlist(item, obj)
            return
        self.trailer(obj)

        if obj["Countries"]:
            self.add_countries(*values(obj, QU.update_country_obj))

        tags = list(obj["Tags"] or [])
        tags.append(obj["LibraryName"])

        if obj["Favorite"]:
            tags.append("Favorite movies")

        obj["Tags"] = tags
        obj["media_sources"] = item.get("MediaSources") or []
        primary_source = next((s for s in obj["media_sources"] if isinstance(s, dict) and s.get("Id") == obj["Id"]), {})
        self.used_version_labels = set()
        obj["VersionLabel"] = self.make_version_label(item, primary_source, obj) if self.versions_enabled() and len(obj["media_sources"]) > 1 else None

        if update:
            self.movie_update(obj)
        else:
            self.movie_add(obj)

        sync_source_ratings(self.cursor, obj["MovieId"], "movie", source_ratings)

        self.update_path(*values(obj, QU.update_path_movie_obj))
        self.update_file(*values(obj, QU.update_file_obj))
        # Preserve local tags on grouped movies. Favorite state stays server-driven.
        if self.versions_enabled():
            obj["Tags"] = grouped_tags(self.cursor, obj["MovieId"], self.itemtype,
                                       obj["Tags"], len(obj["media_sources"]) > 1)
        self.add_tags(*values(obj, QU.add_tags_movie_obj))
        self.add_genres(*values(obj, QU.add_genres_movie_obj))
        self.add_studios(*values(obj, QU.add_studios_movie_obj))
        self.sync_playstate(obj)
        self.add_people(*values(obj, QU.add_people_movie_obj))
        self.add_streams(*values(obj, QU.add_streams_obj))
        self.sync_art(obj, "MovieId", "movie")
        self.item_ids.append(obj["Id"])
        if self.versions_enabled():
            if obj["VersionLabel"]:
                obj["VideoVersionItemType"] = self.itemtype
                obj["VideoVersionTypeId"] = self.get_or_create_videoversiontype(obj["VersionLabel"], obj["SourceFilename"], explicit=True)
                self.update_videoversion(*values(obj, QU.update_video_version_obj))
            self.sync_art(obj, "FileId", "videoversion")
            self.current_file_ids = {obj["FileId"]}
            for tag in edition_tags(item, primary_source, obj):
                self.get_tag(tag, obj["MovieId"], "movie")
            complete = self.add_versions(API, obj)
            if settings("useExtras") == "true":
                complete = self.add_versions(API, obj, True) and complete
            if complete:
                self.cleanup_versions(obj)
            if self.direct_path:
                prefer_disc(self.cursor, obj["MovieId"], self.jellyfin_db.cursor)

        return not update

    def refresh_playlist(self, item, obj):
        root = disc_root(obj["Path"] + obj["Filename"])
        if not root or not obj["Video"] or not obj["Audio"] or not obj["Runtime"]:
            return
        mid, fid = obj["MovieId"], obj["FileId"]
        row = self.cursor.execute("""
            SELECT p.strPath||f.strFilename,t.name,
                   (SELECT MAX(iVideoWidth) FROM streamdetails WHERE idFile=f.idFile)
            FROM videoversion v JOIN files f USING(idFile) JOIN path p USING(idPath)
            JOIN videoversiontype t ON t.id=v.idType
            WHERE v.idMedia=? AND v.idFile=? AND v.media_type='movie' AND v.itemType=1
            """, (mid, fid)).fetchone()
        if not row or not row[0].startswith("bluray://") or disc_root(row[0]) != root:
            return
        if not (row[1] or "").startswith("4K - ") or (row[2] or 0) < 3000:
            return
        video = obj["Video"][0]
        if (video.get("width") or 0) < 3000 or video.get("hdrdetail") not in ("7MEL", "7FEL"):
            return
        if not any(t.get("codec") == "truehd_atmos" for t in obj["Audio"]):
            return
        self.used_version_labels = set()
        label = self.make_version_label(item, item["MediaSources"][0], obj)
        if label == row[1] or "BDMV" not in label.split(" - "):
            return
        typ = self.get_or_create_videoversiontype(label, obj["SourceFilename"], explicit=True)
        self.cursor.execute("UPDATE videoversion SET idType=? WHERE idMedia=? AND idFile=? AND media_type='movie'",
                            (typ, mid, fid))
        self.add_streams(*values(obj, QU.add_streams_obj))
        LOG.info("Restored native playlist streams for file %s", fid)

    def auto_group_item(self, item, reference):
        """Use a single library snapshot per worker; preserve existing live entries."""
        if not eligible(item):
            return item, False
        if (reference and grouped_reference(self.jellyfin_db.cursor, reference)
                and valid_reference(self.cursor, reference)
                and not self.check_movie_file_primary(reference[0], reference[1])):
            return item, True
        if len(item.get("MediaSources") or []) > 1:
            return item, False
        library_id = reference[6] if reference else (self.library or find_library(self.server, item)).get("Id")
        if not library_id:
            return item, False
        if library_id not in self.identity_indexes:
            try:
                snapshot = {}
                expected = None
                for page in server.get_items(library_id, "Movie", False):
                    expected = page.get("TotalRecordCount")
                    for candidate in page.get("Items", []):
                        if isinstance(candidate, dict) and candidate.get("Id"):
                            snapshot[candidate["Id"]] = candidate
                self.identity_indexes[library_id] = (
                    IdentityIndex(snapshot.values()) if expected is not None and len(snapshot) == expected else IdentityIndex([])
                )
            except Exception as error:
                LOG.warning("Identity index failed; preserving existing movies: %s", error)
                self.identity_indexes[library_id] = IdentityIndex([])
        group = self.identity_indexes[library_id].get(item["Id"])
        if not group or any(len(candidate.get("MediaSources") or []) > 1 for candidate in group):
            return item, False
        references = {}
        for candidate in group:
            candidate_id = candidate["Id"]
            row = self.jellyfin_db.get_item_by_id(candidate_id)
            original = row
            row = recover_primary_reference(
                self.cursor, self.jellyfin_db.cursor, candidate_id, row)
            if original and row is None:
                return item, True
            references[candidate_id] = row if valid_reference(self.cursor, row) else None
        existing = {row[0] for row in references.values() if row is not None}
        if len(existing) > 1:
            if settings("mergeExistingVersions") != "true" or len(existing) != len(group):
                return item, False
            ordered = sorted(group, key=lambda candidate: references[candidate["Id"]][0])
            primary = ordered[0]
            primary_ref = references[primary["Id"]]
            for secondary in ordered[1:]:
                secondary_ref = references[secondary["Id"]]
                try:
                    if not merge_existing_versions(self.cursor, self.jellyfin_db.cursor,
                                                   primary["Id"], primary_ref,
                                                   secondary["Id"], secondary_ref):
                        return item, False
                except Exception as error:
                    LOG.warning("Existing version migration rolled back: %s", error)
                    return item, False
                self.migrated_file_ids.add(secondary_ref[1])
                LOG.info("Merged standalone movie versions %s and %s", primary["Id"], secondary["Id"])
            if item["Id"] != primary["Id"]:
                self.movie(primary)
                return item, True
            for secondary in ordered[1:]:
                references[secondary["Id"]] = self.jellyfin_db.get_item_by_id(secondary["Id"])
        primary = next((candidate for candidate in group if references[candidate["Id"]] and
                        self.check_movie_file_primary(references[candidate["Id"]][0], references[candidate["Id"]][1])), item)
        if primary["Id"] != item["Id"]:
            if reference is not None:
                return item, False
            self.movie(primary)
            mapped = self.jellyfin_db.get_item_by_id(item["Id"])
            return item, bool(mapped and mapped[7] == primary["Id"] and valid_reference(self.cursor, mapped))
        merged = dict(item)
        merged["MediaSources"] = [source_for_item(item)] + [
            source_for_item(candidate) for candidate in group if candidate["Id"] != item["Id"]]
        return merged, False

    def make_version_label(self, item, source, obj):
        """Read optional identity-checked edition metadata, without changing playback."""
        path = obj.get("VersionSourcePath") or ""
        if self.direct_path:
            bluray = item.get("VideoType") == "BluRay" or str(obj.get("SourceFilename") or "").lower() == "index.bdmv"
            candidates = nfo_candidates(path, "movie", True, bluray=bluray)
            for root in read_adjacent_nfos(item, "movie", candidates):
                edition = root.findtext("edition") or root.findtext("version")
                disc = root.findtext("discnumber") or root.findtext("disc")
                if edition:
                    obj["VersionEdition"] = edition.strip()
                if disc:
                    obj["VersionDiscNumber"] = disc.strip()
                if edition or disc:
                    break
        return distinct_label(version_label(item, source, obj), obj["Id"], self.used_version_labels, source, obj)

    def add_versions(self, API, obj, extra=False):
        """Add all additional media sources as Kodi versions."""
        if not self.versions_enabled() or (extra and settings("useExtras") != "true"):
            return True

        sources = self.server.jellyfin.get_extras(obj["Id"]) if extra else obj["media_sources"]
        if not isinstance(sources, list) or (not extra and not sources):
            return False
        complete = True
        for source in sources:
            if not isinstance(source, dict) or not source.get("Id"):
                complete = False
                continue
            if obj["Id"] == source["Id"]:
                # Found primary version, so skip
                continue

            # Extras already in the right format from get_extras, but versions need to be pulled
            jfitem = source if extra else self.server.jellyfin.get_item(source["Id"])
            if not isinstance(jfitem, dict) or not jfitem.get("Id") or not jfitem.get("Path"):
                complete = False
                continue
            if not extra and self.direct_path:
                jfitem = own_source(jfitem) if jfitem["Id"] == source["Id"] else None
                if jfitem is None:
                    complete = False
                    continue
            version_api = api.API(jfitem, API.server)
            version = self.objects.map(jfitem, "Movie")
            version["MovieId"] = obj["MovieId"]
            previous = self.jellyfin_db.get_item_by_id(version["Id"])
            version["LibraryId"] = (previous[6] if previous and previous[0] == obj["MovieId"]
                                    and previous[6] else obj["LibraryId"])
            version["JellyfinParentId"] = obj["Id"]

            # Version specific metadata
            version["DateAdded"] = Local(version["DateAdded"]).split(".")[0].replace("T", " ")
            version["Resume"] = version_api.adjust_resume((version["Resume"] or 0) / 10000000.0)
            version["Runtime"] = round(float((version["Runtime"] or 0) / 10000000.0), 6)
            version["PlayCount"] = version_api.get_playcount(version["Played"], version["PlayCount"])
            if self.direct_path and version.get("DatePlayed"):
                version["DatePlayed"] = Local(version["DatePlayed"]).split(".")[0].replace("T", " ")
            version["Video"] = version_api.video_streams(version["Video"] or [], version["Container"])
            audio = version["Audio"] or []
            disc_audio = (
                collect_bluray_audio(jfitem, version_api.get_file_path(version["Path"]), self.direct_path, audio)
                if any((track.get("Codec") or "").lower() in ("atmos", "dts") for track in audio)
                else None
            )
            disc_info(jfitem, version_api.get_file_path(version["Path"]), self.direct_path, version["Video"], audio)
            version["Audio"] = version_api.audio_streams(audio, disc_audio)
            version["Streams"] = version_api.media_streams(version["Video"], version["Audio"], version["Subtitles"])
            version["Artwork"] = version_api.get_all_artwork(self.objects.map(jfitem, "Artwork"))
            if version["DatePlayed"]:
                version["DatePlayed"] = Local(version["DatePlayed"]).split(".")[0].replace("T", " ")

            version["Path"] = version_api.get_file_path(version["Path"])
            version["VersionSourcePath"] = version["Path"]
            self.get_path_filename(version)
            if (not extra and self.direct_path and native_conflict(
                    self.cursor, obj["MovieId"], previous[1] if previous and previous[0] == obj["MovieId"] else None,
                    version["Path"] + version["Filename"], version["Video"])):
                complete = False
                continue
            version["PathId"] = self.add_path(*values(version, QU.add_path_obj))

            # Find the correct version name for this source
            label = self.make_version_label(jfitem, source, version) if not extra else source.get("Name")
            version_type_id = self.get_or_create_videoversiontype(label, version["SourceFilename"], extra, explicit=not extra)
            version["VideoVersionTypeId"] = version_type_id
            version["VideoVersionItemType"] = self.itemtype + 1 if extra else self.itemtype

            version["FileId"] = self.get_file(*values(version, QU.get_file_obj))
            if version["FileId"]:
                # Version already exists
                if self.check_videoversion(*values(version, QU.count_video_version_obj)) == 0:
                    self.update_videoversion(*values(version, QU.update_video_version_obj))
            else:
                # Add the version file and version type
                version["FileId"] = self.add_file(*values(version, QU.add_file_obj))
                self.add_videoversion(*values(version, QU.add_video_version_obj))
            self.jellyfin_db.add_reference(*values(version, QUEM.add_reference_movie_obj))
            self.cursor.execute("SELECT idSet FROM movie WHERE idMovie = ?", (obj["MovieId"],))
            membership = self.cursor.fetchone()
            if membership and membership[0] not in (None, 0, -1):
                self.jellyfin_db.update_parent_id(membership[0], version["Id"])
            if not extra:
                for tag in edition_tags(jfitem, source, version):
                    self.get_tag(tag, obj["MovieId"], "movie")
            self.current_file_ids.add(version["FileId"])
            self.item_ids.append(version["Id"])

            self.update_file(*values(version, QU.update_file_obj))
            if version["FileId"] not in self.migrated_file_ids:
                self.sync_playstate(version)
            self.add_streams(*values(version, QU.add_streams_obj))
            self.sync_art(version, "FileId", "videoversion")
        return complete

    def cleanup_versions(self, obj):
        """Cleanup versions that are no longer in Jellyfin"""
        versions = self.get_videoversions(obj["MovieId"])
        for row in versions:
            type_id = row[0]
            file_id = row[1]
            if file_id not in self.current_file_ids:
                item_id = self.jellyfin_db.get_item_by_file_id(file_id, "movie")
                if not item_id or item_id == obj["Id"]:
                    continue  # Preserve manually managed or ambiguous files.
                self.jellyfin_db.cursor.execute(QUEM.get_item, (item_id,))
                reference = self.jellyfin_db.cursor.fetchone()
                if reference and reference[7] == obj["Id"]:
                    if reference[6] != obj["LibraryId"] or settings("autoGroupVersions") == "true":
                        continue
                    self.delete_video_version(file_id, type_id)
                    self.jellyfin_db.remove_item(item_id)

    def movie_add(self, obj):
        """Add object to kodi."""
        obj["RatingId"] = self.create_entry_rating()
        self.add_ratings(*values(obj, QU.add_rating_movie_obj))

        obj["Unique"] = self.create_entry_unique_id()
        self.add_unique_id(*values(obj, QU.add_unique_id_movie_obj))

        obj["PathId"] = self.add_path(*values(obj, QU.add_path_obj))
        obj["FileId"] = self.add_file(*values(obj, QU.add_file_obj))
        obj["VideoVersionItemType"] = self.itemtype

        version_name = None
        for source in obj["media_sources"]:
            # First media source isn't always the main version, so find the correct version name for the primary
            if obj["Id"] == source["Id"]:
                version_name = source.get("Name")
                break
        version_type_id = self.get_or_create_videoversiontype(obj["VersionLabel"] or version_name, obj["SourceFilename"], explicit=bool(obj["VersionLabel"]))
        obj["VideoVersionTypeId"] = version_type_id

        self.add(*values(obj, QU.add_movie_obj))
        self.add_videoversion(*values(obj, QU.add_video_version_obj))
        self.jellyfin_db.add_reference(*values(obj, QUEM.add_reference_movie_obj))
        LOG.debug(
            "ADD movie [%s/%s/%s] %s: %s",
            obj["PathId"],
            obj["FileId"],
            obj["MovieId"],
            obj["Id"],
            obj["Title"],
        )

    def movie_update(self, obj):
        """Update object to kodi."""
        obj["RatingId"] = self.get_rating_id(*values(obj, QU.get_rating_movie_obj))
        if obj["RatingId"] is None:
            obj["RatingId"] = self.create_entry_rating()
            self.add_ratings(*values(obj, QU.add_rating_movie_obj))
        else:
            self.update_ratings(*values(obj, QU.update_rating_movie_obj))

        obj["Unique"] = self.get_unique_id(*values(obj, QU.get_unique_id_movie_obj))
        self.update_unique_id(*values(obj, QU.update_unique_id_movie_obj))

        self.update(*values(obj, QU.update_movie_obj))
        self.jellyfin_db.update_reference(*values(obj, QUEM.update_reference_obj))
        LOG.debug(
            "UPDATE movie [%s/%s/%s] %s: %s",
            obj["PathId"],
            obj["FileId"],
            obj["MovieId"],
            obj["Id"],
            obj["Title"],
        )

    def trailer(self, obj):

        try:
            if obj["LocalTrailer"]:

                trailer = self.server.jellyfin.get_local_trailers(obj["Id"])
                obj["Trailer"] = (
                    "plugin://plugin.video.jellyfin/trailer?id=%s&mode=play"
                    % trailer[0]["Id"]
                )

            elif obj["Trailer"]:
                obj["Trailer"] = (
                    "plugin://plugin.video.youtube/play/?video_id=%s"
                    % obj["Trailer"].rsplit("=", 1)[1]
                )
        except Exception as error:

            LOG.exception("Failed to get trailer for movie %s: %s", obj["Id"], error)
            obj["Trailer"] = None

    def get_path_filename(self, obj):
        """Get the path and filename and build it into protocol://path"""
        obj["Filename"] = (
            obj["Path"].rsplit("\\", 1)[1]
            if "\\" in obj["Path"]
            else obj["Path"].rsplit("/", 1)[1]
        )
        obj["SourceFilename"] = obj["Filename"]

        if self.direct_path:

            if not validate(obj["Path"]):
                raise PathValidationException("Failed to validate path. User stopped.")

            obj["Path"] = obj["Path"][:-len(obj["Filename"])] if obj["Filename"] else obj["Path"]

            sl = "\\" if "\\" in obj["Path"] else "/"
            """check dvd directories and point it to ./VIDEO_TS/VIDEO_TS.IFO"""
            if validate_dvd_dir(obj["Path"] + obj["Filename"]):
                obj["Path"] = obj["Path"] + obj["Filename"] + sl + "VIDEO_TS" + sl
                obj["Filename"] = "VIDEO_TS.IFO"
                LOG.debug("DVD directory %s", obj["Path"])

            """check bluray directories and point it to ./BDMV/index.bdmv"""
            if validate_bluray_dir(obj["Path"] + obj["Filename"]):
                obj["Path"] = obj["Path"] + obj["Filename"] + sl + "BDMV" + sl
                obj["Filename"] = "index.bdmv"
                LOG.debug("Bluray directory %s", obj["Path"])

            obj["SourceFilename"] = obj["Filename"]
        else:
            obj["Path"] = "plugin://plugin.video.jellyfin/%s/" % obj["LibraryId"]
            params = {
                "filename": obj["Filename"],
                "id": obj["Id"],
                "dbid": obj["MovieId"],
                "mode": "play",
            }
            obj["Filename"] = "%s?%s" % (obj["Path"], urlencode(params))

    @stop
    @jellyfin_item
    def boxset(self, item, e_item):
        """If item does not exist, entry will be added.
        If item exists, entry will be updated.

        Process movies inside boxset.
        Process removals from boxset.
        """
        server_address = self.server.auth.get_server_info(self.server.auth.server_id)[
            "address"
        ]
        API = api.API(item, server_address)
        obj = self.objects.map(item, "Boxset")

        obj["Overview"] = API.get_overview(obj["Overview"])

        try:
            obj["SetId"] = e_item[0]
            self.update_boxset(*values(obj, QU.update_set_obj))
        except TypeError:
            LOG.debug("SetId %s not found", obj["Id"])
            obj["SetId"] = self.add_boxset(*values(obj, QU.add_set_obj))

        self.boxset_current(obj)
        obj["Artwork"] = API.get_all_artwork(self.objects.map(item, "Artwork"))

        for movie in obj["Current"]:

            temp_obj = dict(obj)
            temp_obj["Movie"] = movie
            temp_obj["MovieId"] = obj["Current"][temp_obj["Movie"]]
            if temp_obj["MovieId"] not in obj["RetainedMovieIds"]:
                self.remove_from_boxset(*values(temp_obj, QU.delete_movie_set_obj))
            self.jellyfin_db.update_parent_id(
                *values(temp_obj, QUEM.delete_parent_boxset_obj)
            )
            LOG.debug(
                "DELETE from boxset [%s] %s: %s",
                temp_obj["SetId"],
                temp_obj["Title"],
                temp_obj["MovieId"],
            )

        self.artwork.add(obj["Artwork"], obj["SetId"], "set")
        self.jellyfin_db.add_reference(*values(obj, QUEM.add_reference_boxset_obj))
        LOG.debug("UPDATE boxset [%s] %s", obj["SetId"], obj["Title"])

    def boxset_current(self, obj):
        """Add or removes movies based on the current movies found in the boxset."""
        try:
            current = self.jellyfin_db.get_item_id_by_parent_id(
                *values(obj, QUEM.get_item_id_by_parent_boxset_obj)
            )
            movies = dict(current)
        except ValueError:
            movies = {}

        obj["Current"] = movies
        obj["RetainedMovieIds"] = set()

        for all_movies in server.get_movies_by_boxset(obj["Id"]):
            for movie in all_movies["Items"]:

                temp_obj = dict(obj)
                temp_obj["Title"] = movie["Name"]
                temp_obj["Id"] = movie["Id"]

                try:
                    temp_obj["MovieId"] = self.jellyfin_db.get_item_by_id(
                        *values(temp_obj, QUEM.get_item_obj)
                    )[0]
                except TypeError:
                    LOG.info("Failed to process %s to boxset.", temp_obj["Title"])

                    continue

                obj["RetainedMovieIds"].add(temp_obj["MovieId"])
                if temp_obj["Id"] not in obj["Current"]:

                    self.set_boxset(*values(temp_obj, QU.update_movie_set_obj))
                    self.jellyfin_db.update_parent_id(
                        *values(temp_obj, QUEM.update_parent_movie_obj)
                    )
                    LOG.debug(
                        "ADD to boxset [%s/%s] %s: %s to boxset",
                        temp_obj["SetId"],
                        temp_obj["MovieId"],
                        temp_obj["Title"],
                        temp_obj["Id"],
                    )
                else:
                    obj["Current"].pop(temp_obj["Id"])

    def boxsets_reset(self):
        """Special function to remove all existing boxsets."""
        boxsets = self.jellyfin_db.get_items_by_media("set")
        for boxset in boxsets:
            self.remove(boxset[0])

    @stop
    @jellyfin_item
    def userdata(self, item, e_item):
        """This updates: Favorite, LastPlayedDate, Playcount, PlaybackPositionTicks
        Poster with progress bar
        """
        server_address = self.server.auth.get_server_info(self.server.auth.server_id)[
            "address"
        ]
        API = api.API(item, server_address)
        obj = self.objects.map(item, "MovieUserData")

        try:
            obj["MovieId"] = e_item[0]
            obj["FileId"] = e_item[1]
        except TypeError:
            return

        obj["Resume"] = API.adjust_resume((obj["Resume"] or 0) / 10000000.0)
        obj["Runtime"] = round(float((obj["Runtime"] or 0) / 10000000.0), 6)
        obj["PlayCount"] = API.get_playcount(obj["Played"], obj["PlayCount"])

        if obj["DatePlayed"]:
            obj["DatePlayed"] = Local(obj["DatePlayed"]).split(".")[0].replace("T", " ")

        if obj["Favorite"]:
            self.get_tag(*values(obj, QU.get_tag_movie_obj))
        else:
            self.remove_tag(*values(obj, QU.delete_tag_movie_obj))

        LOG.debug("New resume point %s: %s", obj["Id"], obj["Resume"])
        self.sync_playstate(obj, event=True)
        self.jellyfin_db.update_reference(*values(obj, QUEM.update_reference_obj))
        LOG.debug(
            "USERDATA movie [%s/%s] %s: %s",
            obj["FileId"],
            obj["MovieId"],
            obj["Id"],
            obj["Title"],
        )

    @stop
    @jellyfin_item
    def remove(self, item_id, e_item):
        """Remove movieid, fileid, jellyfin reference.
        Remove artwork, boxset
        """
        obj = {"Id": item_id}

        try:
            obj["KodiId"] = e_item[0]
            obj["FileId"] = e_item[1]
            obj["Media"] = e_item[4]
        except TypeError:
            return

        if obj["Media"] == "movie" and self.has_video_versions():
            # Never delete the shared movie on removal of a grouped secondary.
            self.jellyfin_db.cursor.execute("SELECT jellyfin_id,media_folder FROM jellyfin WHERE kodi_id = ? AND media_type = ? AND jellyfin_id != ?", (obj["KodiId"], "movie", item_id))
            siblings = self.jellyfin_db.cursor.fetchall()
            if any(row[1] != e_item[6] for row in siblings):
                LOG.warning("Deferring removal of shared cross-library edition %s", item_id)
                return
            if siblings and self.check_movie_file_primary(obj["KodiId"], obj["FileId"]):
                LOG.warning("Deferring shared movie deletion for %s; other references remain", item_id)
                self.jellyfin_db.remove_item(item_id)
                return
        if obj["Media"] == "movie" and self.has_video_versions() and not self.check_movie_file_primary(obj["KodiId"], obj["FileId"]):
            for type_id, file_id in self.get_videoversions(obj["KodiId"]):
                if file_id == obj["FileId"]:
                    self.delete_video_version(file_id, type_id)
                    break
            self.jellyfin_db.remove_item(item_id)
            return

        self.artwork.delete(obj["KodiId"], obj["Media"])

        if obj["Media"] == "movie":
            self.delete(*values(obj, QU.delete_movie_obj))
        elif obj["Media"] == "set":

            for movie in self.jellyfin_db.get_item_by_parent_id(
                *values(obj, QUEM.get_item_by_parent_movie_obj)
            ):

                temp_obj = dict(obj)
                temp_obj["MovieId"] = movie[1]
                temp_obj["Movie"] = movie[0]
                self.remove_from_boxset(*values(temp_obj, QU.delete_movie_set_obj))
                self.jellyfin_db.update_parent_id(
                    *values(temp_obj, QUEM.delete_parent_boxset_obj)
                )

            self.delete_boxset(*values(obj, QU.delete_set_obj))

        self.jellyfin_db.remove_item(*values(obj, QUEM.delete_item_obj))
        LOG.debug(
            "DELETE %s [%s/%s] %s",
            obj["Media"],
            obj["FileId"],
            obj["KodiId"],
            obj["Id"],
        )
