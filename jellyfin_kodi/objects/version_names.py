"""Build readable Kodi version labels from per-file metadata."""
import re
import hashlib


def version_label(item, source, obj):
    source = source or {}
    path = (source.get("Path") or item.get("Path") or "").replace("\\", "/").rstrip("/")
    name = source.get("Name") or ""
    text = " ".join((name, path.split("/")[-1], path.split("/")[-2] if "/" in path else ""))
    parts = []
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
    if item.get("Video3DFormat"):
        parts.append("3D")
    container = str(source.get("Container") or item.get("Container") or obj.get("Container") or "").lower()
    if "bluray" in container or re.search(r"/bdmv(?:/|$)", path, re.I):
        parts.append("BDMV")
    elif "dvd" in container or re.search(r"/video_ts(?:/|$)", path, re.I):
        parts.append("DVD")
    elif path.lower().endswith(".iso"):
        parts.append("ISO")
    elif re.search(r"\bremux\b", text, re.I):
        parts.append("REMUX")
    elif path.lower().endswith(".mkv") or "mkv" in container or "matroska" in container:
        parts.append("MKV")
    elif path.lower().endswith(".mp4"):
        parts.append("MP4")
    audio = obj.get("Audio") or []
    labels = {"truehd_atmos": "Atmos TrueHD", "eac3_ddp_atmos": "Atmos DD+", "atmos": "Atmos",
              "dtsx": "DTS:X", "dts_x": "DTS:X", "dtshd_ma": "DTS-HD MA", "dtshd_hra": "DTS-HD HRA",
              "truehd": "TrueHD", "eac3": "DD+", "ac3": "Dolby Digital", "dts": "DTS", "aac": "AAC"}
    for codec, label in labels.items():
        track = next((t for t in audio if t.get("codec") == codec), None)
        if track is not None:
            channels = track.get("channels")
            parts.append(label + (" " + {2: "2.0", 6: "5.1", 8: "7.1"}.get(channels, str(channels) + "ch") if channels else ""))
            break
    return " - ".join(parts) or name or "Standard Edition"


def distinct_label(label, source_id, used):
    """Keep distinct labels even when the technical properties are identical."""
    if label not in used:
        used.add(label)
        return label
    suffix = hashlib.sha256(str(source_id).encode("utf-8")).hexdigest()[:8]
    candidate = "{} [{}]".format(label, suffix)
    used.add(candidate)
    return candidate
