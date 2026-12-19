"""Reconcile mapped native editions after a movie library scan."""
from collections import defaultdict
from urllib.parse import unquote

from .version_grouping import IdentityIndex, provider_ids, _preserve_movie_metadata, disc_root
from .version_names import distinct_label, version_label, is_3d_disc
from .version_grouping import recover_primary_reference
from .ratings import collect_bluray_audio, disc_info
import re


def repair_3d(video, jf, mid, fid, root, label, stereo=True):
    """Keep Kodi's playlist and only rebind a missing index on the same disc."""
    refs = jf.execute("""SELECT jellyfin_id,kodi_fileid,kodi_pathid FROM jellyfin
                         WHERE kodi_id=? AND media_type='movie' AND jellyfin_type='Movie'""",
                      (mid,)).fetchall()
    matches = []
    for key, old, pid in refs:
        if old == fid or not old or video.execute("SELECT 1 FROM files WHERE idFile=?", (old,)).fetchone():
            continue
        path = video.execute("SELECT strPath FROM path WHERE idPath=?", (pid,)).fetchone()
        if path and path[0] == root + "/BDMV/":
            matches.append((key, old, pid))
    if len(matches) == 1:
        key, old, pid = matches[0]
        recover_primary_reference(video, jf, key, (mid, old, pid))
    if not stereo or not label or "BDMV" not in label.split(" - "):
        return
    name = label if "3D" in label.upper().split(" - ") else label.replace("BDMV", "3D - BDMV", 1)
    if re.search(r" - (?:Dolby Digital|DTS) [257]\.1$| - (?:Dolby Digital|DTS) 2\.0$", name):
        tracks = [dict(Codec=c, Language=l, Channels=n) for c,l,n in video.execute(
            """SELECT strAudioCodec,strAudioLanguage,iAudioChannels FROM streamdetails
               WHERE idFile=? AND iStreamType=1 AND strAudioCodec='dts'""", (fid,)).fetchall()]
        if tracks:
            ids = dict(video.execute("SELECT type,value FROM uniqueid WHERE media_type='movie' AND media_id=?",
                                     (mid,)).fetchall())
            formats = collect_bluray_audio(dict(VideoType='BluRay', ProviderIds=ids), root, True, tracks)
            for track in tracks:
                channels = track['Channels']
                key = ('dts', (track['Language'] or '').lower(), channels)
                if formats.get(key) == 'dtshd_ma' and channels in (2,6,8):
                    name = name.rsplit(' - ', 1)[0] + ' - DTS-HD MA ' + {2:'2.0',6:'5.1',8:'7.1'}[channels]
                    break
    if name == label:
        return
    if video.execute("""SELECT 1 FROM videoversion v JOIN videoversiontype t ON t.id=v.idType
                         WHERE v.idMedia=? AND v.media_type='movie' AND t.name=?""", (mid, name)).fetchone():
        return
    row = video.execute("SELECT id FROM videoversiontype WHERE name=? AND itemType=1", (name,)).fetchone()
    typ = row[0] if row else video.execute(
        "INSERT INTO videoversiontype(name,owner,itemType) VALUES(?,1,1)", (name,)).lastrowid
    video.execute("""UPDATE videoversion SET idType=? WHERE idMedia=? AND idFile=?
                     AND media_type='movie' AND itemType=1""", (typ, mid, fid))


def prefer_disc(video, mid, jf=None):
    """Choose a native default without moving Jellyfin references or file state."""
    rows = video.execute("""
        SELECT m.idFile,v.idFile,p.strPath,f.strFilename,t.name
        FROM movie m JOIN videoversion v ON v.idMedia=m.idMovie
        JOIN files f ON f.idFile=v.idFile JOIN path p ON p.idPath=f.idPath
        JOIN videoversiontype t ON t.id=v.idType
        WHERE m.idMovie=? AND v.media_type='movie' AND v.itemType=1
        ORDER BY v.idFile""", (mid,)).fetchall()
    if len(rows) < 2:
        return
    candidates = []
    for current, fid, path, filename, label in rows:
        if not path or not filename:
            continue
        source = path + filename
        text = ((label or '') + ' ' + unquote(source)).lower()
        if re.search(r'\b(?:bonus|extras?|supplements?)\b', text):
            continue
        root = disc_root(source)
        if not root and not re.search(r'\bremux\b', text):
            continue
        disc = re.search(r'\b(?:disc|disk|cd)[ ._-]*(\d+)\b', text)
        rank = 0 if root and filename.lower() == 'index.bdmv' else 1 if root else 2
        uhd = bool(re.search(r'\b(?:4k|2160p)\b', (label or '').lower()))
        stereo = bool(root and (is_3d_disc(root) or '3D' in (label or '').upper().split(' - ')))
        if root and jf is not None and (stereo or source.startswith("bluray://")):
            repair_3d(video, jf, mid, fid, root, label, stereo)
        candidates.append(((not bool(root), stereo, int(disc[1]) if disc else 1, not uhd), rank,
                           fid != current, fid, root, source, path))
    if not candidates:
        return
    _, _, changed, fid, root, source, path = min(candidates)
    if not changed:
        return
    base = root + '/' if root else source
    parent = root.rsplit('/', 1)[0] + '/' if root else path
    video.execute("""UPDATE movie SET idFile=?, c22=?,
                     c23=(SELECT idPath FROM path WHERE strPath=?)
                     WHERE idMovie=? AND idFile=?""", (fid, base, parent, mid, current))


def prefer_library_discs(video, jf, library):
    for mid, in jf.execute("""SELECT DISTINCT kodi_id FROM jellyfin
                              WHERE media_type='movie' AND media_folder=?""", (library,)).fetchall():
        prefer_disc(video, mid, jf)
        for fid, path, label in video.execute("""
                SELECT v.idFile,p.strPath||f.strFilename,t.name FROM videoversion v
                JOIN files f USING(idFile) JOIN path p USING(idPath)
                JOIN videoversiontype t ON t.id=v.idType
                WHERE v.idMedia=? AND v.media_type='movie' AND v.itemType=1
                AND EXISTS (SELECT 1 FROM streamdetails s WHERE s.idFile=f.idFile
                            AND s.strAudioCodec IN ('dts','atmos'))""", (mid,)).fetchall():
            root = disc_root(path or "")
            if root:
                refine_audio(video, mid, fid, root, label)


def refine_audio(video, mid, fid, root, label):
    ids = dict(video.execute("SELECT type,value FROM uniqueid WHERE media_type='movie' AND media_id=?",
                             (mid,)).fetchall())
    item = dict(VideoType="BluRay", ProviderIds=ids)
    tracks = [dict(Codec=c, Language=l, Channels=n) for c,l,n in video.execute(
        """SELECT strAudioCodec,strAudioLanguage,iAudioChannels FROM streamdetails
           WHERE idFile=? AND iStreamType=1 AND strAudioCodec IN ('dts','atmos')""", (fid,)).fetchall()]
    formats = collect_bluray_audio(item, root, True, tracks)
    if any(t["Codec"] == "atmos" for t in tracks):
        disc_info(item, root, True, [], tracks)
    for t in tracks:
        old, lang, channels = t["Codec"], t["Language"], t["Channels"]
        codec = formats.get((old, (lang or "").lower(), channels))
        if not codec and t.get("Profile") == "TrueHD Atmos":
            codec = "truehd_atmos"
        if not codec or codec == old:
            continue
        video.execute("""UPDATE streamdetails SET strAudioCodec=? WHERE idFile=? AND iStreamType=1
                         AND strAudioCodec=? AND strAudioLanguage IS ? AND iAudioChannels=?""",
                      (codec, fid, old, lang, channels))
        if codec == "truehd_atmos" and channels == 8 and (label or "").endswith(" - BDMV - Atmos 7.1"):
            name = label.replace(" - Atmos 7.1", " - Atmos TrueHD 7.1")
            row = video.execute("SELECT id FROM videoversiontype WHERE name=? AND itemType=1", (name,)).fetchone()
            typ = row[0] if row else video.execute(
                "INSERT INTO videoversiontype(name,owner,itemType) VALUES(?,1,1)", (name,)).lastrowid
            video.execute("UPDATE videoversion SET idType=? WHERE idFile=? AND idMedia=? AND media_type='movie'",
                          (typ, fid, mid))


def native_conflict(video, mid, fid, path, streams=None):
    """Do not replace an existing playlist or create its index.bdmv twin."""
    if fid and streams is not None and disc_root(path):
        widths = [int(s.get('width') or 0) for s in streams]
        if max(widths, default=0) <= 1920:
            previous = video.execute("""
                SELECT p.strPath||f.strFilename FROM files f JOIN path p USING(idPath)
                JOIN streamdetails s USING(idFile) WHERE f.idFile=? AND s.iStreamType=0
                AND s.iVideoWidth>=3000 LIMIT 1""", (fid,)).fetchone()
            if previous and disc_root(previous[0]) and (
                    disc_root(previous[0]).rsplit('/', 1)[-1] == disc_root(path).rsplit('/', 1)[-1]):
                return True
    for existing, current in video.execute("""
            SELECT a.idFile,p.strPath||f.strFilename FROM videoversion a
            JOIN files f ON f.idFile=a.idFile JOIN path p ON p.idPath=f.idPath
            WHERE a.idMedia=? AND a.media_type='movie' AND a.itemType=1
            """, (mid,)).fetchall():
        if not current:
            continue
        if current == path:
            if fid is not None and existing != fid:
                return True
            continue
        if current.startswith('bluray://') and disc_root(current):
            if existing == fid or disc_root(current) == disc_root(path):
                return True
    return False


def same_disc(video, old_file, old_path, path):
    if video.execute("SELECT idFile FROM files WHERE idFile=?", (old_file,)).fetchone():
        return False
    old = video.execute("SELECT strPath FROM path WHERE idPath=?", (old_path,)).fetchone()
    if not old or not old[0] or not path.startswith("bluray://"):
        return False
    disc, _, playlist = path[9:].partition("/BDMV/PLAYLIST/")
    return (unquote(disc).rstrip("/") + "/BDMV/" == old[0]
            and playlist.lower().endswith(".mpls") and playlist[:-5].isdigit())


def ensure_uhd_tags(video, jf, add_tag):
    """Only tag mapped movies with a native UHD disc as the default file."""
    mapped = {r[0] for r in jf.execute(
        "SELECT kodi_id FROM jellyfin WHERE media_type='movie' AND jellyfin_type='Movie'").fetchall()}
    added = []
    for mid, path in video.execute("""
            SELECT m.idMovie,p.strPath||f.strFilename FROM movie m
            JOIN files f ON f.idFile=m.idFile JOIN path p ON p.idPath=f.idPath
            WHERE EXISTS (SELECT 1 FROM streamdetails s WHERE s.idFile=m.idFile
                          AND s.iStreamType=0 AND s.iVideoWidth IN (3840,4096))
              AND NOT EXISTS (SELECT 1 FROM tag_link l JOIN tag t USING(tag_id)
                              WHERE l.media_id=m.idMovie AND l.media_type='movie'
                                AND t.name='UHD-BD')""").fetchall():
        if mid in mapped and disc_root(path or ""):
            add_tag("UHD-BD", mid, "movie")
            added.append(mid)
    return added


def reconcile(video, jf, library, report):
    refs = defaultdict(list)
    for row in jf.execute("""SELECT kodi_id,jellyfin_id,kodi_fileid,kodi_pathid,
                             media_folder,parent_id,jellyfin_parent_id FROM jellyfin
                             WHERE media_type='movie' AND jellyfin_type='Movie'""").fetchall():
        refs[row[0]].append(row)
    providers = defaultdict(dict)
    ambiguous = set()
    for mid, key, value in video.execute("""SELECT media_id,type,value FROM uniqueid
                                           WHERE media_type='movie'""").fetchall():
        for k, val in provider_ids({'ProviderIds': {key: value}}).items():
            if providers[mid].setdefault(k, val) != val:
                ambiguous.add(mid)
    items = {}
    for mid, fid, title, year, collection, rating, path in video.execute("""
            SELECT m.idMovie,m.idFile,m.c00,m.c07,m.idSet,m.userrating,p.strPath||f.strFilename
            FROM movie m JOIN files f ON f.idFile=m.idFile JOIN path p ON p.idPath=f.idPath
            ORDER BY m.idMovie""").fetchall():
        if mid in refs and providers[mid]:
            items[mid] = dict(Id=mid, Type='Movie', Path=path, ProductionYear=year,
                              ProviderIds=providers[mid], title=(title or '').strip().casefold(),
                              fid=fid, collection=collection, rating=rating)
    index = IdentityIndex(items.values())
    merged = []
    for mid in items:
        group = index.get(mid)
        if not group or group[0]['Id'] != mid:
            continue
        members = [r for item in group for r in refs[item['Id']]]
        folders = {r[4] for r in members}
        if (library is not None and library not in folders) or not all(folders):
            continue
        if len(folders) == 1 and len(members) == len(group):
            continue
        if (any(i['Id'] in ambiguous for i in group)
                or len({i['title'] for i in group}) != 1 or not group[0]['title']
                or not all(str(i['ProductionYear'] or '').isdigit() for i in group)):
            continue
        try:
            if _merge(video, jf, group, refs, members):
                merged.append(tuple(i['Id'] for i in group))
        except Exception as exc:
            report(mid, str(exc))
    return merged


def _merge(v, j, group, refs, members):
    collections = {x for x in [i['collection'] for i in group] + [r[5] for r in members]
                   if x not in (None, 0, -1)}
    ratings = {i['rating'] for i in group if i['rating']}
    if len(collections) > 1 or len(ratings) > 1:
        return False
    collection = next(iter(collections), None)
    if collection and not v.execute("SELECT idSet FROM sets WHERE idSet=?", (collection,)).fetchone():
        return False
    assets = []
    paths = set()
    for item in group:
        mid = item['Id']
        rows = v.execute("""SELECT a.idFile,f.idPath,p.strPath||f.strFilename,a.itemType,a.idType,t.name
                            FROM videoversion a LEFT JOIN files f ON f.idFile=a.idFile
                            LEFT JOIN path p ON p.idPath=f.idPath LEFT JOIN videoversiontype t ON t.id=a.idType
                            WHERE a.media_type='movie' AND a.idMedia=? ORDER BY a.idFile""", (mid,)).fetchall()
        if len(rows) != len(refs[mid]) or not any(r[0] == item['fid'] for r in rows):
            return False
        for fid, pid, path, kind, typ, name in rows:
            if kind != 1 or not path or path in paths or not name or 'bonus disc' in name.lower():
                return False
            paths.add(path)
            matches = [r for r in refs[mid] if r[2] == fid and r[3] == pid]
            if not matches and len(rows) == 1:
                r = refs[mid][0]
                if same_disc(v, r[2], r[3], path):
                    matches = [r]
            if len(matches) != 1:
                return False
            ref = matches[0]
            if fid == item['fid']:
                if j.execute("SELECT jellyfin_id FROM jellyfin WHERE jellyfin_id=? AND media_type='movie'",
                             (ref[6],)).fetchone():
                    return False
                item['primary'] = ref[1]
            if j.execute("""SELECT jellyfin_id FROM jellyfin WHERE kodi_fileid=? AND jellyfin_id<>?
                            AND media_type IN ('movie','episode','musicvideo')""", (fid, ref[1])).fetchone():
                return False
            assets.append((mid, fid, pid, path, typ, name, ref))
        if any(r[1] != item['primary'] and r[6] != item['primary'] for r in refs[mid]):
            return False

    target = group[0]['Id']
    primary = group[0]['primary']
    used = {a[5] for a in assets if a[4] != 40400}
    for db in (v, j):
        if not db.connection.in_transaction:
            db.execute("BEGIN")
        db.execute("SAVEPOINT library_versions")
    try:
        for mid, fid, pid, path, typ, name, ref in assets:
            if typ == 40400:
                video = v.execute("""SELECT iVideoWidth,iVideoHeight,strHdrType,strHdrDetail
                                     FROM streamdetails WHERE idFile=? AND iStreamType=0
                                     ORDER BY iVideoWidth DESC LIMIT 1""", (fid,)).fetchone()
                audio = v.execute("SELECT strAudioCodec,iAudioChannels FROM streamdetails WHERE idFile=? AND iStreamType=1", (fid,)).fetchall()
                obj = {'Video': [dict(zip(('width','height','hdrtype','hdrdetail'), video))] if video else [],
                       'Audio': [dict(codec=c, channels=n) for c,n in audio]}
                label = version_label({'Path': unquote(path)}, {}, obj)
                if path.lower().endswith('.mpls') and not is_3d_disc(path):
                    label = label.replace('BDMV', 'Blu-ray - MPLS')
                if 'Bonus Disc' in label:
                    raise ValueError('Bonus disc')
                label = distinct_label(label, ref[1], used)
                row = v.execute("SELECT id FROM videoversiontype WHERE name=? AND itemType=1", (label,)).fetchone()
                typ = row[0] if row else v.execute("INSERT INTO videoversiontype(name,owner,itemType) VALUES(?,1,1)", (label,)).lastrowid
            v.execute("UPDATE videoversion SET idMedia=?,idType=? WHERE idMedia=? AND idFile=?", (target,typ,mid,fid))
            if v.rowcount != 1:
                raise ValueError('Version move failed')
            j.execute("""UPDATE jellyfin SET kodi_id=?,kodi_fileid=?,kodi_pathid=?,parent_id=?,jellyfin_parent_id=?
                         WHERE jellyfin_id=? AND kodi_id=? AND media_type='movie'""",
                      (target,fid,pid,collection,ref[6] if ref[1] == primary else primary,ref[1],mid))
            if j.rowcount != 1:
                raise ValueError('Mapping move failed')
            if mid != target and fid == next(i['fid'] for i in group if i['Id']==mid):
                v.execute("""INSERT INTO art(media_id,media_type,type,url)
                             SELECT ?,'videoversion',a.type,a.url FROM art a WHERE a.media_id=? AND a.media_type='movie'
                             AND NOT EXISTS (SELECT 1 FROM art b WHERE b.media_type='videoversion' AND b.media_id=? AND b.type=a.type)""",
                          (fid,mid,fid))
        v.execute("UPDATE movie SET idSet=?,userrating=COALESCE(?,userrating) WHERE idMovie=?",
                  (collection,next(iter(ratings),None),target))
        for item in group[1:]:
            old = item['Id']
            _preserve_movie_metadata(v,target,old)
            v.execute("DELETE FROM movie WHERE idMovie=? AND idFile=?", (old,item['fid']))
            if v.rowcount != 1:
                raise ValueError('Movie changed')
        if {r[0] for r in v.execute("""SELECT a.idFile FROM videoversion a JOIN files f ON f.idFile=a.idFile
                                      WHERE idMedia=? AND media_type='movie'""", (target,)).fetchall()} != {a[1] for a in assets}:
            raise ValueError('Missing version')
    except Exception:
        for db in (v,j):
            db.execute("ROLLBACK TO library_versions")
        raise
    finally:
        for db in (v,j):
            db.execute("RELEASE library_versions")
    return True
