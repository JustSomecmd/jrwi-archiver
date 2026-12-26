"""Debug data for one post, as one zip from its admin page (0.14.15, asked for by the user on 2026-11-30): what the
archive holds about it and what the archiver makes of it now, for working out what went wrong without asking for
files one at a time.

Never in it: settings, passwords, tokens, cookies, the podcast feed's address, the notification address. Every text
that goes in is scrubbed of the values of those, and of the tokens the site puts in its pages (the form and CSRF
tokens, signed video addresses). The post's video, audio, pictures and attachments are listed, not included."""
from __future__ import annotations

import collections
import html
import json
import logging
import os
import re
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, quote, quote_plus, urlparse

from . import handover
from .crawler import read_gz
from .site import parse as P

log = logging.getLogger(__name__)

LOG_LINES = 5000          # the archiver's newest log lines kept in memory, for the ones about a post
COMMENT_PAGES = 200       # saved comment pages put in at most
REMOVED = "[removed]"

SECRET_SETTINGS = ("site_email", "site_password", "notify_url", "ta_token", "podcast_feed", "api_token",
                   "coordinator_token", "web_password_hash", "session_secret")
SECRET_ENV = ("JRWI_EMAIL", "JRWI_PASSWORD", "JRWI_WEB_PASSWORD", "JRWI_TOKEN")

# ------------------------------------------------------------------ the log

_lines: collections.deque[str] = collections.deque(maxlen=LOG_LINES)
_installed = False
_lock = threading.Lock()


class _Keep(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            _lines.append(self.format(record))
        except Exception:   # a log line that can't be formatted is left out, never an error
            pass


def keep_log() -> None:
    """Keep the newest log lines in memory, so a post's Debug data can carry the ones about it."""
    global _installed
    with _lock:
        if _installed:
            return
        h = _Keep()
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.getLogger().addHandler(h)
        _installed = True


def log_lines_about(ids: list[int], titles: list[str]) -> list[str]:
    words = [re.compile(rf"(?<![\w/.-]){i}(?![\w.-])") for i in ids]
    titles = [t for t in titles if t and len(t) >= 6]
    return [line for line in list(_lines)
            if any(w.search(line) for w in words) or any(t in line for t in titles)]


# ------------------------------------------------------------------ scrubbing

_TAG = re.compile(r"<(input|meta)\b[^>]*>", re.I)
_SECRET_NAME = re.compile(r"""\b(?:name|id)\s*=\s*["'][^"']*(?:token|csrf|password|secret)""", re.I)
_VALUE = re.compile(r"""(\b(?:value|content)\s*=\s*)(["'])(.*?)\2""", re.I | re.S)
_ATTR = re.compile(r"""(\s[\w:-]*(?:token|signature|secret|password)[\w:-]*\s*=\s*)(["'])(.*?)\2""", re.I | re.S)
_QUERY = re.compile(r"""((?:[?&;]|&amp;)(?:[\w-]*token|signature|sig|x-amz-[\w-]+|policy|key-pair-id|key|apikey|"""
                    r"""api_key|expires|secret|jwt|password|auth)=)[^&"'\s<>#]+""", re.I)
_JWT = re.compile(r"\beyJ[\w-]{6,}\.[\w-]{6,}\.[\w-]{4,}")


class Scrubber:
    """Takes secrets out of text: the values of the archiver's own secrets wherever they show up, and the tokens the
    site's pages carry."""

    def __init__(self, settings: dict, cookie_file: Path | None = None) -> None:
        values: set[str] = set()
        for k in SECRET_SETTINGS:
            v = settings.get(k)
            if isinstance(v, str) and v.strip():
                values.add(v.strip())
        for k in SECRET_ENV:
            v = os.environ.get(k)
            if v and v.strip():
                values.add(v.strip())
        for k in ("podcast_feed", "notify_url"):   # their addresses hold the key in the path or the query
            v = settings.get(k)
            if isinstance(v, str) and v.strip():
                u = urlparse(v.strip())
                if len(u.path) >= 8:
                    values.add(u.path)
                values.update(val for _, val in parse_qsl(u.query) if len(val) >= 6)
                if u.password:
                    values.add(u.password)
        if cookie_file is not None and cookie_file.is_file():
            try:
                # Only values long enough to be a session's own; short ones ("true", "en") are everywhere
                values.update(v for c in json.loads(cookie_file.read_text())
                              if len(v := str(c.get("value") or "")) >= 16)
            except (ValueError, OSError, AttributeError):
                pass
        forms: set[str] = set()
        for v in values:
            if len(v) < 4:
                continue
            forms.update({v, html.escape(v), html.escape(v, quote=False), quote(v, safe=""), quote_plus(v),
                          json.dumps(v)[1:-1]})
        self.values = sorted((f for f in forms if len(f) >= 4), key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for v in self.values:
            if v in text:
                text = text.replace(v, REMOVED)
        text = _TAG.sub(self._tag, text)
        text = _ATTR.sub(lambda m: f"{m.group(1)}{m.group(2)}{REMOVED}{m.group(2)}", text)
        text = _QUERY.sub(lambda m: m.group(1) + REMOVED, text)
        return _JWT.sub(REMOVED, text)

    @staticmethod
    def _tag(m: re.Match) -> str:
        tag = m.group(0)
        if not _SECRET_NAME.search(tag):
            return tag
        return _VALUE.sub(lambda v: f"{v.group(1)}{v.group(2)}{REMOVED}{v.group(2)}", tag)


# ------------------------------------------------------------------ what's read now

def _when(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)


def _card_read(frame, url: str, when: datetime) -> dict:
    card = P.parse_card(frame, url, when) if frame is not None and frame.name == "turbo-frame" else None
    meta = frame.select_one(".post__meta") if frame is not None else None
    return {"date_line": meta.get_text(" ", strip=True) if meta is not None else None,
            "date_line_html": str(meta)[:3000] if meta is not None else None,
            "read": card}


def date_line(paths, post: dict) -> str | None:
    """What the saved card's date line says, for the admin page of a post the archiver has no date for."""
    f = paths.archive / "posts" / str(post["id"]) / "card.html.gz"
    if not f.is_file():
        return None
    try:
        meta = P.soup_of(read_gz(f)).select_one(".post__meta")
    except (OSError, ValueError, EOFError):
        return None
    return meta.get_text(" ", strip=True)[:200] if meta is not None else None


def read_now(paths, post: dict) -> dict:
    """What the archiver's parsers make of the post's saved card and page today, with when each was downloaded:
    the card is where the date, title, tags and counts come from."""
    d = paths.archive / "posts" / str(post["id"])
    url = post.get("url") or ""
    out: dict = {"parser_version": P.PARSER_VERSION}
    for name, key in (("card.html.gz", "card"), ("page.html.gz", "page")):
        f = d / name
        if not f.is_file():
            out[key] = None
            continue
        when = _when(f)
        try:
            soup = P.soup_of(read_gz(f))
            if key == "card":
                frame = soup.find("turbo-frame") or soup
                out[key] = {"downloaded": when.isoformat(), **_card_read(frame, url, when)}
            else:
                # A post's own page has its card; a video or audio post's "watch page" has none, only its date line
                frame = P.find_post_scope(soup, post["id"])
                out[key] = {"downloaded": when.isoformat(), "has_card": frame is not None,
                            **_card_read(frame if frame is not None else P.watch_block(soup), url, when)}
        except Exception as e:   # what goes wrong reading it is the point here
            out[key] = {"downloaded": when.isoformat(), "error": f"{type(e).__name__}: {e}"}
    return out


# ------------------------------------------------------------------ the zip

def _listing(root: Path, base: Path) -> list[dict]:
    out = []
    if not root.is_dir():
        return out
    for f in sorted(root.rglob("*")):
        if f.is_file():
            st = f.stat()
            out.append({"path": f.relative_to(base).as_posix(), "size": st.st_size,
                        "modified": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()})
    return out


def _stat(path: Path) -> dict:
    if not path.is_file():
        return {"exists": False}
    st = path.stat()
    return {"exists": True, "size": st.st_size,
            "modified": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()}


def _youtube_ids(posts: list[dict]) -> list[str]:
    ids: list[str] = []
    for p in posts:
        for e in p.get("embeds") or []:
            if e.get("youtube_id") and e["youtube_id"] not in ids:
                ids.append(e["youtube_id"])
        yid = (p.get("handover") or {}).get("youtube_id")
        if yid and yid not in ids:
            ids.append(yid)
    return ids


def write_zip(target: Path, *, db, paths, post: dict, primary: dict, members: list[dict], api: dict,
              transcript: dict | None, version: str, extra: dict | None = None) -> None:
    """Everything about one post, scrubbed, in one zip at `target`."""
    scrub = Scrubber(db.settings(), paths.data / "cookies.json")
    ids = [m["id"] for m in members] or [post["id"]]
    if post["id"] not in ids:
        ids.append(post["id"])
    marks = ",".join("?" * len(ids))
    youtube = _youtube_ids(members or [post])
    ymarks = ",".join("?" * len(youtube))
    show_ids = {post.get("show_id"), post.get("show_override")} | {str(pl).split(":")[0] for pl in post.get("places") or []}
    show_ids.discard(None)
    tags = post.get("tag_ids") or []

    def rows(sql: str, args=()) -> list[dict]:
        return [dict(r) for r in db.q(sql, list(args))]

    media = post.get("media") or {}
    files_on_disk = {
        "post_folder": _listing(paths.archive / "posts" / str(post["id"]), paths.archive),
        "video": ({"path": media["video"].get("path"), **_stat(paths.media / media["video"]["path"])}
                  if (media.get("video") or {}).get("path") else None),
        "audio": ({"path": media["audio"].get("path"), **_stat(paths.archive / media["audio"]["path"])}
                  if (media.get("audio") or {}).get("path") else None),
        "jellyfin": [{"path": f.relative_to(paths.media).as_posix(), **_stat(f)}
                     for f in sorted(paths.media.rglob(f"*[[]jrwi-{post['id']}[]]*")) if f.is_file()]
                    if paths.media.is_dir() else [],
    }
    local = datetime.now().astimezone()
    parts: dict[str, object] = {
        "post.json": dict(post),
        "item.json": {"item_id": primary["id"], "posts": rows(f"SELECT * FROM posts WHERE id IN ({marks})", ids),
                      "progress": rows(f"SELECT * FROM progress WHERE post_id IN ({marks})", ids),
                      "transcript": transcript},
        "read-now.json": read_now(paths, post),
        "comments.json": [{k: v for k, v in r.items() if k != "raw"}
                          for r in rows("SELECT * FROM comments WHERE post_id=? ORDER BY position", [post["id"]])],
        "youtube.json": {"handover": post.get("handover"),
                         "youtube_videos": rows(f"SELECT * FROM youtube_videos WHERE youtube_id IN ({ymarks})", youtube)
                         if youtube else [],
                         "ta_videos": rows(f"SELECT * FROM ta_videos WHERE youtube_id IN ({ymarks})", youtube)
                         if youtube else [],
                         "ta_find": db.setting("ta_find"), "ta_status": db.setting("ta_status"),
                         "choice": rows("SELECT * FROM youtube_choice WHERE item_id=?", [primary["id"]]),
                         "ranked": [{"youtube_id": v["youtube_id"], "post_id": v["post"]["id"], "in_ta": v["in_ta"],
                                     "duration": v["duration"], "published": v["published"], "why": v.get("why")}
                                    for v in (handover.ranked(db, members) if members else [])]},
        "podcast-feed.json": rows(f"SELECT * FROM feed_items WHERE post_id IN ({marks})", ids),
        "events.json": rows(f"SELECT * FROM events WHERE post_id IN ({marks}) ORDER BY id DESC LIMIT 200", ids),
        "shows-and-tags.json": {
            "shows": rows(f"SELECT * FROM shows WHERE id IN ({','.join('?' * len(show_ids))})", sorted(show_ids))
            if show_ids else [],
            "tags": rows(f"SELECT * FROM tags WHERE id IN ({','.join('?' * len(tags))})", tags) if tags else []},
        "files-on-disk.json": files_on_disk,
        "api.json": api,
        **(extra or {}),
    }
    saved_dir = paths.archive / "posts" / str(post["id"])
    comment_pages = sorted(saved_dir.glob("comments_*.html.gz"))
    about = {
        "post_id": post["id"], "item_id": primary["id"], "title": post.get("title"), "archiver": version,
        "parser_version": P.PARSER_VERSION, "made": datetime.now(timezone.utc).isoformat(),
        "time_zone": {"TZ": os.environ.get("TZ"), "offset": local.strftime("%z"), "local_time": local.isoformat()},
        "left_out": "settings, passwords, tokens, cookies, the podcast feed's and notification addresses (their "
                    "values are replaced by [removed] wherever they showed up, as are the tokens in the site's "
                    "pages); the post's video, audio, pictures and attachments (listed in files-on-disk.json); the "
                    "transcript's lines and words heard (the Transcript panel's own Debug data has those)",
        "comment_pages": {"saved": len(comment_pages), "included": min(len(comment_pages), COMMENT_PAGES)},
        "files": {
            "post.json": "the post as the archive's database holds it",
            "item.json": "every post of its item (its other versions), their progress, the transcript's state",
            "read-now.json": "what this version's parsers read from the saved card and page now, and when each "
                             "was downloaded; the date, title, tags and counts come from the card",
            "comments.json": "the post's comments as stored",
            "youtube.json": "its YouTube versions, what TubeArchivist said about them, the hand-over",
            "podcast-feed.json": "the podcast feed's episodes matched to it",
            "events.json": "events about it (new, handed over)",
            "shows-and-tags.json": "the shows it's placed in and its tags",
            "files-on-disk.json": "its saved files, video, audio and Jellyfin files, with sizes and times",
            "api.json": "the post, its item and their files as the API gives them to the apps",
            "transcript-job.json": "the episode as a job for hearing, as computers that hear it get it now (which "
                                   "models count as having heard its sound), or why it isn't one",
            "tubearchivist.json": "what TubeArchivist says now about its YouTube videos: size, length, when it "
                                  "downloaded and last refreshed each",
            "log.txt": "log lines about it since the archiver last started",
            "saved/": "the pages saved from the site: its card in the feed, its page and its comment pages"},
    }
    titles = [m.get("title") or "" for m in (members or [post])]
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("about.json", scrub(json.dumps(about, ensure_ascii=False, indent=1)))
        for name, value in parts.items():
            z.writestr(name, scrub(json.dumps(value, ensure_ascii=False, indent=1, default=str)))
        z.writestr("log.txt", scrub("\n".join(log_lines_about(ids, titles)) + "\n"))
        for name in ("card.html.gz", "page.html.gz"):
            f = saved_dir / name
            if f.is_file():
                z.writestr("saved/" + name[:-3], scrub(read_gz(f)))
        for f in comment_pages[:COMMENT_PAGES]:
            z.writestr("saved/" + f.name[:-3], scrub(read_gz(f)))
        index = saved_dir / "comments_index.json"
        if index.is_file():
            z.writestr("saved/comments_index.json", scrub(index.read_text()))
