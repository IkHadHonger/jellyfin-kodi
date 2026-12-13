"""Conservative identity matching for separately indexed movie editions."""
import re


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


def source_for_item(item):
    """Preserve the Jellyfin ID used to fetch the actual edition."""
    sources = item.get("MediaSources") or []
    source = next((s for s in sources if isinstance(s, dict) and s.get("Id") == item["Id"]), {})
    return dict(source, Id=item["Id"], Path=item["Path"],
                Name=source.get("Name") or item.get("Name") or "",
                VideoType=item.get("VideoType"))
