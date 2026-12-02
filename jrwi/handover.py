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
"""

from __future__ import annotations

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


def youtube_version(members: list[dict]) -> tuple[dict, dict] | None:
    """(post, embed) of the YouTube video in an item, if it has one."""
    for m in members:
        for e in m["embeds"] or []:
            if e.get("kind") == "youtube" and e.get("youtube_id"):
                return m, e
    return None


def candidates(db: Db, paths: Paths) -> list[dict]:
    """Items with an archived video and a YouTube version, one entry per archived video."""
    out = []
    for post in db.q("SELECT * FROM posts WHERE media LIKE '%\"video\"%' ORDER BY published DESC, id DESC"):
        v = (post["media"] or {}).get("video") or {}
        if not v.get("path") or not (paths.media / v["path"]).is_file():
            continue
        primary = (db.post(post["pair_id"]) if post["pair_id"] else None) or post
        members = members_of(db, primary)
        found = youtube_version(members)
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


def _match(post: dict, ours: float | None, videos: list[dict], names: list[str],
           loose: bool = True) -> tuple[dict, str] | None:
    """TubeArchivist's video that's this post's YouTube version, and how it was told: the same title, as the site's
    own YouTube posts have (when the title numbers an episode, or the lengths agree too); or, with `loose`, the same
    show, number and episode name with the same length, an aftershow only matching an aftershow."""
    same_length = lambda v: ours is not None and v["duration"] is not None and abs(ours - v["duration"]) <= TOLERANCE
    title = organize.base_title(post["title"])
    numbered = organize.episode_number(post["title"] or "") is not None
    exact = [v for v in videos if organize.base_title(v["title"]) == title and (numbered or same_length(v))]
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
    candidates = []
    for post in db.q("SELECT * FROM posts WHERE media LIKE '%\"video\"%' ORDER BY published DESC, id DESC"):
        v = (post["media"] or {}).get("video") or {}
        if not v.get("path") or not (paths.media / v["path"]).is_file():
            continue
        primary = (db.post(post["pair_id"]) if post["pair_id"] else None) or post
        if not youtube_version(members_of(db, primary)):
            candidates.append(post)
    # The same titles first, for every episode, then the looser match for what's left
    found = 0
    for loose in (False, True):
        for post in list(candidates):
            if not videos or (stop_event is not None and stop_event.is_set()):
                break
            h = post.get("handover") or {}
            rejected = set(h.get("rejected") or [])
            hit = _match(post, ((post["media"] or {}).get("video") or {}).get("duration"),
                         [x for x in videos if x["youtube_id"] not in rejected],
                         names_by_show.get(post["show_id"] or "", []), loose)
            if hit:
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
