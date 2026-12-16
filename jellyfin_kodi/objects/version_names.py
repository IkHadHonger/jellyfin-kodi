"""Build readable Kodi version labels from per-file metadata."""
import re
from urllib.parse import unquote


def is_3d_disc(path):
    """Only inspect the disc directory, including Kodi's escaped playlist paths."""
    path = unquote(path or "").replace("\\", "/").rstrip("/")
    root = re.split(r"/BDMV(?:/|$)", path, flags=re.I)[0].rstrip("/")
    if path.startswith("bluray://") and root.endswith("/menu"):
        root = root[:-5].rstrip("/")
    return bool(re.search(r"(?:^|[ ._\[(\-])3D(?:$|[ ._\])\-])", root.split("/")[-1], re.I))


def version_label(item, source, obj):
    source = source or {}
    path = (source.get("Path") or item.get("Path") or "").replace("\\", "/").rstrip("/")
    name = source.get("Name") or ""
    resolved = str(obj.get("VersionSourcePath") or "").replace("\\", "/")
    playback = str(obj.get("Path") or "").replace("\\", "/") + "/" + str(obj.get("SourceFilename") or "")
    text = " ".join((name, *path.split("/")[-3:], *resolved.split("/")[-3:], str(item.get("Edition") or ""), str(obj.get("VersionEdition") or "")))
    parts = []
    disc = disc_number(item, source, obj, text)
    if disc is not None:
        parts.append("Disc {}".format(disc))
    extra_type = str(item.get("ExtraType") or source.get("ExtraType") or "").lower()
    if extra_type in ("bonusdisc", "bonusfeature", "specialfeature", "behindthescenes", "deletedscene", "interview", "featurette", "extra") or re.search(r"\b(?:bonus[ ._-]+(?:disc|features?)|extras|special[ ._-]+features)\b", text, re.I):
        parts.append("Bonus Disc")
    for pattern, label in (
        (r"director.?s[ ._-]*cut", "Director's Cut"),
        (r"extended", "Extended"),
        (r"theatrical", "Theatrical"),
        (r"\bimax\b", "IMAX"),
    ):
        if re.search(pattern, text, re.I):
            parts.append(label)
    tracks = obj.get("Video") or []
    video = next((v for v in tracks if not v.get("IsExternal")), {})
    width = video.get("width") or video.get("Width") or 0
    height = video.get("height") or video.get("Height") or 0
    if width >= 3800 or height >= 2100:
        parts.append("4K")
    elif width >= 1900 or height >= 1000:
        parts.append("1080p")
    elif width >= 1250 or height >= 700:
        parts.append("720p")
    elif re.search(r"\b(?:2160p|4k|uhd)\b", text, re.I):
        parts.append("4K")
    hdr = video.get("hdrtype") or ""
    detail = str(video.get("hdrdetail") or "")
    if hdr == "dolbyvision":
        parts.append("Dolby Vision" + (" FEL" if detail == "7FEL" else " MEL" if detail == "7MEL" else " P" + detail if detail else ""))
    elif video.get("VideoRangeType") == "HDR10Plus":
        parts.append("HDR10+")
    elif hdr == "hdr10":
        parts.append("HDR10")
    elif hdr == "hlg":
        parts.append("HLG")
    elif video.get("VideoRangeType") == "SDR":
        parts.append("SDR")
    if (source.get("Video3DFormat") or item.get("Video3DFormat")
            or any(is_3d_disc(p) for p in (path, resolved, playback))):
        parts.append("3D")
    container = str(source.get("Container") or item.get("Container") or obj.get("Container") or "").lower()
    disc_type = str(source.get("VideoType") or item.get("VideoType") or "").lower()
    physical_paths = " ".join(unquote(p) for p in (path, resolved, playback))
    if path.lower().endswith(".iso"):
        parts.append("ISO")
    elif disc_type == "bluray" or "bluray" in container or re.search(r"(?:/bdmv(?:/|$)|index\.bdmv\b|bluray://)", physical_paths, re.I):
        parts.append("BDMV")
    elif disc_type == "dvd" or "dvd" in container or re.search(r"/video_ts(?:/|$)|video_ts\.ifo\b", physical_paths, re.I):
        parts.append("DVD")
    elif re.search(r"\bremux\b", text, re.I):
        parts.append("REMUX")
    elif path.lower().endswith(".mkv") or "mkv" in container or "matroska" in container:
        parts.append("MKV")
    elif path.lower().endswith(".mp4"):
        parts.append("MP4")
    audio = obj.get("Audio") or []
    labels = {"truehd_atmos": "Atmos TrueHD", "eac3_ddp_atmos": "Atmos DD+", "atmos": "Atmos",
              "dtsx": "DTS:X", "dts_x": "DTS:X", "dtshd_ma_x": "DTS:X", "dtshd_ma_x_imax": "DTS:X IMAX", "dtshd_ma": "DTS-HD MA", "dtshd_hra": "DTS-HD HRA",
              "truehd": "TrueHD", "eac3": "DD+", "ac3": "Dolby Digital", "dts": "DTS", "aac": "AAC"}
    for codec, label in labels.items():
        track = next((t for t in audio if t.get("codec") == codec), None)
        if track is not None:
            channels = track.get("channels")
            parts.append(label + (" " + {2: "2.0", 6: "5.1", 8: "7.1"}.get(channels, str(channels) + "ch") if channels else ""))
            break
    return " - ".join(parts) or name or "Standard Edition"


def distinct_label(label, source_id, used, source=None, obj=None):
    """Use readable technical details for collisions, then a number."""
    if label not in used:
        used.add(label)
        return label
    source = source or {}
    obj = obj or {}
    video = next(iter(obj.get("Video") or []), {})
    codec = str(video.get("codec") or video.get("Codec") or "").lower()
    codec = {"hevc": "HEVC", "h265": "HEVC", "h264": "H.264", "av1": "AV1", "mpeg2video": "MPEG-2", "vc1": "VC-1"}.get(codec, "")
    details = []
    if codec:
        details.append(codec)
    for value, divisor, unit in ((source.get("Bitrate"), 1000000, "Mb/s"), (source.get("Size"), 1000000000, "GB")):
        if isinstance(value, (int, float)) and value > 0:
            details.append("{:.1f} {}".format(value / divisor, unit))
    candidate = "{} ({})".format(label, ", ".join(details)) if details else label
    if candidate not in used:
        used.add(candidate)
        return candidate
    number = 2
    while "{} ({})".format(candidate, number) in used:
        number += 1
    candidate = "{} ({})".format(candidate, number)
    used.add(candidate)
    return candidate

def disc_number(item, source, obj, text):
    """Use explicit disc metadata or a bounded disc/part marker, never runtime."""
    for value in (source.get("DiscNumber"), item.get("DiscNumber"), obj.get("VersionDiscNumber")):
        if str(value).isdigit() and 1 <= int(value) <= 99:
            return int(value)
    matches = {int(value) for value in re.findall(r"\b(?:disc|disk|cd)[ ._-]*0*([1-9][0-9]?)\b", text, re.I)}
    return next(iter(matches)) if len(matches) == 1 else None

# Technical tags are derived from individual editions, not the primary file.
TECHNICAL_TAGS = frozenset(("UHD-BD", "Blu-ray", "Dolby Vision FEL", "Dolby Vision MEL", "Dolby Vision Hybrid", "REMUX"))
def grouped_tags(cursor, movie_id, item_type, incoming, multiple_sources):
    """Include Kodi editions outside the current Jellyfin library snapshot."""
    cursor.execute("""
        SELECT v.idFile, f.strFilename, t.name,
               (SELECT MAX(s.iVideoWidth) FROM streamdetails s
                WHERE s.idFile=v.idFile AND s.iStreamType=0)
        FROM videoversion v JOIN files f ON f.idFile=v.idFile
        LEFT JOIN videoversiontype t ON t.id=v.idType
        WHERE v.idMedia=? AND v.media_type='movie' AND v.itemType=?
    """, (movie_id, item_type))
    editions = cursor.fetchall()
    if not multiple_sources and len(editions) < 2:
        return incoming

    cursor.execute("""SELECT t.name FROM tag t JOIN tag_link l ON t.tag_id=l.tag_id
                      WHERE l.media_id=? AND l.media_type='movie'""", (movie_id,))
    tags = set(incoming) | {r[0] for r in cursor.fetchall() if r[0] != "Favorite movies"}
    for _, filename, label, width in editions:
        if "bonus disc" in (label or "").lower():
            continue
        if (filename or "").lower().endswith((".bdmv", ".mpls")):
            if width in (3840, 4096):
                tags.add("UHD-BD")
            elif width in (1920, 1440):
                tags.add("Blu-ray")
    return sorted(tags)


def edition_tags(item, source, obj):
    tags = set(item.get("Tags") or []) & TECHNICAL_TAGS
    label = version_label(item, source, obj).split(" - ")
    if "Bonus Disc" in label or item.get("ExtraType"):
        return set()
    if "BDMV" in label:
        if "4K" in label:
            tags.add("UHD-BD")
            tags.discard("Blu-ray")
        elif "1080p" in label:
            tags.add("Blu-ray")
            tags.discard("UHD-BD")
    if "REMUX" in label:
        tags.add("REMUX")
    tags.update(set(label) & {"Dolby Vision FEL", "Dolby Vision MEL"})
    return tags
