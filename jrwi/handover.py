"""Handing an episode's video over to TubeArchivist once it's on YouTube.

Riptide, and other shows at times, go up on the members site first as a members-only video, and on YouTube later.
The site then adds a post that embeds the YouTube video (dated like the first one) and takes the members-only post
down. Both end up in one item here, which then has an archived video and a YouTube version.

Once TubeArchivist has downloaded that YouTube video, keeping the archived copy too only doubles the space, so the
archived video is deleted and the item plays from YouTube (TubeArchivist) like any other YouTube-only episode. That
only happens when the two are the same video: TubeArchivist's copy must be within TOLERANCE seconds of the archived
one's length. Otherwise both are kept and the admin page says why, so the user can decide.

Before deleting, the two videos are lined up (as video and audio are) to find how much later the same moment is on
YouTube. Positions saved in the video's timeline and the audio's sync offset are moved by that much, so resuming
still lands in the same place.

Since 0.14.14 (asked for by the user on 2026-11-29) the archiver also looks in TubeArchivist itself, for an episode
whose YouTube version the site hasn't posted: among TubeArchivist's videos from the channels the site's YouTube posts
come from, one with the same title, or the same show, number and name and the same length. That video is added to the
members-only post as a YouTube embed marked found_in "tubearchivist", which a re-read keeps, and is then handed over as
above. The admin page can turn a wrong one down ("rejected"), and it isn't found again.

What's recorded on the post with the archived video (posts.handover):
  status: "waiting" (TubeArchivist doesn't have it yet), "differs" (lengths don't match), "ready" (it could go,
          but deleting is turned off in Settings), "done" (deleted), or "keep" (the user keeps it)
  youtube_id, youtube_post, youtube_url, checked_at, archived_duration, ta_duration, and for "done": at, shift,
  shift_checked, freed (bytes)
  force: True when the user asked to delete it anyway
  found_in, found_by, found_at (0.14.14): "tubearchivist", how it was matched and when, for a YouTube version found
          in TubeArchivist rather than posted on the site; rejected: YouTube IDs the user turned down for this post
  yt_shift, yt_shift_checked, yt_shift_for, yt_shift_at (0.14.8): while the archived video is kept, how much later the
          same moment is in TubeArchivist's copy (youtube = archived + yt_shift), measured once per copy, so the
          YouTube post's transcript lines can be given in its own timeline. yt_shift is None when it couldn't be told.

Several YouTube videos for one episode (0.24.0, asked for by the user on 2026-12-26, for Apotheosis #1, whose first
post embeds an unlisted video TubeArchivist can't get and whose later post embeds the public re-upload): every
YouTube video of an item's posts is one of its versions, and the one the item plays (its `video`, what's handed over
to and lined up with) is picked by youtube_version: the user's pick on the admin page, else one TubeArchivist has,
else the one closest in length to the episode's other versions, else the newest. The others stay playable: their gap
to the picked one is measured through TubeArchivist's copies (measure_others) and kept on their own post as
yt_shift, as for a kept archived video's upload above, so progress and transcripts follow each in its own timeline.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from . import live, organize
from .config import Paths
from .db import Db, now
from .site.download import glob_escape
from .sync import find_offset, probe_duration
from .tubearchivist import TaError, TubeArchivist

log = logging.getLogger(__name__)

TOLERANCE = 10.0   # seconds the two lengths may differ by and still count as the same video
MEASURE_PER_RUN = 10   # gaps measured for kept archived videos per check (each reads about ten minutes of both)
STATUSES = {
    "waiting": "Waiting for TubeArchivist to download the YouTube version.",
    "differs": "TubeArchivist has the YouTube version, but its length differs, so the archived video is kept.",
    "ready": "TubeArchivist has the same video. Deleting archived videos is turned off in Settings, so it's kept.",
    "done": "The archived video was deleted because TubeArchivist has the same video from YouTube.",
    "keep": "You keep the archived video, even though it's on YouTube.",
}


def members_of(db: Db, primary: dict) -> list[dict]:
    return [primary] + db.q("SELECT * FROM posts WHERE pair_id=? ORDER BY id", (primary["id"],))


def youtube_versions(members: list[dict]) -> list[tuple[dict, dict]]:
    """Every YouTube video of an item, as (post, embed), each once, in the order of the item's posts: each post's own
    (the first it embeds, as a post with a trailer further down has that too) and those found in TubeArchivist."""
    out, seen = [], set()
    for m in members:
        own = False
        for e in m["embeds"] or []:
            yid = e.get("youtube_id")
            if e.get("kind") != "youtube" or not yid:
                continue
            if not e.get("found_in"):
                if own:
                    continue
                own = True
            if yid not in seen:
                seen.add(yid)
                out.append((m, e))
    return out


def ta_has(db: Db, youtube_id: str) -> bool:
    """Whether TubeArchivist has this video, as far as the archiver last heard."""
    r = db.one("SELECT duration, channel_id FROM youtube_videos WHERE youtube_id=?", (youtube_id,))
    if r and r["duration"] is not None and r["channel_id"]:
        return True
    return db.one("SELECT 1 AS x FROM ta_videos WHERE youtube_id=?", (youtube_id,)) is not None


def ta_lacks(db: Db, youtube_id: str) -> bool:
    """Whether TubeArchivist was asked about this video and didn't have it (not just: not asked yet)."""
    r = db.one("SELECT duration, checked_at FROM youtube_videos WHERE youtube_id=?", (youtube_id,))
    return bool(r and r["checked_at"] and r["duration"] is None) and not ta_has(db, youtube_id)


def choice(db: Db, item_id: int) -> dict:
    r = db.one("SELECT * FROM youtube_choice WHERE item_id=?", (item_id,))
    rejected = (r["rejected"] if r else None) or "[]"
    if isinstance(rejected, str):
        rejected = json.loads(rejected)
    return {"youtube_id": r["youtube_id"] if r else None, "rejected": list(rejected or [])}


def reference_length(members: list[dict]) -> float | None:
    """The length the episode's YouTube versions are held against: its archived video's, else its audio's."""
    for part in ("video", "audio"):
        for m in members:
            d = ((m["media"] or {}).get(part) or {}).get("duration")
            if d:
                return float(d)
    return None


def ranked(db: Db, members: list[dict]) -> list[dict]:
    """An item's YouTube versions, the one it plays first (0.24.0): the user's pick; then those TubeArchivist has;
    then the closest in length to the episode's archived video or audio; then the newest upload. Each as
    {post, embed, youtube_id, in_ta, duration, published, picked, why}."""
    pick = choice(db, members[0]["id"])["youtube_id"]
    ref = reference_length(members)
    out = []
    for post, e in youtube_versions(members):
        yid = e["youtube_id"]
        yv = db.one("SELECT duration FROM youtube_videos WHERE youtube_id=?", (yid,)) or {}
        tv = db.one("SELECT duration, published FROM ta_videos WHERE youtube_id=?", (yid,)) or {}
        duration = yv.get("duration") or tv.get("duration") or post.get("duration")
        out.append({"post": post, "embed": e, "youtube_id": yid, "in_ta": ta_has(db, yid), "duration": duration,
                    "published": tv.get("published") or post.get("published_at") or post.get("published") or "",
                    "picked": yid == pick})
    out.sort(key=lambda v: v["published"], reverse=True)   # newest first, as the last tie-break
    out.sort(key=lambda v: (not v["picked"], not v["in_ta"],
                            abs(v["duration"] - ref) if ref and v["duration"] else float("inf")))
    if out:
        top = out[0]
        top["why"] = ("your pick" if top["picked"] else
                      "the only one" if len(out) == 1 else
                      "TubeArchivist has it" if top["in_ta"] and not all(v["in_ta"] for v in out) else
                      "closest in length to the episode" if ref and top["duration"] else "the newest upload")
    return out


def youtube_version(members: list[dict], db: Db | None = None) -> tuple[dict, dict] | None:
    """(post, embed) of the YouTube video an item plays. With db, picked among several as ranked() says; without,
    the first one."""
    if db is not None:
        r = ranked(db, members)
        return (r[0]["post"], r[0]["embed"]) if r else None
    found = youtube_versions(members)
    return found[0] if found else None


def pick(db: Db, item_id: int, youtube_id: str | None) -> None:
    """The user's pick of the YouTube video an episode plays, or None to leave it to the archiver."""
    old = choice(db, item_id)
    db.x("INSERT INTO youtube_choice (item_id, youtube_id, rejected, at) VALUES (?, ?, ?, ?) "
         "ON CONFLICT(item_id) DO UPDATE SET youtube_id=excluded.youtube_id, at=excluded.at",
         (item_id, youtube_id, json.dumps(old["rejected"]), now()))


def reject(db: Db, members: list[dict], youtube_id: str) -> None:
    """A YouTube video found in TubeArchivist that isn't this episode's: taken off whichever post has it, and not
    matched to it again."""
    hit = False
    for m in members:
        embeds = m["embeds"] or []
        keep = [e for e in embeds if not (e.get("found_in") == "tubearchivist" and e.get("youtube_id") == youtube_id)]
        if len(keep) != len(embeds):
            hit = True
            db.update("posts", "id", m["id"], {"embeds": keep})
            h = m.get("handover") or {}
            if h.get("youtube_id") == youtube_id and h.get("status") != "done":
                db.update("posts", "id", m["id"], {"handover": {"rejected": sorted(set(h.get("rejected") or [])
                                                                                    | {youtube_id})}})
    if not hit:
        raise ValueError("only a YouTube video found in TubeArchivist can be turned down here")
    old = choice(db, members[0]["id"])
    db.x("INSERT INTO youtube_choice (item_id, youtube_id, rejected, at) VALUES (?, ?, ?, ?) "
         "ON CONFLICT(item_id) DO UPDATE SET youtube_id=excluded.youtube_id, rejected=excluded.rejected, at=excluded.at",
         (members[0]["id"], None if old["youtube_id"] == youtube_id else old["youtube_id"],
          json.dumps(sorted(set(old["rejected"]) | {youtube_id})), now()))


def candidates(db: Db, paths: Paths) -> list[dict]:
    """Items with an archived video and a YouTube version, one entry per archived video."""
    out = []
    for post in db.q("SELECT * FROM posts WHERE media LIKE '%\"video\"%' ORDER BY published DESC, id DESC"):
        v = (post["media"] or {}).get("video") or {}
        if not v.get("path") or not (paths.media / v["path"]).is_file():
            continue
        primary = (db.post(post["pair_id"]) if post["pair_id"] else None) or post
        members = members_of(db, primary)
        found = youtube_version(members, db)
        if found:
            out.append({"post": post, "primary": primary, "members": members, "yt_post": found[0],
                        "youtube_id": found[1]["youtube_id"], "youtube_url": found[1]["url"]})
    return out


LIST_PAGES_PER_CHECK = 40   # pages of a channel's videos read from TubeArchivist per check (25 videos a page)


def show_channels(db: Db) -> list[str]:
    """The YouTube channels the site's YouTube posts come from, as TubeArchivist says (two posts or more, so a
    one-off embed of someone else's video doesn't count)."""
    return [r["channel_id"] for r in db.q("SELECT channel_id, COUNT(*) AS n FROM youtube_videos WHERE channel_id IS "
                                          "NOT NULL GROUP BY channel_id HAVING n >= 2 ORDER BY n DESC")]


def list_channels(db: Db, ta: TubeArchivist, channels: list[str], stop_event=None) -> int:
    """Bring the archiver's list of TubeArchivist's videos from these channels up to date, newest download first:
    the whole list once, LIST_PAGES_PER_CHECK pages a check, then only until a page brings nothing new. Returns how
    many videos were new."""
    state = db.setting("ta_listing") or {}
    pages = new = 0
    for ch in channels:
        st = dict(state.get(ch) or {"complete": False, "page": 1})
        page = 1 if st.get("complete") else int(st.get("page") or 1)
        while pages < LIST_PAGES_PER_CHECK and not (stop_event is not None and stop_event.is_set()):
            videos, more = ta.channel_videos(ch, page)
            pages += 1
            fresh = 0
            for v in videos:
                existed = db.one("SELECT 1 AS x FROM ta_videos WHERE youtube_id=?", (v["youtube_id"],))
                size = v.get("media_size")
                db.x("INSERT INTO ta_videos (youtube_id, channel_id, title, published, duration, size, seen_at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(youtube_id) DO UPDATE SET title=excluded.title, "
                     "duration=excluded.duration, size=excluded.size, seen_at=excluded.seen_at",
                     (v["youtube_id"], ch, v.get("title") or "", v.get("published"), TubeArchivist.duration(v),
                      size if isinstance(size, int) else None, now()))
                fresh += not existed
            new += fresh
            if not more:
                st = {"complete": True, "page": 1}
                break
            if st.get("complete") and not fresh:
                break   # caught up with what was listed before
            page += 1
            if not st.get("complete"):
                st["page"] = page
        state[ch] = st
    db.set_setting("ta_listing", state)
    return new


def title_key(title: str | None) -> str:
    """A title as the site's posts and the YouTube uploads both write it, for telling them apart: the site writes
    "Shattered Worlds, Crossing Fates | JRWI Apotheosis Episode 1 (Video)" where YouTube has "Shattered Worlds,
    Crossing Fates | Just Roll With It: Apotheosis #1" (0.24.0), so the show's long or short name and "Episode" go."""
    t = f" {organize.base_title(title)} "
    for words in (" just roll with it ", " jrwi ", " episode ", " ep "):
        t = t.replace(words, " ")
    return " ".join(t.split())


def _match(post: dict, ours: float | None, videos: list[dict], names: list[str],
           loose: bool = True) -> tuple[dict, str] | None:
    """TubeArchivist's video that's this post's YouTube version, and how it was told: the same title, as the site's
    own YouTube posts have (when the title numbers an episode, or the lengths agree too); or, with `loose`, the same
    show, number and episode name with the same length, an aftershow only matching an aftershow."""
    same_length = lambda v: ours is not None and v["duration"] is not None and abs(ours - v["duration"]) <= TOLERANCE
    title = title_key(post["title"])
    numbered = organize.episode_number(post["title"] or "") is not None
    exact = [v for v in videos if title_key(v["title"]) == title and (numbered or same_length(v))]
    if exact:
        exact.sort(key=lambda v: abs((v["duration"] or 0) - (ours or 0)))
        return exact[0], "the same title" + (" and length" if same_length(exact[0]) else "")
    if not loose or post.get("episode") is None:
        return None
    key = organize.name_key(post["title"], names)
    rolled = "just rolled with it" in organize.norm(post["title"])
    for v in videos:
        t = f" {organize.norm(v['title'])} "
        theirs = organize.name_key(v["title"], names)
        if (same_length(v) and organize.episode_number(v["title"] or "") == post["episode"] and key and theirs
                and organize.names_match(key, theirs) and (" just rolled with it " in t) == rolled
                and any(f" {n} " in t for n in names if n)):
            return v, "the same show, number, name and length"
    return None


def find_in_ta(db: Db, paths: Paths, settings: dict, status=None, stop_event=None) -> dict:
    """Find the YouTube version, in TubeArchivist, of archived videos the site hasn't posted one for (0.14.14)."""
    ta = TubeArchivist.from_settings(settings)
    if not ta.configured:
        return {}
    channels = show_channels(db)
    if not channels:
        db.set_setting("ta_find", {"at": now(), "found": 0,
                                   "note": "No YouTube channel known yet: it's learned from the site's YouTube posts"})
        return {}
    if status:
        status.begin("tubearchivist")
        status.set(detail="looking in TubeArchivist for episodes the site hasn't posted on YouTube")
    try:
        listed = list_channels(db, ta, channels, stop_event)
    except TaError as e:
        log.warning("TubeArchivist: %s", e)
        db.set_setting("ta_find", {"at": now(), "found": 0, "note": str(e)})
        return {}
    marks = ",".join("?" * len(channels))
    taken = {e.get("youtube_id") for p in db.q("SELECT embeds FROM posts WHERE embeds LIKE '%youtube%'")
             for e in p["embeds"] or []}
    videos = [v for v in db.q(f"SELECT * FROM ta_videos WHERE channel_id IN ({marks})", channels)
              if v["youtube_id"] not in taken]
    names_by_show: dict[str, list[str]] = {}
    for n, sid in organize.show_tag_names(db):
        names_by_show.setdefault(sid, []).append(organize.norm(n))
    candidates, wanted = [], set()
    for post in db.q("SELECT * FROM posts WHERE media LIKE '%\"video\"%' ORDER BY published DESC, id DESC"):
        v = (post["media"] or {}).get("video") or {}
        if not v.get("path") or not (paths.media / v["path"]).is_file():
            continue
        primary = (db.post(post["pair_id"]) if post["pair_id"] else None) or post
        found = youtube_versions(members_of(db, primary))
        # No YouTube version, or only ones TubeArchivist can't get (an unlisted first upload, say: 0.24.0)
        if not found or all(ta_lacks(db, e["youtube_id"]) for _, e in found):
            candidates.append(post)
            wanted.add(primary["id"])
    # Episodes with no archived video whose YouTube videos TubeArchivist can't get, such as Apotheosis #1's unlisted
    # first upload (0.24.0): their re-upload in TubeArchivist is found the same way, held against their audio's length
    for primary in db.q("SELECT * FROM posts WHERE pair_id IS NULL AND embeds LIKE '%youtube%' "
                        "ORDER BY published DESC, id DESC"):
        if primary["id"] in wanted or primary["status"] == "gone":
            continue
        members = members_of(db, primary)
        found = youtube_versions(members)
        if found and all(ta_lacks(db, e["youtube_id"]) for _, e in found) \
                and not any(((m["media"] or {}).get("video") or {}).get("path") for m in members):
            ref = reference_length(members)
            candidates.append({**primary, "_ref": ref, "_youtube_only": True})
    # The same titles first, for every episode, then the looser match for what's left
    found = 0
    for loose in (False, True):
        for post in list(candidates):
            if not videos or (stop_event is not None and stop_event.is_set()):
                break
            h = post.get("handover") or {}
            item_id = post["pair_id"] or post["id"]
            rejected = set(h.get("rejected") or []) | set(choice(db, item_id)["rejected"])
            ours = post["_ref"] if post.get("_youtube_only") else ((post["media"] or {}).get("video") or {}).get("duration")
            hit = _match(post, ours,
                         [x for x in videos if x["youtube_id"] not in rejected],
                         names_by_show.get(post["show_id"] or "", []), loose)
            if hit:
                if post.get("_youtube_only"):
                    link_found_youtube(db, post, *hit)
                else:
                    link_found(db, post, h, *hit)
                candidates.remove(post)
                videos = [x for x in videos if x["youtube_id"] != hit[0]["youtube_id"]]
                found += 1
    db.set_setting("ta_find", {"at": now(), "found": found, "listed": listed, "channels": len(channels), "note": None})
    return {"found": found, "listed": listed}


def link_found(db: Db, post: dict, h: dict, video: dict, how: str) -> None:
    """Add TubeArchivist's video to the post as its YouTube version, for the hand-over to take up."""
    url = f"https://www.youtube.com/watch?v={video['youtube_id']}"
    embeds = list(post["embeds"] or []) + [{"kind": "youtube", "url": url, "youtube_id": video["youtube_id"],
                                            "found_in": "tubearchivist"}]
    db.update("posts", "id", post["id"], {"embeds": embeds})
    remember(db, post["id"], h, status=h.get("status") or "waiting", youtube_id=video["youtube_id"],
             youtube_post=post["id"], youtube_url=url, found_in="tubearchivist", found_by=how, found_at=now())
    db.x("INSERT INTO youtube_videos (youtube_id, duration, size, checked_at, channel_id) VALUES (?, ?, ?, ?, ?) "
         "ON CONFLICT(youtube_id) DO NOTHING",
         (video["youtube_id"], video["duration"], video["size"], now(), video["channel_id"]))
    log.info("found %s's YouTube version in TubeArchivist (%s), by %s", post["id"], video["youtube_id"], how)


def link_found_youtube(db: Db, post: dict, video: dict, how: str) -> None:
    """Add TubeArchivist's video to an episode that has no archived video and whose own YouTube videos TubeArchivist
    can't get (0.24.0), as another YouTube version, which it then plays as the one TubeArchivist has."""
    url = f"https://www.youtube.com/watch?v={video['youtube_id']}"
    fresh = db.post(post["id"])
    embeds = list(fresh["embeds"] or []) + [{"kind": "youtube", "url": url, "youtube_id": video["youtube_id"],
                                             "found_in": "tubearchivist", "found_by": how, "found_at": now()}]
    db.update("posts", "id", post["id"], {"embeds": embeds})
    db.x("INSERT INTO youtube_videos (youtube_id, duration, size, checked_at, channel_id) VALUES (?, ?, ?, ?, ?) "
         "ON CONFLICT(youtube_id) DO NOTHING",
         (video["youtube_id"], video["duration"], video["size"], now(), video["channel_id"]))
    log.info("found another YouTube version of %s in TubeArchivist (%s), by %s", post["id"], video["youtube_id"], how)


MEASURE_OTHERS_PER_RUN = 5   # other YouTube versions lined up with the one an episode plays, per check


def measure_others(db: Db, paths: Paths, settings: dict, stop_event=None) -> int:
    """For episodes that play a YouTube video and have other YouTube versions TubeArchivist has too (0.24.0), how
    much later the same moment is in each other one (other = played + yt_shift), kept on the other version's post as
    a kept archived video's upload is (yt_shift, yt_shift_checked, yt_shift_for), so progress and transcripts are
    given in its own timeline. Measured once per pair of copies. Returns how many were measured."""
    ta = TubeArchivist.from_settings(settings)
    if not ta.configured:
        return 0
    done = 0
    for primary in db.q("SELECT * FROM posts WHERE pair_id IS NULL AND id IN (SELECT pair_id FROM posts "
                        "WHERE embeds LIKE '%youtube%') ORDER BY published DESC, id DESC"):
        # Only an item whose other versions are posts of their own: each post's timeline is its one YouTube video
        if done >= MEASURE_OTHERS_PER_RUN or (stop_event is not None and stop_event.is_set()):
            break
        members = members_of(db, primary)
        if any(((m["media"] or {}).get("video") or {}).get("path") and (paths.media / m["media"]["video"]["path"]).is_file()
               for m in members):
            continue   # an archived video: its YouTube upload is lined up with it by run()
        versions = [v for v in ranked(db, members) if v["in_ta"]]
        if len(versions) < 2:
            continue
        main = versions[0]
        for other in versions[1:]:
            post = other["post"]
            h = db.post(post["id"]).get("handover") or {}
            if post["id"] == main["post"]["id"] or h.get("status") or h.get("youtube_id"):
                continue   # on the played one's own post, or a post with a hand-over of its own
            key = {"main": main["youtube_id"], "youtube_id": other["youtube_id"],
                   "main_duration": main["duration"], "duration": other["duration"]}
            if h.get("yt_shift_for") == key:
                continue
            try:
                a, b = ta.video(main["youtube_id"]), ta.video(other["youtube_id"])
            except TaError as e:
                log.warning("TubeArchivist: %s", e)
                return done
            ua, ub = (ta.file_url(a) if a else None), (ta.file_url(b) if b else None)
            if not ua or not ub:
                continue
            try:
                res = find_offset(ua, ub, TubeArchivist.duration(a), TubeArchivist.duration(b),
                                  video_headers=ta.headers, audio_headers=ta.headers)
            except Exception as e:
                log.warning("couldn't line up two YouTube versions of %s: %s", primary["id"], type(e).__name__)
                continue
            db.update("posts", "id", post["id"], {"handover": {
                **{k: v for k, v in h.items() if not k.startswith("yt_shift")},
                "youtube_post": post["id"], "other_youtube_id": other["youtube_id"],
                "yt_shift": round(float(res["offset"]), 2) if res["checked"] else None,
                "yt_shift_checked": bool(res["checked"]), "yt_shift_for": key, "yt_shift_at": now()}})
            done += 1
    return done


def remember(db: Db, post_id: int, old: dict | None, **fields) -> dict:
    h = {**(old or {}), **fields}
    db.update("posts", "id", post_id, {"handover": h})
    return h


def run(db: Db, paths: Paths, settings: dict, status=None, stop_event=None, only: set[str] | None = None) -> dict:
    """Look at every item with both an archived video and a YouTube version (with only, those whose YouTube video is
    one of these, as TubeArchivist told the media coordinator it has them, v0.34). Returns counts by outcome."""
    ta = TubeArchivist.from_settings(settings)
    counts: dict[str, int] = {}
    found = candidates(db, paths)
    if only is not None:
        found = [c for c in found if c["youtube_id"] in only]
    if found and status:
        status.begin("tubearchivist", total=len(found))
    measured = 0
    for n, c in enumerate(found):
        if stop_event is not None and stop_event.is_set():
            break
        post, h = c["post"], c["post"].get("handover") or {}
        if status:
            status.set(done=n, detail=f"{post['title'] or ''} · does TubeArchivist have it yet?")
        if h.get("status") == "keep":
            # Kept for good: only the gap to TubeArchivist's copy is measured, once, for the YouTube post's transcript
            if ta.configured and "yt_shift_for" not in h and measured < MEASURE_PER_RUN:
                try:
                    video = ta.video(c["youtube_id"])
                except TaError as e:
                    log.warning("TubeArchivist: %s", e)
                    video = None
                if video is not None:
                    youtube_shift(db, paths, ta, c, video, h)
                    measured += 1
            counts["keep"] = counts.get("keep", 0) + 1
            continue
        base = dict(youtube_id=c["youtube_id"], youtube_post=c["yt_post"]["id"], youtube_url=c["youtube_url"],
                    checked_at=now())
        if not ta.configured:
            remember(db, post["id"], h, status="waiting", note="TubeArchivist isn't connected (Settings)", **base)
            counts["waiting"] = counts.get("waiting", 0) + 1
            continue
        try:
            video = ta.video(c["youtube_id"])
        except TaError as e:
            db.set_setting("ta_status", {"ok": False, "message": str(e), "at": now()})
            log.warning("TubeArchivist: %s", e)
            break
        db.set_setting("ta_status", {"ok": True, "message": "reachable", "at": now()})
        if video is None:
            remember(db, post["id"], h, status="waiting", note=None, **base)
            counts["waiting"] = counts.get("waiting", 0) + 1
            continue
        v = post["media"]["video"]
        ours = v.get("duration") or probe_duration(paths.media / v["path"])
        theirs = TubeArchivist.duration(video)
        same = ours is not None and theirs is not None and abs(ours - theirs) <= TOLERANCE
        base.update(archived_duration=ours, ta_duration=theirs, note=None)
        keeps = (not same and not h.get("force")) or (not settings.get("handover", True) and not h.get("force"))
        if keeps and measured < MEASURE_PER_RUN and h.get("yt_shift_for") != shift_key(c, video, v):
            h = youtube_shift(db, paths, ta, c, video, h)
            measured += 1
        if not same and not h.get("force"):
            remember(db, post["id"], h, status="differs", **base)
            counts["differs"] = counts.get("differs", 0) + 1
            continue
        if not settings.get("handover", True) and not h.get("force"):
            remember(db, post["id"], h, status="ready", **base)
            counts["ready"] = counts.get("ready", 0) + 1
            continue
        hand_over(db, paths, ta, c, video, ours, theirs, base)
        counts["done"] = counts.get("done", 0) + 1
    return counts


def shift_key(c: dict, video: dict, v: dict) -> dict:
    """What a measured gap belongs to: the YouTube video, TubeArchivist's copy of it and the archived file."""
    return {"youtube_id": c["youtube_id"], "ta_duration": TubeArchivist.duration(video), "file_size": v.get("size")}


def youtube_shift(db: Db, paths: Paths, ta: TubeArchivist, c: dict, video: dict, h: dict) -> dict:
    """While the archived video is kept, how much later the same moment is in TubeArchivist's copy of the YouTube
    version (youtube = archived + yt_shift), lined up as the hand-over does, so the YouTube post's transcript can be
    given in its own timeline (the Tubedroid chat's suggestion 13, 0.14.8). A copy that can't be lined up with
    confidence is remembered as such (yt_shift None) and not measured again; one that couldn't be read is tried again
    at the next check. Returns the handover record."""
    post = c["post"]
    v = post["media"]["video"]
    url = ta.file_url(video)
    if not url:
        return h
    ours = v.get("duration") or probe_duration(paths.media / v["path"])
    try:
        r = find_offset(paths.media / v["path"], url, ours, TubeArchivist.duration(video), audio_headers=ta.headers)
    except Exception as e:
        log.warning("couldn't line up %s with TubeArchivist's copy: %s", post["id"], type(e).__name__)
        return h
    log.info("the YouTube version of %s is %s", post["id"],
             f"{r['offset']:+.2f} s from the archived video" if r["checked"] else "not clearly lined up with it")
    return remember(db, post["id"], h, yt_shift=round(float(r["offset"]), 2) if r["checked"] else None,
                    yt_shift_checked=bool(r["checked"]), yt_shift_for=shift_key(c, video, v), yt_shift_at=now())


def hand_over(db: Db, paths: Paths, ta: TubeArchivist, c: dict, video: dict, ours: float | None,
              theirs: float | None, base: dict) -> None:
    post, primary, members = c["post"], c["primary"], c["members"]
    v = post["media"]["video"]
    file = paths.media / v["path"]
    # How much later the same moment is in TubeArchivist's copy (youtube position = archived position + shift)
    shift, checked = 0.0, False
    url = ta.file_url(video)
    if url:
        try:
            r = find_offset(file, url, ours, theirs, audio_headers=ta.headers)
            if r["checked"]:
                shift, checked = float(r["offset"]), True
        except Exception as e:  # can't compare: the lengths matched, so assume they line up
            log.warning("couldn't line up %s with TubeArchivist's copy: %s", post["id"], type(e).__name__)
    ids = [m["id"] for m in members]
    marks = ",".join("?" * len(ids))
    with db.lock:
        # Positions saved in the video's timeline now belong to the YouTube video's
        if shift:
            db.x(f"UPDATE progress SET position = MAX(0, position + ?) WHERE timeline = 'video' AND post_id IN ({marks})",
                 [shift, *ids])
        # audio = archived + offset, so audio = youtube - shift + offset
        # (when the shift couldn't be measured, the next line-up compares the audio with TubeArchivist's copy instead)
        sync = primary.get("sync") or {}
        if checked and sync.get("checked") and sync.get("video_post") == post["id"]:
            new = {**sync, "offset": round(sync["offset"] - shift, 2), "video_post": c["yt_post"]["id"],
                   "checked": True, "at": now(), "via": "TubeArchivist"}
            new.pop("video_size", None)
            db.update("posts", "id", primary["id"], {"sync": new})
        freed = 0
        for side in file.parent.glob(glob_escape(file.stem) + "*"):
            if side.is_file():
                freed += side.stat().st_size
                side.unlink()
        try:
            live.file_changed(file.resolve().relative_to(paths.media.resolve()).as_posix(), "deleted")
        except ValueError:
            pass
        media = {k: val for k, val in (post["media"] or {}).items() if k != "video"}
        remember(db, post["id"], post.get("handover"), status="done", at=now(), shift=round(shift, 2),
                 shift_checked=checked, freed=freed, force=None, **base)
        db.update("posts", "id", post["id"], {"media": media})
    db.event("video_handed_over", f"The archived video was deleted: TubeArchivist has it from YouTube ({c['youtube_id']})",
             primary["id"], primary["title"] or "")
    log.info("handed %s over to TubeArchivist (%s), freed %d bytes", post["id"], c["youtube_id"], freed)


def set_choice(db: Db, post_id: int, choice: str) -> None:
    """The admin page's choices: "keep" the archived video, "allow" handing it over again, "force" deleting it at the
    next check even though the lengths differ."""
    post = db.post(post_id)
    h = (post or {}).get("handover") or {}
    if not post or not h:
        raise ValueError("this post has no YouTube version to hand over to")
    if h.get("status") == "done" and choice != "keep":
        raise ValueError("the archived video is already deleted")
    if choice == "reject":
        # A YouTube version found in TubeArchivist that isn't this episode's: taken off, and not found again
        if h.get("found_in") != "tubearchivist":
            raise ValueError("only a YouTube version found in TubeArchivist can be turned down here")
        embeds = [e for e in post["embeds"] or [] if not (e.get("found_in") == "tubearchivist"
                                                           and e.get("youtube_id") == h.get("youtube_id"))]
        db.update("posts", "id", post_id, {"embeds": embeds})
        rejected = sorted(set(h.get("rejected") or []) | {h.get("youtube_id")})
        db.update("posts", "id", post_id, {"handover": {"rejected": rejected}})
        return
    if choice == "keep":
        remember(db, post_id, h, status="keep", force=None)
    elif choice == "allow":
        remember(db, post_id, h, status="waiting", force=None)
    elif choice == "force":
        remember(db, post_id, h, status=h.get("status") if h.get("status") != "keep" else "waiting", force=True)
    else:
        raise ValueError("unknown choice")


def is_done(post: dict) -> bool:
    return ((post or {}).get("handover") or {}).get("status") == "done"


def file_of(paths: Paths, post: dict) -> Path | None:
    v = ((post or {}).get("media") or {}).get("video") or {}
    return paths.media / v["path"] if v.get("path") else None
