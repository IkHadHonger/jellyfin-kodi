"""Conflict rules for per-file native Kodi movie state."""

from datetime import datetime


def newer(remote, local):
    try:
        return datetime.fromisoformat(remote) > datetime.fromisoformat(local)
    except (TypeError, ValueError):
        return False


def native_playstate(cursor, file_id, count, played, resume, event=False):
    """Return a safe update or None to leave the complete Kodi state intact."""
    cursor.execute(
        """SELECT playCount, lastPlayed,
                  EXISTS (SELECT 1 FROM bookmark WHERE idFile=files.idFile AND type=1)
           FROM files WHERE idFile=?""", (file_id,)
    )
    row = cursor.fetchone()
    if row is None:
        return None
    local_count, last, has_resume = row
    if not (local_count or last or has_resume):
        return count, played, resume

    # Library scans carry metadata snapshots, not evidence of fresh playback.
    if not event or not newer(played, last):
        return None
    if resume and resume > 0:
        return max(count or 0, local_count or 0) or None, played, resume
    # A missing position, favourite change or stale watched flag is not a finish.
    if (count or 0) > (local_count or 0):
        return count, played, None
    return None
