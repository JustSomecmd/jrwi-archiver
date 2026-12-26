"""Where you are in an episode, shared between its video and its audio version (contract v0.3 and v0.9).

Each episode (item) has one saved position and one watched state. It can be read and saved through any of its
posts: the video post gives and takes positions in the video's timeline, the audio post in the audio's. Positions
are converted with the item's sync offset (audio position = video position + offset), so pausing the video at
1:00:00 and opening the audio continues at the same moment.
"""

from __future__ import annotations

from datetime import datetime, timezone

from .. import live
from ..db import Db, now
from .serialize import Serializer


class Progress:
    def __init__(self, db: Db, ser: Serializer) -> None:
        self.db = db
        self.ser = ser

    def _item(self, post: dict):
        primary = self.ser.primary_of(post["id"]) or post
        members = self.ser.members(primary)
        return primary, members, self.ser._video(members), self.ser._audio(members)

    @staticmethod
    def _timeline(post_id: int, video: dict | None, audio: dict | None, members: list[dict] | None = None) -> str | None:
        if audio and audio["post_id"] == post_id:
            return "audio"
        if video and video["post_id"] == post_id:
            return "video"
        # A post whose archived video was handed over to TubeArchivist still takes video positions, now in the
        # YouTube video's timeline, so an app that kept the old post ID keeps working
        if video and members and any(m["id"] == post_id and (m.get("handover") or {}).get("status") == "done"
                                     for m in members):
            return "video"
        # The YouTube post of an episode whose archived video is kept: its own timeline once the gap between the two
        # videos has been measured through TubeArchivist's copy (v0.33), as its transcript is since v0.27
        if members and Progress._upload_shift(members, post_id) is not None:
            return "youtube"
        return None

    @staticmethod
    def _upload_shift(members: list[dict], post_id: int | None = None) -> float | None:
        """How much later the same moment is in the YouTube upload than in the kept archived video, as the archiver
        measured it (handover.yt_shift); for that upload's post when post_id is given. None when not known."""
        for m in members:
            h = m.get("handover") or {}
            if (post_id is None or h.get("youtube_post") == post_id) and h.get("status") != "done" \
                    and h.get("yt_shift_checked") and h.get("yt_shift") is not None:
                return float(h["yt_shift"])
        return None

    @staticmethod
    def _convert(position: float, src: str | None, dest: str | None, offset: float, shift: float = 0.0,
                 dest_shift: float | None = None) -> float:
        """From one version's timeline to another's, through the video's: audio = video + offset (the item's sync),
        youtube = video + shift (the gap to a YouTube upload: the kept archived video's, or since 0.24.0 the episode's
        other YouTube versions', each its own: shift for the source, dest_shift for the destination)."""
        dest_shift = shift if dest_shift is None else dest_shift
        if src == dest and shift == dest_shift:
            return position
        if src == "audio":
            position -= offset
        elif src == "youtube":
            position -= shift
        if dest == "audio":
            position += offset
        elif dest == "youtube":
            position += dest_shift
        return position

    def _part(self, timeline: str | None, post_id: int, video: dict | None, audio: dict | None,
              members: list[dict]) -> dict:
        """The version a timeline belongs to, for its length."""
        if timeline == "youtube":
            for m in members:
                if m["id"] != post_id:
                    continue
                for e in m["embeds"] or []:
                    if e.get("kind") == "youtube" and e.get("youtube_id"):
                        ta = self.db.one("SELECT duration FROM youtube_videos WHERE youtube_id=?", (e["youtube_id"],))
                        return {"duration": m["duration"] or (ta["duration"] if ta else None)}
            return {}
        return {"video": video, "audio": audio}.get(timeline) or {}

    def get(self, post: dict) -> dict:
        primary, members, video, audio = self._item(post)
        found = self.read(post["id"], primary, members, video, audio)
        if found:
            return found
        part = self._part(self._timeline(post["id"], video, audio, members), post["id"], video, audio, members)
        return {"post_id": post["id"], "position": 0.0, "duration": part.get("duration"), "finished": False,
                "updated_at": None, "device": None, "player": None}

    def changed_since(self, since: str, limit: int = 200) -> dict:
        """Every episode whose progress was saved at or after a time (v0.35), oldest save first, for the media
        coordinator to catch up after a restart or a dropped stream. Each with its place in every version's own
        timeline, so the coordinator writes Jellyfin and TubeArchivist without asking again per version."""
        rows = self.db.q("SELECT post_id, updated_at FROM progress WHERE updated_at >= ? ORDER BY updated_at, post_id "
                         "LIMIT ?", (since, limit + 1))
        more = len(rows) > limit
        rows = rows[:limit]
        out, seen = [], set()
        for r in rows:
            post = self.db.post(r["post_id"])
            if not post:
                continue
            primary, members, video, audio = self._item(post)
            if primary["id"] in seen:
                continue
            seen.add(primary["id"])
            found = self.read(primary["id"], primary, members, video, audio)
            if not found:
                continue
            versions = []
            for m in members:
                version = Serializer.version_of(m)
                if version is None:
                    continue
                at = self.read(m["id"], primary, members, video, audio)
                if at:
                    versions.append({"post_id": m["id"], "version": version, "position": at["position"],
                                     "duration": at["duration"], "handed_over": bool(m.get("handover")
                                                                                     and m["handover"].get("status") == "done"
                                                                                     and version == "video")})
            out.append({"item_id": primary["id"], **found, "versions": versions})
        return {"items": out, "more": more, "next_since": rows[-1]["updated_at"] if rows else since}

    def of_item(self, primary: dict, members: list[dict], video: dict | None, audio: dict | None) -> dict | None:
        """The item's progress in its main post's timeline (contract v0.10), or None when it was never played."""
        return self.read(primary["id"], primary, members, video, audio)

    def read(self, post_id: int, primary: dict, members: list[dict], video: dict | None,
             audio: dict | None) -> dict | None:
        timeline = self._timeline(post_id, video, audio, members)
        part = self._part(timeline, post_id, video, audio, members)
        duration = part.get("duration")
        ids = [m["id"] for m in members]
        marks = ",".join("?" * len(ids))
        # One row per item; older ones may still sit under one of its other posts
        row = self.db.one(f"SELECT * FROM progress WHERE post_id IN ({marks}) ORDER BY updated_at DESC LIMIT 1", ids)
        if not row:
            return None
        saved_in = row["timeline"]
        if saved_in is None:  # saved before v0.9: in the timeline of the post it was saved under
            saved_in = self._timeline(row["post_id"], video, audio, members) or "audio"
        # A YouTube upload's timeline is saved with its post ("youtube:85285", 0.24.0), as an episode can have several
        saved_from = None
        if saved_in.startswith("youtube:"):
            saved_in, saved_from = "youtube", int(saved_in.split(":", 1)[1])
        src_shift = self._upload_shift(members, saved_from) or 0.0
        dest_shift = self._upload_shift(members, post_id) or 0.0 if timeline == "youtube" else 0.0
        sync = self.ser.sync_of(primary, video, audio)
        position = self._convert(row["position"] or 0.0, saved_in, timeline, sync["offset"] if sync else 0.0,
                                 src_shift, dest_shift)
        if duration:
            position = min(position, duration)
        if saved_in == timeline and duration is None:
            duration = row["duration"]
        return {"post_id": post_id, "position": round(max(0.0, position), 2), "duration": duration,
                "finished": bool(row["finished"]), "updated_at": row["updated_at"],
                "device": row["device"], "player": row["player"]}

    @staticmethod
    def when(value) -> str | None:
        """A time an app says progress was made, in UTC, no later than now. None when it didn't say."""
        if not value:
            return None
        try:
            t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("updated_at isn't an ISO 8601 time") from None
        if t.tzinfo is None:
            raise ValueError("updated_at needs a UTC offset")
        return min(t.astimezone(timezone.utc).isoformat(timespec="seconds"), now())

    def set(self, post: dict, body: dict) -> dict:
        """Save progress. An app sending progress made offline gives updated_at, the time it was made; the archiver
        then keeps whichever is newer, so a late save can't undo listening done since (contract v0.11)."""
        primary, members, video, audio = self._item(post)
        timeline = self._timeline(post["id"], video, audio, members)
        made = self.when(body.get("updated_at"))
        device, player = self.label(body.get("device")), self.label(body.get("player"))
        position = max(0.0, float(body.get("position") or 0))
        finished = body.get("finished")
        if finished is None:
            # Left to the archive (v0.22): watched once close enough to the end of the version played
            part = self._part(timeline, post["id"], video, audio, members)
            length = body.get("duration") or part.get("duration")
            if length:
                finished = self.near_end(position, float(length))
            else:
                finished = bool((self.get(post) or {}).get("finished"))
        ids = [m["id"] for m in members if m["id"] != primary["id"]]
        with self.db.lock:
            if made:
                marks = ",".join("?" * len(members))
                newest = self.db.one(f"SELECT MAX(updated_at) AS t FROM progress WHERE post_id IN ({marks})",
                                     [m["id"] for m in members])
                if newest and newest["t"] and newest["t"] > made:
                    return self.get(post)
            if ids:
                self.db.x(f"DELETE FROM progress WHERE post_id IN ({','.join('?' * len(ids))})", ids)
            self.db.upsert("progress", "post_id", {
                "post_id": primary["id"], "position": position,
                "duration": body.get("duration"), "finished": bool(finished),
                "timeline": f"youtube:{post['id']}" if timeline == "youtube" else timeline, "updated_at": made or now(),
                "device": device, "player": player})
        out = self.get(post)
        # On the stream (v0.34), for the media coordinator to copy to Jellyfin and TubeArchivist: which item, and the
        # place in the timeline of the post it was saved to; each version's own place is GET /api/progress/{postId}
        live.publish("progress", {"item_id": primary["id"], **out})
        return out

    @staticmethod
    def label(value) -> str | None:
        """Which device and which player made a save (v0.33), as the app names them: kept as given, up to 64
        characters, so a coordinator can tell its own saves from others' and apps can tell players apart."""
        if value is None:
            return None
        if not isinstance(value, (str, int)):
            raise ValueError("device and player are strings")
        text = str(value).strip()[:64]
        return text or None

    def watched_left(self) -> float:
        """Seconds before the end at which an episode counts as watched (the setting is in minutes)."""
        try:
            minutes = float(self.db.setting("watched_minutes_left"))
        except (TypeError, ValueError):
            minutes = 2.0
        return round(min(max(minutes, 0.0), 60.0) * 60, 1)

    def near_end(self, position: float, length: float) -> bool:
        """Close enough to the end to count as watched: within the setting, or in the last 5% of a video too
        short for it, and at the very end (within a second) when the setting is 0."""
        if length <= 0:
            return False
        return length - position <= max(1.0, min(self.watched_left(), length * 0.05))
