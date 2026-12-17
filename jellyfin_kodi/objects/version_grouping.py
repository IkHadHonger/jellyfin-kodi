"""Conservative identity matching for separately indexed movie editions."""
import re
from urllib.parse import unquote


def provider_ids(item):
    result = {}
    for key, value in (item.get("ProviderIds") or {}).items():
        key = str(key).lower()
        value = str(value or "").strip().lower()
        if key == "tmdb" and value.isdigit() and int(value) > 0:
            result[key] = str(int(value))
        elif key == "imdb" and re.fullmatch(r"tt[0-9]+", value):
            result[key] = value
    return result


def eligible(item):
    return (
        item.get("Type") == "Movie"
        and bool(item.get("Id") and item.get("Path"))
        and not item.get("ExtraType")
        and bool(provider_ids(item))
    )


def matching_identity(left, right):
    if not eligible(left) or not eligible(right):
        return False
    if left["Id"] == right["Id"] or left["Path"] == right["Path"]:
        return False
    a, b = provider_ids(left), provider_ids(right)
    shared = a.keys() & b.keys()
    if not shared or any(a[key] != b[key] for key in shared):
        return False
    if left.get("ProductionYear") and right.get("ProductionYear") and left["ProductionYear"] != right["ProductionYear"]:
        # Only the local reconciliation pass supplies normalized titles.
        years = [str(x["ProductionYear"]) for x in (left, right)]
        if not ("imdb" in shared and left.get("title") and left["title"] == right.get("title")
                and all(re.fullmatch(r"[12][0-9]{3}", y) for y in years)
                and abs(int(years[0]) - int(years[1])) == 1):
            return False
    return True


def candidate_groups(items):
    """Report only mutually matching groups; never bridge contradictory IDs."""
    groups = []
    remaining = sorted((item for item in items if eligible(item)), key=lambda item: item["Id"])
    while remaining:
        first = remaining.pop(0)
        matches = [item for item in remaining if matching_identity(first, item)]
        group = [first] + matches
        if len(group) < 2:
            continue
        if any(not matching_identity(a, b) for i, a in enumerate(group) for b in group[i + 1:]):
            continue
        # Reject a group if a member is also linked to a conflicting candidate.
        ids = {item["Id"] for item in group}
        if any(matching_identity(a, b) for a in group for b in remaining if b["Id"] not in ids):
            continue
        groups.append(group)
        remaining = [item for item in remaining if item["Id"] not in ids]
    return groups

def choose_group(items, current_id):
    """Only choose an unambiguous group that contains this item."""
    return next((group for group in candidate_groups(items)
                 if any(item["Id"] == current_id for item in group)), [])


def own_source(item):
    """Movie mapping reads MediaSources[0]. Never use another edition's streams."""
    sources = item.get("MediaSources") or []
    if not sources:
        return item
    matches = [s for s in sources if isinstance(s, dict) and s.get("Id") == item.get("Id")]
    if not matches:
        matches = [s for s in sources if isinstance(s, dict) and item.get("Path")
                   and s.get("Path") == item["Path"]]
    if len(matches) != 1:
        return None
    first = matches[0]
    return dict(item, MediaSources=[first] + [s for s in sources if s is not first])


def source_for_item(item):
    """Preserve the Jellyfin ID used to fetch the actual edition."""
    sources = item.get("MediaSources") or []
    source = next((s for s in sources if isinstance(s, dict) and s.get("Id") == item["Id"]), {})
    return dict(source, Id=item["Id"], Path=item["Path"],
                Name=source.get("Name") or item.get("Name") or "",
                VideoType=item.get("VideoType"))

class IdentityIndex:
    """One local index per library snapshot, with ambiguous groups excluded."""
    def __init__(self, items):
        buckets = {}
        for item in items:
            if eligible(item):
                for key in provider_ids(item).items():
                    buckets.setdefault(key, []).append(item)
        self.groups = {}
        visited = set()
        for bucket in buckets.values():
            if len(bucket) < 2:
                continue
            for item in bucket:
                if item["Id"] in visited:
                    continue
                component = {}
                pending = [item]
                while pending:
                    candidate = pending.pop()
                    if candidate["Id"] in component:
                        continue
                    component[candidate["Id"]] = candidate
                    for key in provider_ids(candidate).items():
                        pending.extend(buckets.get(key, ()))
                visited.update(component)
                group = sorted(component.values(), key=lambda candidate: candidate["Id"])
                if len(group) > 1 and all(matching_identity(a, b) for i, a in enumerate(group) for b in group[i + 1:]):
                    for candidate in group:
                        self.groups[candidate["Id"]] = group

    def get(self, item_id):
        return self.groups.get(item_id, [])


def valid_reference(cursor, reference):
    """A missing movie or missing referenced file is not a live mapping."""
    if not reference:
        return False
    cursor.execute("SELECT idFile FROM movie WHERE idMovie = ?", (reference[0],))
    row = cursor.fetchone()
    if not row:
        return False
    cursor.execute("SELECT 1 FROM files WHERE idFile = ?", (reference[1],))
    if cursor.fetchone() is None:
        return False
    if row[0] == reference[1]:
        return True
    cursor.execute("SELECT 1 FROM videoversion WHERE idMedia = ? AND idFile = ? AND media_type = 'movie'", (reference[0], reference[1]))
    return cursor.fetchone() is not None

def disc_root(path):
    if path.startswith("bluray://"):
        encoded, sep, suffix = path[9:].partition("/BDMV/PLAYLIST/")
        if sep and re.fullmatch(r"[0-9]+\.mpls", suffix, re.I):
            return unquote(encoded).rstrip("/")
        if path.endswith("/menu"):
            return unquote(path[9:-5]).rstrip("/")
    if path.lower().endswith("/bdmv/index.bdmv"):
        return path[:-len("/BDMV/index.bdmv")].rstrip("/")
    return None


def recover_primary_reference(video, jf, jellyfin_id, reference):
    """Repair only a stale file/path pointer when the mapped Kodi movie is intact."""
    if not reference or valid_reference(video, reference):
        return reference
    movie_id = reference[0]
    video.execute("""SELECT m.idFile,f.idPath FROM movie m
                     JOIN files f ON f.idFile=m.idFile WHERE m.idMovie=?""", (movie_id,))
    row = video.fetchone()
    if not row:
        return reference
    video.execute("SELECT idFile FROM videoversion WHERE idMedia=? AND media_type='movie'", (movie_id,))
    if len(video.fetchall()) > 1:
        # The primary is not a fallback for a missing secondary disc.
        video.execute("SELECT strPath FROM path WHERE idPath=?", (reference[2],))
        old = video.fetchone()
        root = disc_root(old[0] + "index.bdmv") if old and old[0] else None
        video.execute("""SELECT v.idFile,f.idPath,p.strPath||f.strFilename AS source
                         FROM videoversion v JOIN files f ON f.idFile=v.idFile
                         JOIN path p ON p.idPath=f.idPath WHERE v.idMedia=?
                         AND v.media_type='movie' AND v.itemType=1""", (movie_id,))
        matches = [(fid,pid) for fid,pid,path in video.fetchall()
                   if root and path and disc_root(path) == root]
        if len(matches) != 1:
            return None
        row = matches[0]
    jf.execute("""SELECT jellyfin_id FROM jellyfin WHERE kodi_fileid=? AND jellyfin_id<>?
                  AND media_type IN ('movie','episode','musicvideo')""", (row[0], jellyfin_id))
    if jf.fetchone():
        return None
    jf.execute("""SELECT COUNT(*) AS mapping_count FROM jellyfin
                  WHERE jellyfin_id=? AND kodi_id=? AND media_type='movie'""",
               (jellyfin_id, movie_id))
    if jf.fetchone() != (1,):
        return reference
    jf.execute("""UPDATE jellyfin SET kodi_fileid=?,kodi_pathid=?
                  WHERE jellyfin_id=? AND kodi_id=? AND media_type='movie'""",
               (row[0], row[1], jellyfin_id, movie_id))
    repaired = list(reference)
    repaired[1], repaired[2] = row
    return tuple(repaired)

def grouped_reference(jf, reference):
    """True only when ParentId points at a synchronized movie, not a server folder."""
    if not reference or not reference[7]:
        return False
    jf.execute("SELECT 1 AS is_movie FROM jellyfin WHERE jellyfin_id=? AND media_type='movie'", (reference[7],))
    return jf.fetchone() is not None

def _has_table(cursor, name):
    cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,))
    return cursor.fetchone() is not None

def _preserve_movie_metadata(video, target, old):
    """Union non-destructive movie metadata before Kodi's delete trigger runs."""
    if _has_table(video, "tag_link"):
        video.execute("""INSERT OR IGNORE INTO tag_link(tag_id,media_id,media_type)
                         SELECT tag_id,?,'movie' FROM tag_link
                         WHERE media_id=? AND media_type='movie'""", (target, old))
    if _has_table(video, "uniqueid"):
        video.execute("""INSERT INTO uniqueid(media_id,media_type,value,type)
                         SELECT ?,'movie',s.value,s.type FROM uniqueid s
                         WHERE s.media_id=? AND s.media_type='movie'
                         AND NOT EXISTS (SELECT 1 FROM uniqueid t WHERE t.media_id=?
                         AND t.media_type='movie' AND t.type=s.type AND t.value=s.value)""",
                      (target, old, target))
    if _has_table(video, "rating"):
        # Keep conflicting source values with the edition that supplied them.
        video.execute("""INSERT INTO rating(media_id,media_type,rating_type,rating,votes)
                         SELECT m.idFile,'videoversion',s.rating_type,s.rating,s.votes
                         FROM rating s JOIN movie m ON m.idMovie=s.media_id
                         WHERE s.media_id=? AND s.media_type='movie'
                         AND EXISTS (SELECT 1 FROM rating t WHERE t.media_id=?
                             AND t.media_type='movie' AND t.rating_type=s.rating_type
                             AND (t.rating IS NOT s.rating OR t.votes IS NOT s.votes))
                         AND NOT EXISTS (SELECT 1 FROM rating x WHERE x.media_id=m.idFile
                             AND x.media_type='videoversion' AND x.rating_type=s.rating_type)""",
                      (old, target))
        video.execute("""INSERT INTO rating(media_id,media_type,rating_type,rating,votes)
                         SELECT ?,'movie',s.rating_type,s.rating,s.votes FROM rating s
                         WHERE s.media_id=? AND s.media_type='movie'
                         AND NOT EXISTS (SELECT 1 FROM rating t WHERE t.media_id=?
                         AND t.media_type='movie' AND t.rating_type=s.rating_type)""",
                      (target, old, target))
    if _has_table(video, "art"):
        video.execute("""INSERT INTO art(media_id,media_type,type,url)
                         SELECT ?,'movie',s.type,s.url FROM art s
                         WHERE s.media_id=? AND s.media_type='movie'
                         AND NOT EXISTS (SELECT 1 FROM art t WHERE t.media_id=?
                         AND t.media_type='movie' AND t.type=s.type)""",
                      (target, old, target))

def merge_existing_versions(video, jf, primary_id, primary_ref, secondary_id, secondary_ref):
    """Move a standalone movie's existing file without touching file-level state.

    Reject shared, manually grouped, conflicting collection, or inconsistent rows.
    Savepoints protect both databases against statement failures.
    """
    target, target_file = primary_ref[:2]
    old, old_file = secondary_ref[:2]
    if target == old or target_file == old_file or primary_ref[6] != secondary_ref[6]:
        return False
    if grouped_reference(jf, primary_ref) or grouped_reference(jf, secondary_ref):
        return False
    if not valid_reference(video, primary_ref) or not valid_reference(video, secondary_ref):
        return False
    collections = set()
    for mid, fid in ((target, target_file), (old, old_file)):
        video.execute("SELECT idFile, idSet FROM movie WHERE idMovie = ?", (mid,))
        row = video.fetchone()
        if not row or row[0] != fid:
            return False
        if row[1] not in (None, 0, -1):
            collections.add(row[1])
        video.execute("SELECT idFile, itemType FROM videoversion WHERE idMedia = ? AND media_type = 'movie'", (mid,))
        assets = video.fetchall()
        if mid == target:
            if not assets or not any(asset[0] == fid for asset in assets):
                return False
        elif len(assets) != 1 or assets[0][0] != fid:
            return False
        jf.execute("SELECT jellyfin_id,jellyfin_parent_id FROM jellyfin WHERE kodi_id = ? AND media_type = 'movie'", (mid,))
        refs = jf.fetchall()
        if mid == target:
            if not any(row[0] == primary_id for row in refs):
                return False
            if any(row[0] != primary_id and row[1] != primary_id for row in refs):
                return False
        elif len(refs) != 1 or refs[0][0] != secondary_id:
            return False
    collections.update(ref[3] for ref in (primary_ref, secondary_ref) if ref[3] not in (None, 0, -1))
    if len(collections) > 1:
        return False
    collection = next(iter(collections), None)
    if collection is not None:
        video.execute("SELECT 1 FROM sets WHERE idSet = ?", (collection,))
        if video.fetchone() is None:
            return False
    video.execute("SELECT itemType FROM videoversion WHERE idFile = ?", (target_file,))
    target_type = video.fetchone()[0]
    video.execute("SELECT itemType FROM videoversion WHERE idFile = ?", (old_file,))
    if video.fetchone()[0] != target_type:
        return False
    # No physical file, file row, streamdetails, or bookmark is deleted.
    video.execute("SAVEPOINT merge_versions")
    jf.execute("SAVEPOINT merge_versions")
    try:
        # Kodi's movie-delete triggers may remove the original version row, so move it first.
        video.execute("UPDATE videoversion SET idMedia = ? WHERE idFile = ? AND idMedia = ?", (target, old_file, old))
        if video.rowcount != 1:
            raise RuntimeError("Version move failed")
        jf.execute("UPDATE jellyfin SET kodi_id = ?, jellyfin_parent_id = ? WHERE jellyfin_id = ? AND kodi_id = ?", (target, primary_id, secondary_id, old))
        if jf.rowcount != 1:
            raise RuntimeError("Reference move failed")
        if collection is not None:
            video.execute("UPDATE movie SET idSet = ? WHERE idMovie = ?", (collection, target))
            jf.execute("UPDATE jellyfin SET parent_id = ? WHERE kodi_id = ? AND media_type = 'movie'", (collection, target))
        _preserve_movie_metadata(video, target, old)
        video.execute("DELETE FROM movie WHERE idMovie = ?", (old,))
        if collection is not None:
            video.execute("SELECT idSet FROM movie WHERE idMovie = ?", (target,))
            if video.fetchone() != (collection,):
                raise RuntimeError("Collection membership lost")
        video.execute("SELECT 1 FROM files WHERE idFile = ?", (old_file,))
        if video.fetchone() is None:
            raise RuntimeError("Movie deletion removed file")
        video.execute("SELECT 1 FROM videoversion WHERE idFile = ? AND idMedia = ?", (old_file, target))
        if video.fetchone() is None:
            raise RuntimeError("Movie deletion removed moved version")
    except Exception:
        video.execute("ROLLBACK TO merge_versions")
        jf.execute("ROLLBACK TO merge_versions")
        video.execute("RELEASE merge_versions")
        jf.execute("RELEASE merge_versions")
        raise
    video.execute("RELEASE merge_versions")
    jf.execute("RELEASE merge_versions")
    return True

def repair_orphan_versions(video, jf, library_id, report=None):
    """Remove only unreferenced duplicate posters with an identical mapped file.

    Keep both file rows and all file-level state. Conflicting state, identities,
    collection memberships, additional versions, or ambiguous targets block repair.
    """
    jf.execute("SELECT kodi_id,kodi_fileid FROM jellyfin WHERE media_type='movie' AND media_folder=?", (library_id,))
    mapped = set(jf.fetchall())
    # Movie IDs are scoped to their media table. File IDs remain global
    # within the video database, but music file IDs are from another database.
    jf.execute("SELECT kodi_id,kodi_fileid,media_type FROM jellyfin")
    all_refs = jf.fetchall()
    referenced_movies = {row[0] for row in all_refs if row[2] == "movie"}
    referenced_files = {row[1] for row in all_refs if row[2] in ("movie", "episode", "musicvideo")}
    def skipped(mid, reason):
        if report is not None:
            report(mid, reason)
    video.execute("""SELECT m.idMovie,m.idFile,m.idSet,f.playCount,f.lastPlayed,p.strPath,f.strFilename
                     FROM movie m JOIN files f ON f.idFile=m.idFile JOIN path p ON p.idPath=f.idPath""")
    candidates = video.fetchall()
    def ids(mid):
        video.execute("SELECT type,value FROM uniqueid WHERE media_type='movie' AND media_id=?", (mid,))
        return provider_ids({"ProviderIds":dict(video.fetchall())})
    def state(fid):
        video.execute("SELECT timeInSeconds,totalTimeInSeconds,player,type FROM bookmark WHERE idFile=? ORDER BY type,timeInSeconds,totalTimeInSeconds,player", (fid,))
        return video.fetchall()
    repaired = []
    for old, fid, collection, count, played, path, filename in candidates:
        if old in referenced_movies:
            continue
        if fid in referenced_files and path and filename:
            owners = [mid for mid, file_id in mapped if file_id == fid]
            if len(owners) != 1 or sum(1 for _,f,t in all_refs if f == fid and
                                      t in ("movie","episode","musicvideo")) != 1:
                skipped(old, "ambiguous or unrelated file owner")
                continue
            target = owners[0]
            video.execute("SELECT idMedia FROM videoversion WHERE media_type='movie' AND (idMedia=? OR idFile=?) AND itemType=1", (old,fid))
            if video.fetchall() != [(target,)]:
                continue
            video.execute("SELECT idFile FROM videoversion WHERE media_type='movie' AND idMedia=?", (old,))
            if video.fetchone():
                continue
            a,b = ids(old),ids(target)
            shared = a.keys() & b.keys()
            if not shared or any(a[k]!=b[k] for k in shared):
                continue
            video.execute("""SELECT m.idMovie FROM movie m JOIN movie s ON s.idMovie=?
                             JOIN videoversion v ON v.idMedia=m.idMovie AND v.idFile=m.idFile
                             WHERE m.idMovie=? AND m.idFile<>? AND m.idSet IS s.idSet
                             AND m.c00=s.c00 AND v.media_type='movie' AND v.itemType=1
                             AND (s.userrating IS NULL OR s.userrating=m.userrating)""",(old,target,fid))
            if not video.fetchone():
                continue
            bookmarks = state(fid)
            video.execute("SAVEPOINT shared_file")
            try:
                _preserve_movie_metadata(video,target,old)
                video.execute("DELETE FROM movie WHERE idMovie=? AND idFile=?", (old,fid))
                if video.rowcount != 1 or state(fid) != bookmarks:
                    raise ValueError("Shared file changed")
                video.execute("""SELECT f.playCount,f.lastPlayed FROM files f JOIN videoversion v
                                 ON v.idFile=f.idFile WHERE v.idMedia=? AND v.idFile=?
                                 AND v.media_type='movie'""",(target,fid))
                if video.fetchall() != [(count,played)]:
                    raise ValueError("Shared version lost")
            except Exception:
                video.execute("ROLLBACK TO shared_file")
                raise
            finally:
                video.execute("RELEASE shared_file")
            repaired.append((old,target))
            continue
        if fid in referenced_files or not path or not filename:
            skipped(old, "referenced file or missing path")
            continue
        video.execute("SELECT idFile,itemType FROM videoversion WHERE idMedia=? AND media_type='movie'", (old,))
        versions = video.fetchall()
        if len(versions)!=1 or versions[0] != (fid,1):
            skipped(old, "not a single primary video version")
            continue
        video.execute("""SELECT v.idMedia,v.idFile,m.idSet,f.playCount,f.lastPlayed
                         FROM videoversion v JOIN movie m ON m.idMovie=v.idMedia
                         JOIN files f ON f.idFile=v.idFile JOIN path p ON p.idPath=f.idPath
                         WHERE v.media_type='movie' AND v.itemType=1 AND p.strPath=? AND f.strFilename=? AND v.idMedia<>?""",
                      (path,filename,old))
        matches = video.fetchall()
        if len(matches)!=1:
            skipped(old, "no unique exact-path match")
            continue
        target, target_file, target_set, target_count, target_played = matches[0]
        if (target,target_file) not in mapped or target_file==fid or collection!=target_set:
            skipped(old, "target reference or collection mismatch")
            continue
        a,b = ids(old),ids(target)
        shared = a.keys() & b.keys()
        if not shared or any(a[k]!=b[k] for k in shared):
            skipped(old, "provider identity mismatch")
            continue
        if (count or 0,played)!=(target_count or 0,target_played) or state(fid)!=state(target_file):
            skipped(old, "playback state mismatch")
            continue
        video.execute("SAVEPOINT repair_orphan")
        try:
            video.execute("DELETE FROM movie WHERE idMovie=? AND idFile=?", (old,fid))
            if video.rowcount!=1:
                raise RuntimeError("Orphan movie removal failed")
            video.execute("DELETE FROM videoversion WHERE idMedia=? AND idFile=? AND media_type='movie'", (old,fid))
            video.execute("SELECT idSet FROM movie WHERE idMovie=?", (target,))
            if video.fetchone()!=(target_set,):
                raise RuntimeError("Target movie changed")
            video.execute("SELECT 1 FROM videoversion WHERE idMedia=? AND idFile=? AND media_type='movie'", (target,target_file))
            if not video.fetchone():
                raise RuntimeError("Target version lost")
            video.execute("SELECT COUNT(*) FROM files WHERE idFile IN (?,?)", (fid,target_file))
            if video.fetchone()!=(2,):
                raise RuntimeError("File row lost")
        except Exception:
            video.execute("ROLLBACK TO repair_orphan")
            video.execute("RELEASE repair_orphan")
            raise
        video.execute("RELEASE repair_orphan")
        repaired.append((old,target))
    return repaired
