"""The web server: the JSON API for the apps, the archive website and the admin pages."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import io
import json
import logging
import math
import os
import re
import secrets
import subprocess
import threading
import tempfile
import time
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import quote, unquote, urlparse
from xml.sax.saxutils import escape

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response,
                               StreamingResponse)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from .. import CONTRACT, FEATURES, NAME, VERSION
from ..config import SITE_BASE, Paths, new_token
from ..crawler import Archiver
from .. import files as files_mod
from .. import debug, handover, live, podcast, search
from .. import transcripts as transcripts_mod
from .. import updates as updates_mod
from .. import rolled as rolled_mod
from ..db import Db, now
from ..tubearchivist import TaError, TubeArchivist
from ..organize import (ART_SOURCES, GENERIC_TAG_TABS, MAX_PICTURE, MEDIA_KINDS, TABS, add_show, art_choices, audio_art_rel, choose_audio_art,
                        choose_show_art,
                        classify_all, delete_saved_override, drop_shared_show_art, norm, post_pictures, refresh_jellyfin,
                        reorganize, saved_overrides, set_art_override, show_tag_names, tag_role)
from ..scheduler import Scheduler
from .guard import Guard, LoginThrottle, safe_link, safe_next
from .progress import Progress
from .serialize import Serializer, clean_html, files_url, iso, safe_join, tab_name

YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{6,32}")   # YouTube's are 11; tests use others

log = logging.getLogger("jrwi.web")
HERE = Path(__file__).parent


# --------------------------------------------------------------------------- passwords

def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 240_000).hex()
    return f"pbkdf2${salt}${digest}"


def check_password(pw: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
    except ValueError:
        return False
    test = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 240_000).hex()
    return hmac.compare_digest(test, digest)


def human_size(n) -> str:
    if n is None:
        return "?"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"



def nice_date(value) -> str:
    """'2026-11-07' or a full ISO time as the site writes dates: 'Nov 7, 2026'."""
    if not value:
        return ""
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)[:10]
    return f"{d:%b} {d.day}, {d.year}"



def ago(value) -> str:
    """How long ago, the way the site writes it under comments: '4d', '2w', '5mo', '1y'."""
    if not value:
        return ""
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        return ""
    days = (datetime.now(timezone.utc).date() - d).days
    if days < 1:
        return "today"
    if days < 7:
        return f"{days}d"
    if days < 30:
        return f"{days // 7}w"
    if days < 365:
        return f"{days // 30}mo"
    return f"{days // 365}y"


def human_duration(s) -> str:
    if not s:
        return ""
    s = int(s)
    h, m, sec = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


# --------------------------------------------------------------------------- app factory

def create_app(paths: Paths | None = None, start_scheduler: bool = True) -> FastAPI:
    paths = paths or Paths.from_env()
    db = Db(paths.data / "jrwi.db")
    if (dropped := rolled_mod.drop_rolled_episodes(db)):
        log.info("took out %d Rolled matched to another Rolled", dropped)
    for key in ("api_token", "session_secret"):
        if not db.setting(key):
            db.set_setting(key, new_token())
    env_pw = os.environ.get("JRWI_WEB_PASSWORD")
    if env_pw and not db.setting("web_password_hash"):
        db.set_setting("web_password_hash", hash_password(env_pw))

    debug.keep_log()           # the newest log lines, for a post's Debug data (0.14.15)
    drop_shared_show_art(db)   # show art that was really the site's own picture, from before 0.4.1
    classify_all(db)           # sorting rules change between versions (0.6.0: by the site's tags)
    archiver = Archiver(db, paths)
    scheduler = Scheduler(archiver, db)
    ser = Serializer(db, paths)
    scheduler.ser = ser
    transcripts = scheduler.transcripts
    progress = Progress(db, ser)

    @asynccontextmanager
    async def lifespan(_app):
        if start_scheduler:
            scheduler.start()
        yield
        if start_scheduler:
            scheduler.shut_down()

    app = FastAPI(title="JRWI archiver", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.add_middleware(SessionMiddleware, secret_key=db.setting("session_secret"), max_age=60 * 60 * 24 * 30,
                       same_site="lax", session_cookie="jrwi_session")
    app.add_middleware(Guard)   # outermost: security headers on every answer, other sites' forms refused
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(files_url=files_url, human_size=human_size, human_duration=human_duration,
                                 tab_name=tab_name, version=VERSION, quote=quote, nice_date=nice_date, ago=ago,
                                 link=safe_link,
                                 version_name={"video": "Video version", "audio": "Audio version",
                                               "youtube": "YouTube version"})
    app.state.db, app.state.archiver, app.state.scheduler = db, archiver, scheduler

    def viewable(url: str | None) -> dict | None:
        """Whether a post's attachment or document opens in the picture viewer, with its pictures: a picture as it
        is, a PDF page by page (its pages drawn by /api/preview). Anything else opens in the file inspector."""
        if not url or not url.startswith("/files/"):
            return None
        rel = unquote(url[len("/files/"):])
        f = safe_join(paths.archive, rel)
        if not f or not f.is_file():
            return None
        kind = files_mod.type_of(f.name, f)
        if kind == "image":
            return {"kind": "image"}
        if kind == "pdf":
            return {"kind": "pdf", "preview": files_mod.preview_url(f.relative_to(paths.archive.resolve()).as_posix())}
        return None

    templates.env.globals["viewable"] = viewable

    def placed_style(share) -> str:
        bg, fg = transcripts_mod.placed_colour(share)
        return f"background:{bg};color:{fg}"
    templates.env.globals["placed_style"] = placed_style

    # ------------------------------------------------------------------ auth

    def session_ok(request: Request) -> bool:
        return bool(request.session.get("auth")) and request.session.get("pw") == (db.setting("web_password_hash") or "")[-12:]

    def given_token(request: Request) -> str | None:
        given = request.query_params.get("token")
        header = request.headers.get("Authorization", "")
        if header.lower().startswith(("token ", "bearer ")):
            given = header.split(" ", 1)[1].strip()
        return given

    def same(given: str | None, token: str | None) -> bool:
        # As bytes: a token with characters outside ASCII is simply wrong, rather than an error
        return bool(token and given and hmac.compare_digest(given.encode(), token.encode()))

    def token_ok(request: Request) -> bool:
        """The apps' token, or the coordinator's (0.15.0), which can be taken back on its own."""
        given = given_token(request)
        return same(given, db.setting("api_token")) or same(given, db.setting("coordinator_token"))

    def api_auth(request: Request) -> None:
        if not (token_ok(request) or session_ok(request)):
            raise HTTPException(401, "missing or wrong API token")

    class NeedLogin(Exception):
        pass

    def web_auth(request: Request) -> None:
        if not session_ok(request):
            raise NeedLogin()

    @app.exception_handler(NeedLogin)
    def _need_login(request: Request, exc: NeedLogin):
        if not db.setting("web_password_hash"):
            return RedirectResponse("/setup", 303)
        return RedirectResponse(f"/login?next={quote(str(request.url.path))}", 303)

    @app.exception_handler(HTTPException)
    def _http_error(request: Request, exc: HTTPException):
        if request.url.path.startswith(("/api/", "/files/")):
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
        return HTMLResponse(f"<h1>{exc.status_code}</h1><p>{escape(str(exc.detail))}</p><p><a href='/'>Home</a></p>",
                            status_code=exc.status_code)

    def render(request: Request, name: str, **ctx) -> HTMLResponse:
        shows = db.q("SELECT id, name FROM shows ORDER BY sort, name")
        return templates.TemplateResponse(request, name, {
            "shows_nav": shows, "logo": files_url(db.setting("site_logo")), "status": archiver.status.snapshot(),
            "update": updates_mod.status(db), "background": site_background(),
            **ctx})

    def background_art() -> dict | None:
        """The site's background picture as saved, whether or not the web app shows it (contract v0.39)."""
        bg = db.setting("site_background_art")
        if not bg or not bg.get("path") or not (archiver.paths.archive / bg["path"]).is_file():
            return None
        return {"url": files_url(bg["path"]), "position": bg.get("position") or "top center",
                "size": bg.get("size") or "auto", "repeat": bg.get("repeat") or "repeat",
                "width": bg.get("width"), "height": bg.get("height"), "source": bg.get("url")}

    def site_background() -> dict | None:
        """The site's background picture for the web app's pages, when it's saved and switched on."""
        return background_art() if db.setting("site_background") else None

    # ------------------------------------------------------------------ API

    def status_obj() -> dict:
        snap = archiver.status.snapshot()
        last = db.one("SELECT * FROM runs WHERE finished IS NOT NULL ORDER BY id DESC LIMIT 1")
        counts = db.one("SELECT COUNT(*) AS items, SUM(status IN ('complete','partial')) AS archived, "
                        "SUM(status='locked') AS locked, SUM(json_array_length(problems) > 0) AS problems FROM posts")
        return {
            "running": snap["running"], "step": snap["step"], "phase": snap["phase"], "detail": snap["detail"],
            "progress": {"done": snap["done"], "total": snap["total"], "current": snap["current"], "unit": snap["unit"]},
            "last_check_started": last["started"] if last else None,
            "last_check_finished": last["finished"] if last else None,
            "next_check": scheduler.next_check.isoformat(timespec="seconds") if scheduler.next_check else None,
            "last_result": last["result"] if last else None, "message": last["message"] if last else None,
            "login_ok": (last["result"] != "login_failed") if last else None,
            "counts": {k: int(counts[k] or 0) for k in ("items", "archived", "locked", "problems")},
            "disk": scheduler.disk(),
            "background": background_obj(),
            "update": update_obj(),
        }

    def update_obj() -> dict | None:
        """Whether a newer version of the archiver is out (contract v0.30), or None while that isn't checked."""
        u = updates_mod.status(db)
        return {k: u[k] for k in ("version", "latest", "available", "checked", "notes")} if u else None

    def background_obj() -> dict | None:
        """Work in the background, alongside checks since 0.13.0: timing transcripts (contract v0.23), or None."""
        b = scheduler.bg.snapshot()
        if not b["running"] or b["step"] == "idle":
            return None
        return {"step": b["step"], "phase": b["phase"], "detail": b["detail"],
                "progress": {"done": b["done"], "total": b["total"], "current": b["current"], "unit": b["unit"]}}

    def item_out(primary: dict, full: bool = False) -> dict:
        """An item with its progress, in its main post's timeline (contract v0.10)."""
        members = ser.members(primary)
        out = (ser.full if full else ser.summary)(primary, members)
        out["progress"] = progress.of_item(primary, members, out["video"], out["audio"])
        return out

    def paged(rows_sql: str, args: list, page: int, page_size: int, one=None) -> dict:
        page, page_size = max(1, page), max(1, min(page_size, 200))
        total = db.one(f"SELECT COUNT(*) AS n FROM ({rows_sql})", args)["n"]
        rows = db.q(f"{rows_sql} LIMIT ? OFFSET ?", args + [page_size, (page - 1) * page_size])
        return {"items": [(one or ser.summary)(r) for r in rows], "page": page, "page_size": page_size, "total": total}

    def item_query(show=None, tab=None, kind=None, q=None, order="desc", include_locked=False,
                   separate=False, youtube_id=None, season=None, tag=None, pinned_first=False) -> tuple[str, list]:
        """Items group an episode's versions under its main post. separate=True lists every post on its own.
        For items, q and tag look at the main post, as its tags are the item's (contract v0.17)."""
        where, args = ([] if separate else ["pair_id IS NULL"]) + ["status != 'gone'"], []
        q, tag = (q or "").strip(), (tag or "").strip()
        if not include_locked:
            where.append("status != 'locked'")
        if show and tab:
            # A post is in every show and tab its tags put it in (contract v0.12 and v0.13)
            where.append("((show_id = ? AND tab = ?) OR EXISTS (SELECT 1 FROM json_each(posts.places) pl "
                         "WHERE pl.value = ?))")
            args += [show, tab, f"{show}:{tab}"]
        elif show:
            where.append("(show_id = ? OR EXISTS (SELECT 1 FROM json_each(posts.places) pl WHERE pl.value LIKE ?))")
            args += [show, f"{show}:%"]
        elif tab:
            where.append("(tab = ? OR EXISTS (SELECT 1 FROM json_each(posts.tabs) t WHERE t.value = ?))")
            args += [tab, tab]
        if season is not None:
            # Seasons are the show's own: a post filed under another show has none of this one's
            where.append("COALESCE(season, 1) = ?" + (" AND show_id = ?" if show else ""))
            args += [season] + ([show] if show else [])
        if kind:
            where.append({"video": "(json_extract(media,'$.video.path') IS NOT NULL OR path_kind IN ('videos','video_embeds'))",
                          "audio": "(path_kind = 'audio' OR json_extract(media,'$.audio.path') IS NOT NULL "
                                   "OR id IN (SELECT pair_id FROM posts WHERE path_kind='audio'))",
                          "post": "path_kind = 'posts'"}.get(kind, "1=1"))
        if q:
            # The title, the text, or the name of one of its tags
            where.append("(title LIKE ? OR body_text LIKE ? OR EXISTS (SELECT 1 FROM json_each(posts.tag_ids) j "
                         "JOIN tags t ON t.id = CAST(j.value AS TEXT) WHERE t.name LIKE ?))")
            args += [f"%{q}%", f"%{q}%", f"%{q}%"]
        if tag:
            # One tag, by its name as the site shows it, whatever the capitals; a tag nobody uses finds nothing
            ids = [r["id"] for r in db.q("SELECT id FROM tags WHERE name = ? COLLATE NOCASE", (tag,))]
            if ids:
                where.append("EXISTS (SELECT 1 FROM json_each(posts.tag_ids) WHERE CAST(value AS TEXT) IN (%s))"
                             % ",".join("?" * len(ids)))
                args += ids
            else:
                where.append("0")
        if youtube_id:
            # Items with a post (any version) that embeds this YouTube video
            group = "e.id" if separate else "COALESCE(e.pair_id, e.id)"
            where.append(f"id IN (SELECT {group} FROM posts e, json_each(e.embeds) j "
                         "WHERE json_extract(j.value, '$.youtube_id') = ?)")
            args.append(youtube_id)
        direction = "ASC" if order == "asc" else "DESC"
        if tab == "episodes":
            # A post without a number sits after the episode uploaded before it (episode_sort), not before #1
            order_by = (f"COALESCE(season, 1) {direction}, COALESCE(episode_sort, episode) {direction}, "
                        f"published {direction}, id {direction}")
        else:
            order_by = f"published {direction}, id {direction}"
        if pinned_first:
            # The site's pinned posts head its feed, whichever way it's sorted (0.23.0)
            order_by = "pinned DESC, " + order_by
        return f"SELECT * FROM posts WHERE {' AND '.join(where)} ORDER BY {order_by}", args

    def post_out(row: dict, full: bool = False) -> dict:
        """A single post, with its progress in its own timeline when it has a video or audio (contract v0.17)."""
        out = (ser.post_full if full else ser.post_summary)(row)
        out["progress"] = None
        if out.get("video") or out.get("audio") or out.get("handed_over"):
            primary, members, video, audio = progress._item(row)
            out["progress"] = progress.read(row["id"], primary, members, video, audio)
        return out

    @app.get("/api/ping")
    def api_ping():
        # What this archiver has, so apps needn't ask for each part to find out (contract v0.17)
        # search_text (v0.44) only where this SQLite has its full-text index
        features = [f for f in FEATURES if f != "search_text" or search.available()]
        return {"name": NAME, "version": VERSION, "contract": CONTRACT, "features": features,
                "watched_left": progress.watched_left(), "pc_program": transcripts_mod.pc_program_version()}

    @app.get("/api/site", dependencies=[Depends(api_auth)])
    def api_site():
        # The site's look for the apps' JRWI pages: its logo and the picture under its pages (contract v0.39)
        return {"logo": files_url(db.setting("site_logo")), "background": background_art(),
                "background_on": bool(db.setting("site_background"))}

    @app.get("/api/status", dependencies=[Depends(api_auth)])
    def api_status():
        return JSONResponse(status_obj(), headers={"Cache-Control": "no-store"})

    @app.post("/api/check", dependencies=[Depends(api_auth)])
    def api_check(full: bool = False):
        if scheduler.check_now(full=full):
            return JSONResponse({"started": True}, status_code=202)
        return JSONResponse({"error": "a check is already running"}, status_code=409)

    @app.post("/api/reparse", dependencies=[Depends(api_auth)])
    def api_reparse():
        """Re-reads the saved pages, as the admin page's Re-read saved pages does (contract v0.20)."""
        if scheduler.reparse_now():
            return JSONResponse({"started": True}, status_code=202)
        return JSONResponse({"error": "a check or a re-read is running"}, status_code=409)

    def podcast_out() -> dict:
        """The podcast feed's state, as the admin page's panel shows it, never with its address (contract v0.20)."""
        settings = db.settings()
        if not (settings.get("podcast_feed") or "").strip():
            return {"set_up": False}
        f = podcast.summary(db)
        st = f["state"]
        minutes = int(settings.get("feed_minutes") or 0)
        return {"set_up": True, "last_read": st.get("last_read"), "ok": st.get("ok"), "error": st.get("error"),
                "title": st.get("title"), "count": f["count"], "matched": f["matched"], "with_time": f["with_time"],
                # v0.43: the episodes' pictures: how many it gives, are saved, in how many files, and couldn't be
                "art": {"given": f["with_art"], "saved": f["art_saved"], "files": f["art_files"],
                        "failed": f["art_failed"]},
                "times_used": f["times_used"], "gone": f["gone"], "every_minutes": minutes if minutes > 0 else None,
                "last_trigger": st.get("last_trigger"),
                "latest": [{"title": r["title"], "published": r["published"], "post_id": r["post_id"],
                            "duration": r["duration"]} for r in f["latest"]],
                "unmatched": [{"title": r["title"], "published": r["published"]} for r in f["unmatched"]],
                "fields": [{"name": n, "count": c} for n, c in f["fields"]]}

    @app.get("/api/podcast", dependencies=[Depends(api_auth)])
    def api_podcast():
        return podcast_out()

    @app.post("/api/podcast/read", dependencies=[Depends(api_auth)])
    def api_podcast_read():
        """Reads the feed now, as Read it now does, in the background: GET /api/podcast shows the result."""
        if not (db.setting("podcast_feed") or "").strip():
            return JSONResponse({"error": "no podcast feed in Settings"}, status_code=409)

        def read():
            if scheduler.read_feed(force=True).get("start_check"):
                scheduler.check_now()
        if not scheduler.feed_lock.locked():   # already reading: that read's result is the one to show
            threading.Thread(target=read, name="read-feed", daemon=True).start()
        return JSONResponse({"reading": True}, status_code=202)

    @app.post("/api/stop", dependencies=[Depends(api_auth)])
    def api_stop():
        """Stops the check or the re-read of saved pages that's running, as the admin page's Stop does (v0.17)."""
        if not scheduler.running:
            return JSONResponse({"error": "nothing is running"}, status_code=409)
        scheduler.stop()
        return JSONResponse({"stopping": True}, status_code=202)

    @app.get("/api/shows", dependencies=[Depends(api_auth)])
    def api_shows(include_empty: bool = False):
        out = [ser.show(r) for r in db.q("SELECT * FROM shows ORDER BY sort, name")]
        return [s for s in out if s["item_count"] or include_empty]

    @app.get("/api/shows/{show_id}", dependencies=[Depends(api_auth)])
    def api_show(show_id: str):
        row = db.one("SELECT * FROM shows WHERE id=?", (show_id,))
        if not row:
            raise HTTPException(404, "no such show")
        return ser.show(row, with_tabs=True)

    @app.get("/api/shows/{show_id}/items", dependencies=[Depends(api_auth)])
    def api_show_items(show_id: str, tab: str | None = None, season: int | None = None, order: str = "desc",
                       page: int = 1, page_size: int = 50,
                       include_locked: bool = False):
        sql, args = item_query(show=show_id, tab=tab, order=order, include_locked=include_locked, season=season)
        return paged(sql, args, page, page_size, one=item_out)

    @app.get("/api/items", dependencies=[Depends(api_auth)])
    def api_items(q: str | None = None, show: str | None = None, tab: str | None = None, kind: str | None = None,
                  order: str = "desc", page: int = 1, page_size: int = 50, include_locked: bool = False,
                  youtube_id: str | None = None, tag: str | None = None, pinned_first: bool = False):
        sql, args = item_query(show=show, tab=tab, kind=kind, q=q, order=order, include_locked=include_locked,
                               youtube_id=youtube_id, tag=tag, pinned_first=pinned_first)
        return paged(sql, args, page, page_size, one=item_out)

    @app.get("/api/latest", dependencies=[Depends(api_auth)])
    def api_latest(limit: int = 20):
        sql, args = item_query()
        return [item_out(r) for r in db.q(f"{sql} LIMIT ?", args + [max(1, min(limit, 100))])]

    def get_primary(post_id: int) -> dict:
        p = ser.primary_of(post_id)
        if not p:
            raise HTTPException(404, "no such item")
        return p

    @app.get("/api/items/{post_id}", dependencies=[Depends(api_auth)])
    def api_item(post_id: int):
        return item_out(get_primary(post_id), full=True)

    @app.get("/api/items/{post_id}/next", dependencies=[Depends(api_auth)])
    def api_item_next(post_id: int, show: str | None = None, tab: str | None = None, kind: str | None = None,
                      include_locked: bool = False):
        """The item after this one in a show's tab, in the tab's own order, oldest first (v0.33): what an app plays
        next, without reading the whole tab. The item's own show and main tab unless others are given (an item
        placed in another show follows that show's order there). kind=video or audio skips items without one.
        null after the last."""
        primary = get_primary(post_id)
        show = show or primary["show_id"] or "other"
        tab = tab or primary["tab"] or "posts"
        sql, args = item_query(show=show, tab=tab, kind=kind, order="asc", include_locked=include_locked)
        ids = [r["id"] for r in db.q(sql.replace("SELECT *", "SELECT id", 1), args)]
        if primary["id"] not in ids:
            # A kind filter can leave out the item itself; then find its place in the whole tab
            whole, wargs = item_query(show=show, tab=tab, order="asc", include_locked=True)
            every = [r["id"] for r in db.q(whole.replace("SELECT *", "SELECT id", 1), wargs)]
            if primary["id"] not in every:
                raise HTTPException(404, "this item isn't in that show's tab")
            wanted = set(ids)
            after = every[every.index(primary["id"]) + 1:]
            following = next((i for i in after if i in wanted), None)
        else:
            at = ids.index(primary["id"])
            following = ids[at + 1] if at + 1 < len(ids) else None
        return item_out(db.post(following)) if following else None

    @app.get("/api/items/{post_id}/after", dependencies=[Depends(api_auth)])
    def api_item_after(post_id: int, kind: str | None = None, include_locked: bool = False):
        """What can follow an episode (v0.36): its Just Rolled With It, as matched on the admin page, and the next
        episode, so an app can ask "Watch the Rolled, or go on?" when it ends. A Rolled about several episodes has
        after_this true only on the last of them, where it's meant to be watched."""
        primary = get_primary(post_id)
        out = []
        for rid in rolled_mod.rolled_for(db, primary["id"]):
            r = db.post(rid)
            if not r or r["status"] == "gone" or (not include_locked and (r["locked"] or r["status"] == "locked")):
                continue
            entry = item_out(r)
            entry["after_this"] = bool(entry["covers"]) and entry["covers"][-1] == primary["id"]
            out.append(entry)
        following, at = None, primary["id"]
        if "episodes" in (primary.get("tabs") or [primary["tab"]]):
            # The next episode that plays: past posts that only carry a number, such as "#135 | Art Scene"
            for _ in range(50):
                following = api_item_next(at, show=primary["show_id"] or "other", tab="episodes", kind=kind,
                                          include_locked=include_locked)
                if not following or following["video"] or following["audio"]:
                    break
                at, following = following["id"], None
        return {"item_id": primary["id"], "rolled": out, "next": following}

    @app.put("/api/items/{post_id}/covers", dependencies=[Depends(api_auth)])
    async def api_item_covers(post_id: int, request: Request):
        """Which episodes a Just Rolled With It item is about (v0.36), as the admin page's Rolled editor sets them:
        {"episodes": [post IDs]}, any post of each episode; [] clears them."""
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "send JSON")
        episodes = body.get("episodes") if isinstance(body, dict) else None
        if not isinstance(episodes, list) or not all(isinstance(e, int) and not isinstance(e, bool) for e in episodes) \
                or len(episodes) > 100:
            raise HTTPException(400, "give episodes, a list of up to 100 post IDs")
        primary = get_primary(post_id)
        try:
            change_covers(primary["id"], episodes)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"item_id": primary["id"], "covers": rolled_mod.covers(db, primary["id"])}

    @app.get("/api/rolled", dependencies=[Depends(api_auth)])
    def api_rolled(show: str | None = None):
        """Every Just Rolled With It item matched to episodes (v0.36), oldest first: {"rolled": id, "episodes": [ids]}.
        show keeps those with the Rolled or an episode in that show."""
        return {"links": rolled_mod.all_links(db, show)}

    def change_covers(rolled_id: int, episodes: list[int]) -> bool:
        """Sets a Rolled's episodes and, when that changed anything, records rolled_changed. True when it did."""
        before, after = rolled_mod.set_covers(db, rolled_id, episodes)
        if before == after:
            return False
        r = db.post(rolled_id)
        db.event("rolled_changed", f"About {len(after)} episode{'s' if len(after) != 1 else ''}" if after
                 else "Not matched to any episode", rolled_id, r["title"] if r else None,
                 data={"item_id": rolled_id, "covers": after, "before": before})
        return True

    @app.get("/api/items/{post_id}/comments", dependencies=[Depends(api_auth)])
    def api_comments(post_id: int, page: int = 1, page_size: int = 50, around: str | None = None):
        return ser.comments(get_primary(post_id), max(1, page), max(1, min(page_size, 200)), around=around)

    # Single posts, never merged with their other versions: the archive as the site has it
    def get_post(post_id: int) -> dict:
        p = db.post(post_id)
        if not p:
            raise HTTPException(404, "no such post")
        return p

    @app.get("/api/posts", dependencies=[Depends(api_auth)])
    def api_posts(q: str | None = None, show: str | None = None, tab: str | None = None, order: str = "desc",
                  page: int = 1, page_size: int = 50, include_locked: bool = False, youtube_id: str | None = None,
                  tag: str | None = None, pinned_first: bool = False):
        sql, args = item_query(show=show, tab=tab, q=q, order=order, include_locked=include_locked, separate=True,
                               youtube_id=youtube_id, tag=tag, pinned_first=pinned_first)
        return paged(sql, args, page, page_size, post_out)

    @app.get("/api/posts/{post_id}", dependencies=[Depends(api_auth)])
    def api_post(post_id: int):
        return post_out(get_post(post_id), full=True)

    @app.get("/api/tags", dependencies=[Depends(api_auth)])
    def api_tags():
        """The site's tags that posts in your tier carry, by name, with how many posts each (contract v0.17)."""
        return [{"name": t["name"], "count": t["n"]} for t in feed_tags()]

    def feed_post(row: dict) -> dict:
        """A post as the feed shows it: the whole post, its first two comments, and its progress."""
        out = post_out(row, full=True)
        out["top_comments"], out["more_comments"] = top_comments(row)
        return out

    @app.get("/api/feed", dependencies=[Depends(api_auth)])
    def api_feed_posts(q: str | None = None, tag: str | None = None, order: str = "desc", page: int = 1,
                       page_size: int = 20, include_locked: bool = False):
        """The archive's feed, a page at a time, as the web app's Home shows it (contract v0.17)."""
        sql, args = item_query(q=q, tag=tag, order=order, include_locked=include_locked, separate=True,
                               pinned_first=True)
        return paged(sql, args, page, min(page_size, 50), feed_post)

    @app.get("/api/continue", dependencies=[Depends(api_auth)])
    def api_continue(limit: int = 12):
        """Episodes started and not finished, most recently played first, as the web app's row (contract v0.17).
        progress is in the timeline of the version played last."""
        out = []
        for e in continue_entries(max(1, min(limit, 50))):
            item = dict(e["item"])
            item["progress"] = progress.of_item(e["primary"], e["members"], item["video"], item["audio"])
            out.append({"item": item, "progress": e["at"]})
        return {"items": out}

    @app.get("/api/up-next", dependencies=[Depends(api_auth)])
    def api_up_next(limit: int = 12):
        """Up next (contract v0.38): per show, the next episode, or the Rolled meant to follow the last one finished."""
        return {"items": up_next_entries(max(1, min(limit, 50)))}

    @app.post("/api/up-next/hide", dependencies=[Depends(api_auth)])
    async def api_up_next_hide(request: Request):
        """Takes a show out of Up next until one of its episodes is played again: {"show": "riptide"}."""
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "send JSON")
        show = body.get("show") if isinstance(body, dict) else None
        if not isinstance(show, str) or not show:
            raise HTTPException(400, "give show, a show's id")
        hide_up_next(show)
        return {"show": show, "hidden": True}

    @app.delete("/api/up-next/hide", dependencies=[Depends(api_auth)])
    def api_up_next_unhide(show: str):
        """Puts a show taken out by hand back in Up next at once."""
        db.x("DELETE FROM up_next_hidden WHERE show_id=?", (show,))
        return {"show": show, "hidden": False}

    @app.get("/api/stats", dependencies=[Depends(api_auth)])
    def api_stats():
        """The archive's own numbers that apps can't work out from posts and items (contract v0.17)."""
        checks = [{k: r[k] for k in ("started", "finished", "result", "message", "new_items", "archived")}
                  for r in db.q("SELECT * FROM runs ORDER BY id DESC LIMIT 15")]
        rows = db.q("SELECT author_id, author_name, author_avatar, author_badges, author_color, like_count, "
                    "parent_id, date, rowid AS n FROM comments")
        commenters = commenter_groups(rows)
        top = sorted(commenters, key=lambda g: (-g["count"], -g["likes"], g["newest"]["author_name"].lower()))[:10]
        return {"checks": checks, "files": files_summary(), "shows": show_counts(),
                "comments": {"total": len(rows), "replies": sum(1 for r in rows if r["parent_id"]),
                             "commenters": len(commenters),
                             "top": [{**ser.author(g["newest"]), "count": g["count"], "likes": g["likes"]}
                                     for g in top]}}

    def show_counts() -> list[dict]:
        """Items per show and tab, as the tabs list them (an item counts in every place its tags put it), with how
        many of them were started and watched (v0.33). Locked and gone items aren't counted, as the tabs leave them
        out."""
        items = db.q("SELECT id, show_id, tab, places FROM posts WHERE pair_id IS NULL "
                     "AND status NOT IN ('gone', 'locked')")
        state: dict[int, tuple[bool, bool]] = {}
        for r in db.q("SELECT COALESCE(p.pair_id, p.id) AS item, pr.position, pr.finished FROM progress pr "
                      "JOIN posts p ON p.id = pr.post_id"):
            started, watched = state.get(r["item"], (False, False))
            state[r["item"]] = (started or (r["position"] or 0) >= 10 or bool(r["finished"]),
                                watched or bool(r["finished"]))
        names = {r["id"]: r["name"] for r in db.q("SELECT id, name FROM shows")}
        shows: dict[str, dict] = {}
        for it in items:
            places = {((it["show_id"] or "other"), (it["tab"] or "posts"))}
            for p in it.get("places") or []:
                if ":" in p:
                    places.add(tuple(p.split(":", 1)))
            started, watched = state.get(it["id"], (False, False))
            for show_id, tab in places:
                s = shows.setdefault(show_id, {"show": show_id, "name": names.get(show_id), "items": 0, "tabs": {}})
                t = s["tabs"].setdefault(tab, {"items": 0, "started": 0, "watched": 0})
                t["items"] += 1
                t["started"] += started
                t["watched"] += watched
            for show_id in {s for s, _ in places}:
                shows[show_id]["items"] += 1
        return sorted(shows.values(), key=lambda s: s["show"])

    def commenter_groups(rows: list[dict]) -> list[dict]:
        """Comments by member: by their member ID, so a member who changed their name counts once. Comments
        without one (your own, which the site doesn't let you report) go with the member last seen with that
        name, or else by name. Each group's newest comment gives the name, picture and badges shown."""
        rows = sorted(rows, key=lambda r: (r["date"] or "", r["n"]))
        id_of_name = {r["author_name"]: r["author_id"] for r in rows if r["author_id"] and r["author_name"]}
        groups: dict[str, dict] = {}
        for r in rows:
            key = r["author_id"] or id_of_name.get(r["author_name"]) or (r["author_name"] and "name:" + r["author_name"])
            if not key:
                continue
            g = groups.setdefault(key, {"count": 0, "likes": 0})
            g["count"] += 1
            g["likes"] += r["like_count"] or 0
            g["newest"] = r
        for key, g in groups.items():
            # The newest comment with the member's ID, so an ID-less comment never hides who it is
            if not key.startswith("name:") and not g["newest"]["author_id"]:
                g["newest"] = {**g["newest"], "author_id": key}
        return list(groups.values())

    @app.get("/api/posts/{post_id}/comments", dependencies=[Depends(api_auth)])
    def api_post_comments(post_id: int, page: int = 1, page_size: int = 50, around: str | None = None):
        p = get_post(post_id)
        return ser.comments(p, max(1, page), max(1, min(page_size, 200)), only_post=p["id"], around=around)

    @app.get("/api/audio/{post_id}", dependencies=[Depends(api_auth)])
    def api_audio(post_id: int):
        p = db.post(post_id)
        audio = (p or {}).get("media", {}).get("audio") if p else None
        f = safe_join(paths.archive, audio["path"]) if audio else None
        if not f or not f.exists():
            raise HTTPException(404, "no audio for this post")
        return FileResponse(f, media_type=audio.get("mime") or "audio/mp4", filename=f.name,
                            content_disposition_type="inline")

    @app.get("/api/video/{post_id}", dependencies=[Depends(api_auth)])
    def api_video(post_id: int):
        p = db.post(post_id)
        video = (p or {}).get("media", {}).get("video") if p else None
        f = safe_join(paths.media, video["path"]) if video else None
        if not f or not f.exists():
            raise HTTPException(404, "no video for this post")
        return FileResponse(f, media_type="video/mp4", filename=f.name, content_disposition_type="inline")

    # ------------------------------------------------------------------ files (contract v0.15)

    def visible_post(post_id: int) -> dict:
        p = db.post(post_id)
        if not p:
            raise HTTPException(404, "no such post")
        return p

    @app.get("/api/posts/{post_id}/files", dependencies=[Depends(api_auth)])
    def api_post_files(post_id: int):
        """Every file of one post: video, audio, documents, attachments, images, thumbnail, and Google links that
        couldn't be saved."""
        p = visible_post(post_id)
        return {"post_id": p["id"], "files": files_mod.post_files(paths, p)}

    @app.get("/api/items/{post_id}/files", dependencies=[Depends(api_auth)])
    def api_item_files(post_id: int):
        """Every file of all of an item's versions, each saying which post it's from."""
        p = visible_post(post_id)
        primary = ser.primary_of(p["id"]) or p
        return {"item_id": primary["id"], "files": files_mod.item_files(paths, ser.members(primary))}

    @app.get("/api/preview/{rel:path}", dependencies=[Depends(api_auth)])
    def api_preview(rel: str, page: int | None = None):
        """What's inside a file under /files/ (JSON), or with ?page=N one page of a PDF as a PNG."""
        f = safe_join(paths.archive, rel)
        if not f or not f.is_file():
            raise HTTPException(404, "not found")
        rel = f.relative_to(paths.archive.resolve()).as_posix()
        if page is not None:
            if files_mod.type_of(f.name, f) != "pdf":
                raise HTTPException(400, "pages are only for PDFs")
            png = files_mod.pdf_page(paths, f, page)
            if not png:
                raise HTTPException(404, "no such page")
            return FileResponse(png, media_type="image/png")
        return files_mod.preview(paths, rel, f)

    # ------------------------------------------------------------------ hearing on another computer (v0.24)
    def job_target(post_id: int) -> tuple[dict, list[dict]]:
        p = db.post(post_id)
        primary = ser.primary_of(post_id) if p else None
        if not primary:
            raise HTTPException(404, "No such post")
        return primary, ser.members(primary)

    @app.get("/api/transcripts/jobs", dependencies=[Depends(api_auth)])
    def api_transcript_jobs(limit: int | None = None, all: bool = False):
        """Episodes whose transcript isn't timed yet, newest first, for another computer to hear; with all=true
        (v0.25) every episode whose transcript has been read and that has sound, timed or not."""
        if limit is None:
            limit = None if all else 20
        return transcripts.jobs(ser, None if limit is None else max(1, min(limit, 5000)), every=all)

    @app.get("/api/transcripts/jobs/{post_id}", dependencies=[Depends(api_auth)])
    def api_transcript_job(post_id: int):
        """One episode's job, timed or not (to time it again, or compare models)."""
        primary, members = job_target(post_id)
        job = transcripts.job(primary, members)
        if not job:
            raise HTTPException(404, "This episode can't be heard: " + (
                "its transcript hasn't been read into lines yet" if transcripts.sound(members) else
                transcripts.why_no_sound(members)))
        return job

    @app.post("/api/transcripts/jobs/{post_id}/claim", dependencies=[Depends(api_auth)])
    async def api_transcript_claim(post_id: int, request: Request):
        """(v0.28) Claim an episode before hearing it, so the server's own timing and other computers skip it, for
        30 minutes unless another length is given; the same claim again renews it. 409 when someone else has it."""
        primary, members = job_target(post_id)
        raw = await request.body()
        try:
            body = json.loads(raw) if raw.strip() else {}
            if not isinstance(body, dict):
                raise ValueError
            minutes = int(body.get("minutes") or transcripts_mod.CLAIM_MINUTES)
        except (ValueError, TypeError):
            raise HTTPException(400, 'expected {"by": "...", "minutes": 30, "claim": "..."}') from None
        if not transcripts.job(primary, members):
            raise HTTPException(404, "This episode can't be heard: it has no read transcript or no sound")
        by = str(body.get("by") or "").strip()[:80] or "another computer"
        try:
            return transcripts.claim(primary["id"], by, minutes, str(body["claim"])[:64] if body.get("claim") else None)
        except transcripts_mod.Claimed as e:
            who = "The server is hearing this episode itself" if e.claim["by"] == "server" else \
                f"{e.claim['by']} is hearing this episode, until {e.claim['until']}"
            return JSONResponse({"error": who, "claimed": e.claim}, status_code=409)

    @app.delete("/api/transcripts/jobs/{post_id}/claim", dependencies=[Depends(api_auth)])
    def api_transcript_release(post_id: int, claim: str = ""):
        """(v0.28) Let go of a claim, by the claim's own ID, when the episode won't be heard after all."""
        primary, _ = job_target(post_id)
        if not claim:
            raise HTTPException(400, "give the claim: ?claim=<the ID the claim's answer gave>")
        return {"item_id": primary["id"], "released": transcripts.release(primary["id"], claim[:64])}

    @app.get("/api/transcripts/program", dependencies=[Depends(api_auth)])
    def api_pc_program():
        """(v0.28) The PC program this archiver hands out, with the API token, so a program that runs it (Winchivist)
        can fetch it when its version (pc_program in the ping) differs from its copy's."""
        return FileResponse(transcripts_mod.PC_PROGRAM_FILE, media_type="text/x-python", filename="jrwi_hear.py",
                            headers={"X-Program-Version": transcripts_mod.pc_program_version() or ""})

    @app.get("/api/transcripts/sound/{post_id}", dependencies=[Depends(api_auth)])
    def api_transcript_sound(post_id: int):
        """(v0.26) The sound of a YouTube-only episode, copied out of TubeArchivist's copy of its video, for another
        computer to hear. It can take a minute or two before it starts, as the whole video is read."""
        primary, members = job_target(post_id)
        sound = transcripts.sound(members)
        if not sound or not sound.get("tubearchivist"):
            raise HTTPException(404, "This episode's sound isn't TubeArchivist's copy: its job gives its address")
        try:
            f = transcripts.fetch(sound)
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            raise HTTPException(502, str(e)) from None
        return FileResponse(f, media_type="audio/x-matroska", filename=f.name)

    @app.post("/api/transcripts/jobs/{post_id}", dependencies=[Depends(api_auth)])
    async def api_transcript_import(post_id: int, request: Request):
        """Words heard on another computer, one result per model: matched here, recorded, the best one kept."""
        primary, members = job_target(post_id)
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("expected a JSON object")
            return await run_in_threadpool(transcripts.import_heard, primary, members, payload)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=409 if "changed" in str(e) else 400)

    @app.get("/api/transcript/{post_id}", dependencies=[Depends(api_auth)])
    def api_transcript(post_id: int):
        """The item's transcript as lines, timed in this post's timeline when it's been timed (contract v0.23)."""
        out = transcript_lines(post_id)
        if out is None:
            raise HTTPException(404, "no transcript")
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    def transcript_lines(post_id: int) -> dict | None:
        p = db.post(post_id)
        if not p:
            raise HTTPException(404, "no such post")
        primary = ser.primary_of(post_id) or p
        members = ser.members(primary)
        video, audio = ser._video(members), ser._audio(members)
        timeline = progress._timeline(post_id, video, audio, members) or \
            progress._timeline(primary["id"], video, audio, members) or ("video" if video else "audio")
        sync = ser.sync_of(primary, video, audio)
        # Which timeline the lines are in (v0.27): the audio's, the item's video's, or a YouTube upload's own when
        # the item's archived video is kept and the gap between the two has been measured
        plus, label = 0.0, timeline
        upload = transcripts_mod.youtube_upload_shift(post_id, members)
        if upload is not None:
            timeline, plus, label = "video", upload, "youtube"
        if timeline == "video":
            plus += transcripts_mod.handed_over_shift((transcripts.row(primary["id"]) or {}).get("timing"), members,
                                                      video)
        out = transcripts.lines_for(primary["id"], timeline, sync["offset"] if sync else 0.0, plus)
        if out is None:
            return None
        return {"post_id": post_id, "aligned": out["aligned"], "timeline": label, "shift": out["shift"],
                "document": files_url(out["document"]) if out["document"] else None, "lines": out["lines"]}

    # ------------------------------------------------------------------ search (contract v0.44)

    @app.get("/api/search", dependencies=[Depends(api_auth)])
    def api_search(q: str = "", in_: str = Query("transcripts", alias="in"), show: str | None = None,
                   order: str = "best", page: int = 1, page_size: int = 20, include_locked: bool = False,
                   item: int | None = None):
        """What's said in the transcripts, grouped by episode, or what's written in the comments, each on its own
        (the Tubedroid chat's suggestion 18). total has both counts, whichever is asked for."""
        if not search.available():
            raise HTTPException(503, "searching isn't available: this archiver's SQLite has no full-text index")
        if in_ not in ("transcripts", "comments"):
            raise HTTPException(400, "in is transcripts or comments")
        if order not in ("best", "newest", "oldest"):
            raise HTTPException(400, "order is best, newest or oldest")
        return run_search(q, in_, show, order, max(1, page), max(1, min(page_size, 50)), include_locked, item)

    def run_search(q, in_, show, order, page, page_size, include_locked=False, item=None) -> dict:
        terms = search.parse(q)
        out = {"q": q, "in": in_, "total": {"transcripts": 0, "comments": 0}, "near": False, "page": page,
               "page_size": page_size, "items": []}
        if not terms:
            return out
        sql, args = item_query(show=show, include_locked=include_locked)
        items_ok = {r["id"]: r["published"] for r in db.q(f"SELECT id, published FROM ({sql})", args)}
        sql, args = item_query(show=show, include_locked=include_locked, separate=True)
        posts_ok = {r["id"] for r in db.q(f"SELECT id FROM ({sql})", args)}
        if item is not None:
            primary = get_primary(item)
            items_ok = {k: v for k, v in items_ok.items() if k == primary["id"]}
            posts_ok &= {m["id"] for m in ser.members(primary)}
        # Transcripts: each episode with how many of its lines match, best first
        lines, near_l = search.line_rows(db, terms)
        episodes: dict[int, dict] = {}
        for r in lines:
            if r["item_id"] in items_ok:
                e = episodes.setdefault(r["item_id"], {"rank": (r["tier"], r["rank"]), "rows": [], "exact": 0})
                e["rank"] = min(e["rank"], (r["tier"], r["rank"]))
                e["exact"] += r["tier"] == 0
                e["rows"].append(r)
        crows, near_c = search.comment_rows(db, terms)
        crows = [r for r in crows if r["post_id"] in posts_ok]
        out["total"] = {"transcripts": len(episodes), "comments": len(crows)}
        start = (page - 1) * page_size
        if in_ == "transcripts":
            out["near"] = near_l
            keys = list(episodes)
            if order == "best":
                # Episodes with the words as typed first, the most such lines first (0.27.2), then by bm25
                keys.sort(key=lambda k: (episodes[k]["rank"][0], -episodes[k]["exact"], episodes[k]["rank"][1],
                                         -len(episodes[k]["rows"])))
            else:
                keys.sort(key=lambda k: (items_ok.get(k) or "", k), reverse=order == "newest")
            for k in keys[start:start + page_size]:
                row = db.post(k)
                if not row:
                    continue
                said = transcript_lines(k) or {"lines": []}
                # Lines with the words as typed are equals, in the order they're said (0.27.2); bm25 orders the rest
                rows = sorted(episodes[k]["rows"], key=lambda r: (r["tier"], r["line"] if r["tier"] == 0 else 0,
                                                                  r["rank"]))
                if item is None:
                    rows = rows[:3]
                hits = []
                for r in sorted(rows, key=lambda r: r["line"]):
                    if r["line"] >= len(said["lines"]):
                        continue
                    line = said["lines"][r["line"]]
                    text = line.get("text") or ""
                    spans, _ = search.find(text, terms)
                    piece, marks, lo = search.snippet(text, spans)
                    part, start_at = None, line.get("start")
                    if line.get("parts") and spans:
                        at = search._utf16(text, spans[0][0])
                        part = max(n for n, pt in enumerate(line["parts"]) if pt["from"] <= at)
                        start_at = line["parts"][part]["start"]
                    hits.append({"line": r["line"], "part": part, "start": start_at, "speaker": line.get("speaker"),
                                 "near": near_l, "text": piece, "marks": marks})
                out["items"].append({"item": item_out(row), "count": len(episodes[k]["rows"]), "hits": hits})
            return out
        out["near"] = near_c
        by_id = {}
        if crows:
            ids = [r["comment_id"] for r in crows]
            for n in range(0, len(ids), 500):
                chunk = ids[n:n + 500]
                for c in db.q("SELECT id, date FROM comments WHERE id IN (%s)" % ",".join("?" * len(chunk)), chunk):
                    by_id[c["id"]] = c["date"] or ""
        if order == "best":
            # Comments with the words as typed are equals, oldest first (0.27.2); bm25 orders the rest
            crows.sort(key=lambda r: (r["tier"], (by_id.get(r["comment_id"]) or "") if r["tier"] == 0 else "",
                                      r["rank"]))
        else:
            crows.sort(key=lambda r: (by_id.get(r["comment_id"]) or "", r["comment_id"]), reverse=order == "newest")
        posts_cache: dict[int, dict] = {}
        for r in crows[start:start + page_size]:
            c = db.one("SELECT * FROM comments WHERE id = ?", (r["comment_id"],))
            if not c:
                continue
            if c["post_id"] not in posts_cache:
                posts_cache[c["post_id"]] = post_out(db.post(c["post_id"]))
            parent = db.one("SELECT * FROM comments WHERE id = ?", (c["parent_id"],)) if c["parent_id"] else None
            thread, seen, at = c["id"], set(), c
            while at and at["parent_id"] and thread not in seen:
                seen.add(thread)
                up = db.one("SELECT id, parent_id FROM comments WHERE id = ?", (at["parent_id"],))
                if not up:
                    break
                thread, at = up["id"], up
            text = c["body_text"] or ""
            spans, _ = search.find(text, terms)
            piece, marks, _lo = search.snippet(text, spans)
            out["items"].append({
                "comment": ser.comment_one(c), "post": posts_cache[c["post_id"]],
                "reply_to": {"id": parent["id"], "author": ser.author(parent),
                             "text": search.snippet(parent["body_text"] or "", [])[0][:120]} if parent else None,
                "thread": thread, "near": near_c, "text": piece, "marks": marks})
        return out

    @app.get("/api/progress", dependencies=[Depends(api_auth)])
    def api_progress_since(since: str, limit: int = 200):
        """Every episode whose progress was saved at or after `since` (v0.35), for catching up after a dropped
        stream: oldest save first, up to `limit` (500 at most); `more` and `next_since` page on."""
        try:
            at = progress.when(since)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if not at:
            raise HTTPException(400, "give since")
        return progress.changed_since(at, max(1, min(int(limit), 500)))

    @app.get("/api/progress/{post_id}", dependencies=[Depends(api_auth)])
    def api_progress(post_id: int):
        """Where you are in the episode, in the timeline of this post's video or audio (contract v0.9)."""
        p = db.post(post_id)
        if not p:
            raise HTTPException(404, "no such post")
        return progress.get(p)

    @app.put("/api/progress/{post_id}", dependencies=[Depends(api_auth)])
    async def api_set_progress(post_id: int, request: Request):
        body = await request.json()
        p = db.post(post_id)
        if not p:
            raise HTTPException(404, "no such post")
        try:
            return progress.set(p, body)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/events", dependencies=[Depends(api_auth)])
    def api_events(since: str | None = None, after: int | None = None):
        """Events after a time, or (v0.33) after an event's id, which misses nothing made in the same second."""
        if after is not None:
            rows = db.q("SELECT * FROM events WHERE id > ? ORDER BY id LIMIT 1000", (after,))
        else:
            if not since:
                since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
            rows = db.q("SELECT * FROM events WHERE at > ? ORDER BY id", (since,))
        return [event_out(r) for r in rows]

    def event_out(r: dict) -> dict:
        out = {"id": r["id"], "type": r["type"], "at": r["at"], "post_id": r["post_id"], "title": r["title"],
               "message": r["message"]}
        if r.get("data") is not None:
            out["data"] = r["data"]   # v0.34: what the event carries beyond its post, such as files_changed's paths
        return out

    @app.get("/api/stream", dependencies=[Depends(api_auth)])
    async def api_stream(request: Request, seconds: int = 600):
        """Server-sent events (v0.34): the events as they're recorded, each with its id, then progress saves and the
        status of checks and background work as they come, without one. Ends after `seconds` (at most 10 minutes),
        for the client to reconnect with Last-Event-ID."""
        if not live.open_stream():
            return JSONResponse({"error": "too many streams are open; ask GET /api/events instead"}, status_code=503)
        seconds = max(1, min(int(seconds), 600))
        resume = request.headers.get("last-event-id", "").strip()

        def newest() -> int:
            row = db.one("SELECT MAX(id) AS m FROM events")
            return int((row or {}).get("m") or 0)

        def frame(event: str, data, event_id: int | None = None) -> str:
            head = f"id: {event_id}\n" if event_id is not None else ""
            return f"{head}event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        def status_now() -> tuple[tuple, dict]:
            st = status_obj()
            key = tuple(json.dumps(st.get(k), sort_keys=True, default=str)
                        for k in ("running", "step", "phase", "detail", "progress", "background", "last_result"))
            return key, st

        async def gen():
            try:
                last = await asyncio.to_thread(newest)
                after = int(resume) if resume.isdigit() else last
                yield "retry: 3000\n\n"
                yield frame("ready", {"last_id": last})
                seq, gen_seen = live.last_seq(), -1
                key, _ = await asyncio.to_thread(status_now)
                status_at = sent_at = time.monotonic()
                ends = time.monotonic() + seconds
                while time.monotonic() < ends:
                    if await request.is_disconnected():
                        break
                    out = []
                    g = live.events_gen()
                    if g != gen_seen:
                        rows = await asyncio.to_thread(
                            db.q, "SELECT * FROM events WHERE id > ? ORDER BY id LIMIT 200", (after,))
                        for r in rows:
                            out.append(frame(r["type"], event_out(r), r["id"]))
                            after = r["id"]
                        if len(rows) < 200:
                            gen_seen = g
                    for sq, type_, data in live.messages_after(seq):
                        out.append(frame(type_, data))
                        seq = sq
                    if time.monotonic() - status_at >= 2:
                        status_at = time.monotonic()
                        new_key, st = await asyncio.to_thread(status_now)
                        if new_key != key:
                            key = new_key
                            out.append(frame("status", st))
                    if out:
                        sent_at = time.monotonic()
                        for chunk in out:
                            yield chunk
                    elif time.monotonic() - sent_at >= 15:
                        sent_at = time.monotonic()
                        yield ": keep-alive\n\n"
                    await asyncio.sleep(0.5)
            finally:
                live.close_stream()

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/tubearchivist/seen", dependencies=[Depends(api_auth)])
    async def api_ta_seen(request: Request):
        """TubeArchivist has these videos, new or changed (v0.34), as the media coordinator sees them: the archiver
        looks at the ones that are the site's, or on the shows' channels, now rather than at its next check."""
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "the body isn't JSON")
        if not isinstance(body, dict):
            raise HTTPException(400, "the body isn't an object")
        videos: dict[str, str] = {}
        for yid in body.get("youtube_ids") or []:
            videos[str(yid)] = "new"
        for v in body.get("videos") or []:
            if isinstance(v, dict) and v.get("youtube_id"):
                videos[str(v["youtube_id"])] = "changed" if v.get("change") == "changed" else "new"
        if not videos:
            raise HTTPException(400, "give youtube_ids or videos")
        if len(videos) > 200:
            raise HTTPException(400, "at most 200 videos at a time")
        if any(not YOUTUBE_ID.fullmatch(y) for y in videos):
            raise HTTPException(400, "a YouTube ID isn't one")
        scheduler.seen(videos)
        return JSONResponse({"queued": len(videos), "check_running": scheduler.running}, status_code=202)

    @app.get("/api/problems", dependencies=[Depends(api_auth)])
    def api_problems():
        rows = db.q("SELECT id, title, problems, status FROM posts WHERE json_array_length(problems) > 0 "
                    "ORDER BY published DESC")
        return [{"post_id": r["id"], "title": r["title"], "status": r["status"], "problems": r["problems"]} for r in rows]

    @app.get("/api/feed.xml", dependencies=[Depends(api_auth)])
    def api_feed(request: Request):
        base = (db.setting("public_url") or str(request.base_url)).rstrip("/")
        token = db.setting("api_token")
        rows = db.q("SELECT * FROM posts WHERE json_extract(media,'$.audio.path') IS NOT NULL "
                    "ORDER BY published DESC, id DESC")
        logo = db.setting("site_logo")
        items = []
        show_art: dict = {}
        for r in rows:
            a = r["media"]["audio"]
            # The show's picture for audio players, when the user set one (0.19.0); else the feed's own picture
            if r["show_id"] not in show_art:
                show_art[r["show_id"]] = audio_art_rel(db, db.one("SELECT art, audio_art FROM shows WHERE id=?", (r["show_id"],)))
            # else the episode's own picture from the site's podcast feed (0.26.0)
            art = show_art[r["show_id"]] or podcast.episode_art(db, [r["id"]])
            item_image = f"<itunes:image href=\"{escape(base + files_url(art) + '?token=' + token)}\"/>" if art else ""
            date = r["published"] or r["first_seen"]
            try:
                pub = format_datetime(datetime.fromisoformat(iso(date)))
            except (TypeError, ValueError):
                pub = ""
            items.append(
                f"<item><title>{escape(r['title'])}</title><guid isPermaLink=\"false\">jrwi-{r['id']}</guid>"
                f"<pubDate>{pub}</pubDate><description>{escape(r['body_text'] or '')}</description>"
                f"<enclosure url=\"{escape(f'{base}/api/audio/{r['id']}?token={token}')}\" "
                f"length=\"{a.get('size') or 0}\" type=\"{escape(a.get('mime') or 'audio/mp4')}\"/>"
                + (f"<itunes:duration>{r['duration']}</itunes:duration>" if r["duration"] else "")
                + item_image + "</item>")
        image = f"<itunes:image href=\"{escape(base + files_url(logo) + '?token=' + token)}\"/>" if logo else ""
        xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0" '
               'xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>'
               "<title>Just Roll With It (members archive)</title>"
               f"<link>{escape(SITE_BASE)}/supporters</link><description>Private archive</description>"
               f"<itunes:block>Yes</itunes:block>{image}" + "".join(items) + "</channel></rss>")
        return Response(xml, media_type="application/rss+xml")

    @app.get("/files/{rel:path}", dependencies=[Depends(api_auth)])
    def files(rel: str):
        f = safe_join(paths.archive, rel)
        if not f or not f.is_file():
            raise HTTPException(404, "not found")
        return FileResponse(f)

    # ------------------------------------------------------------------ login

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page(request: Request):
        if db.setting("web_password_hash"):
            return RedirectResponse("/login", 303)
        return templates.TemplateResponse(request, "login.html", {"setup": True, "error": None, "next": "/admin/settings"})

    @app.post("/setup")
    def setup_post(request: Request, password: str = Form(...), password2: str = Form(...)):
        if db.setting("web_password_hash"):
            return RedirectResponse("/login", 303)
        if len(password) < 8 or password != password2:
            return templates.TemplateResponse(request, "login.html", {
                "setup": True, "next": "/admin/settings",
                "error": "Use at least 8 characters, and type the same password twice."}, status_code=400)
        db.set_setting("web_password_hash", hash_password(password))
        request.session.update(auth=True, pw=db.setting("web_password_hash")[-12:])
        return RedirectResponse("/admin/settings", 303)

    throttle = LoginThrottle()

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, next: str = "/"):
        if not db.setting("web_password_hash"):
            return RedirectResponse("/setup", 303)
        return templates.TemplateResponse(request, "login.html", {"setup": False, "error": None, "next": safe_next(next)})

    @app.post("/login")
    def login_post(request: Request, password: str = Form(...), next: str = Form("/")):
        stored = db.setting("web_password_hash") or ""
        who = request.client.host if request.client else "?"
        wait = throttle.wait(who)
        if wait:
            return templates.TemplateResponse(request, "login.html", {
                "setup": False, "next": safe_next(next),
                "error": f"Too many wrong passwords. Try again in {max(1, round(wait / 60))} min."}, status_code=429)
        if not check_password(password, stored):
            throttle.failed(who)
            return templates.TemplateResponse(request, "login.html", {
                "setup": False, "error": "That password isn't right.", "next": safe_next(next)}, status_code=401)
        throttle.succeeded(who)
        request.session.update(auth=True, pw=stored[-12:])
        return RedirectResponse(safe_next(next), 303)

    @app.get("/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/login", 303)

    # ------------------------------------------------------------------ archive website

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def home(request: Request, q: str | None = None, page: int = 1, locked: bool = False, order: str = "desc",
             tag: str | None = None):
        # Like the site's members page: the feed, with the shows as tiles above it
        return feed(request, q, page, locked, order, tag)

    @app.get("/search", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def search_page(request: Request, q: str = "", in_: str = Query("transcripts", alias="in"), page: int = 1,
                    item: int | None = None):
        """What's said in the transcripts and written in the comments (0.27.0), as the API gives it."""
        q = (q or "").strip()
        in_ = in_ if in_ in ("transcripts", "comments") else "transcripts"
        # item: every line found in one episode, from its card's "Show all" (0.27.1)
        res = run_search(q, in_, None, "best", max(1, page), 20, item=item if in_ == "transcripts" else None) \
            if q and search.available() else \
            {"in": in_, "total": {"transcripts": 0, "comments": 0}, "near": False, "page": 1, "items": []}
        for e in res["items"]:   # marks count UTF-16 units; the page slices Python's characters
            for h in e.get("hits") or [e]:
                h["marks"] = search.char_marks(h["text"], h["marks"])
        total = res["total"][in_]
        return render(request, "search.html", q=q, res=res, pages=math.ceil(total / 20) or 1, active="search",
                      item=item)

    @app.get("/shows/{show_id}", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def show_page(request: Request, show_id: str, tab: str | None = None, season: int | None = None, page: int = 1,
                  order: str = "desc"):
        row = db.one("SELECT * FROM shows WHERE id=?", (show_id,))
        if not row:
            raise HTTPException(404, "No such show")
        show = ser.show(row, with_tabs=True, separate=True)
        tab = tab or (show["tabs"][0]["id"] if show["tabs"] else None)
        # A tab of a show with more than one season (Episodes, Just Rolled With It) gets a page per season
        seasons = next((t.get("seasons") or [] for t in show["tabs"] if t["id"] == tab), [])
        if len(seasons) > 1:
            season = season if season in [s["season"] for s in seasons] else seasons[0]["season"]
        else:
            season = None
        sql, args = item_query(show=show_id, tab=tab, order=order, separate=True, season=season)
        data = paged(sql, args, page, 48, ser.post_summary)
        return render(request, "show.html", show=show, tab=tab, season=season, data=data, order=order,
                      pages=math.ceil(data["total"] / data["page_size"]) or 1)

    @app.get("/feed", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def feed(request: Request, q: str | None = None, page: int = 1, locked: bool = False, order: str = "desc",
             tag: str | None = None):
        order = "asc" if order == "asc" else "desc"
        q, tag = (q or "").strip(), (tag or "").strip()
        rows_sql, args = item_query(q=q, tag=tag, order=order, include_locked=locked, separate=True, pinned_first=True)
        total = db.one(f"SELECT COUNT(*) AS n FROM ({rows_sql})", args)["n"]
        rows = db.q(f"{rows_sql} LIMIT 20 OFFSET ?", args + [(max(1, page) - 1) * 20])
        posts = []
        for r in rows:
            p = ser.post_full(r)
            # The site's feed shows each post's top comments, with more on request
            p["top_comments"], p["more_comments"] = top_comments(r)
            if p["audio"]:
                prog = api_progress(p["audio"]["post_id"])
                p["progress_start"] = prog.get("position") if prog and not prog.get("finished") else 0
            posts.append(p)
        shows = [ser.show(s, separate=True) for s in db.q("SELECT * FROM shows ORDER BY sort, name")]
        for s in shows:
            # Until the show's own art is saved, its newest thumbnail stands in
            s["tile"] = s["image"]
        return render(request, "feed.html", posts=posts, q=q, tag=tag, tags=feed_tags(), page=max(1, page),
                      pages=math.ceil(total / 20) or 1, locked=locked, order=order, total=total,
                      tiles=[s for s in shows if s["item_count"]],
                      resume=continue_watching() if page <= 1 and not q and not tag else [],
                      up_next=up_next_cards() if page <= 1 and not q and not tag else [],
                      empty=not total and not q and not tag and not db.one("SELECT 1 FROM posts LIMIT 1"))

    def feed_tags() -> list[dict]:
        """The site's tags that archived posts carry, by name, with how many posts each (those in your tier)."""
        return db.q("SELECT t.name AS name, COUNT(DISTINCT p.id) AS n FROM posts p, json_each(p.tag_ids) j "
                    "JOIN tags t ON t.id = CAST(j.value AS TEXT) WHERE p.status NOT IN ('gone', 'locked') "
                    "GROUP BY t.name ORDER BY t.name COLLATE NOCASE")

    CONTINUE_MIN = 10.0   # seconds in before an episode counts as started

    def continue_entries(limit: int = 12) -> list[dict]:
        """Episodes (video or audio) that were started and not finished, most recently played first, each with its
        progress in the version that was played last. The web app's row and /api/continue both come from here."""
        out, seen = [], set()
        for row in db.q("SELECT * FROM progress WHERE NOT finished AND position >= ? ORDER BY updated_at DESC LIMIT 200",
                        (CONTINUE_MIN,)):
            primary = ser.primary_of(row["post_id"])
            if not primary or primary["id"] in seen or primary["status"] == "locked":
                continue
            seen.add(primary["id"])
            members = ser.members(primary)
            item = ser.summary(primary, members)
            played = "audio" if row["timeline"] == "audio" else "video"
            part = item[played] or item["video"] or item["audio"]
            if not part:
                continue
            at = progress.get(db.post(part["post_id"]))
            duration = at.get("duration") or part.get("duration")
            if not duration or at["position"] >= duration:
                continue
            out.append({"primary": primary, "members": members, "item": item, "part": part, "at": at,
                        "played": played if item[played] else ("video" if item["video"] else "audio"),
                        "duration": duration, "played_at": row["updated_at"]})
            if len(out) >= limit:
                break
        return out

    def continue_watching(limit: int = 12) -> list[dict]:
        """The web app's Continue watching row. Each card opens the version that was played last, which resumes
        where it was left."""
        out = []
        for e in continue_entries(limit):
            item, at, duration = e["item"], e["at"], e["duration"]
            show = db.one("SELECT name FROM shows WHERE id=?", (item["show"],))
            out.append({**item, "played": e["played"], "href": f"/items/{e['part']['post_id']}",
                        "position": at["position"], "length": duration,
                        "fraction": max(0.0, min(1.0, at["position"] / duration)), "left": duration - at["position"],
                        "show_name": show["name"] if show else "", "played_at": e["played_at"]})
        return out

    def up_next_entries(limit: int = 12) -> list[dict]:
        """Up next (0.20.0, contract v0.38, asked for by the user on 2026-12-13 through the Tubedroid chat's suggestion
        14, with the rules the user picked): for each show with a finished episode, what comes after the last episode
        finished in the show's order: its Just Rolled With It when one is meant to follow that episode and isn't
        watched, else the next episode. Only Episodes and their Rolled count. A show whose next thing is started is
        left to Continue watching; a caught-up show is left out until a new episode comes; a show taken out by hand
        stays out until one of its episodes is played again. Locked episodes are listed, marked locked. The show
        watched most recently comes first, and each entry opens the version (video or audio) played last in the show.
        The web app's row and GET /api/up-next both come from here."""
        prog = {r["post_id"]: r for r in db.q("SELECT * FROM progress")}
        started = {e["primary"]["id"] for e in continue_entries(50)}
        hidden = {r["show_id"]: r["at"] for r in db.q("SELECT show_id, at FROM up_next_hidden")}
        shows: list[str] = []
        for pid, r in prog.items():
            if not r["finished"]:
                continue
            p = ser.primary_of(pid)
            if p and p["show_id"] and p["show_id"] not in shows:
                shows.append(p["show_id"])
        entries = []
        for show_id in shows:
            sql, args = item_query(show=show_id, tab="episodes", order="asc", include_locked=True)
            rows = [r for r in db.q(sql, args)
                    if (r["path_kind"] in MEDIA_KINDS or ((r["locked"] or r["status"] == "locked") and r["episode"] is not None))
                    and not rolled_mod.is_rolled(db, r["id"])]
            done = [k for k, r in enumerate(rows) if (prog.get(r["id"]) or {}).get("finished")]
            if not done:
                continue
            last = rows[done[-1]]
            # When the show was watched last, and in which version, over its episodes and their Rolled
            ids = [r["id"] for r in rows]
            rolled_ids = [rid for r in rows for rid in rolled_mod.rolled_for(db, r["id"])]
            played = [prog[i] for i in ids + rolled_ids if i in prog]
            if not played:
                continue
            newest = max(played, key=lambda r: r["updated_at"] or "")
            if show_id in hidden and (newest["updated_at"] or "") <= (hidden[show_id] or ""):
                continue
            card, reason = None, "next"
            for rid in rolled_mod.rolled_for(db, last["id"]):
                covers = rolled_mod.covers(db, rid)
                r = db.post(rid)
                if covers and covers[-1] == last["id"] and r and r["status"] != "gone" \
                        and not (prog.get(rid) or {}).get("finished"):
                    card, reason = r, "rolled"
                    break
            if card is None:
                if done[-1] + 1 >= len(rows):
                    continue   # caught up: back when a new episode is archived
                card = rows[done[-1] + 1]
            if card["id"] in started:
                continue       # already in Continue watching
            members = ser.members(card)
            item = ser.summary(card, members)
            item["progress"] = progress.of_item(card, members, item["video"], item["audio"])
            want = "audio" if newest["timeline"] == "audio" else "video"
            part = item[want] or item["video"] or item["audio"]
            version = None if not part else ("audio" if part is item["audio"] else "video")
            entries.append({"show": show_id, "reason": reason, "item": item, "after": last["id"],
                            "version": version, "post_id": part["post_id"] if part else card["id"],
                            "last_watched": iso(newest["updated_at"])})
        entries.sort(key=lambda e: e["last_watched"] or "", reverse=True)
        return entries[:limit]

    def up_next_cards(limit: int = 12) -> list[dict]:
        """Up next for the web app's Home, under Continue watching."""
        names = {r["id"]: r["name"] for r in db.q("SELECT id, name FROM shows")}
        return [{**e["item"], "show_id": e["show"], "show_name": names.get(e["show"], ""), "reason": e["reason"],
                 "version": e["version"], "href": f"/items/{e['post_id']}"} for e in up_next_entries(limit)]

    @app.post("/up-next/hide", dependencies=[Depends(web_auth)])
    def web_up_next_hide(show: str = Form(...)):
        hide_up_next(show)
        return RedirectResponse("/", 303)

    def hide_up_next(show_id: str) -> None:
        if not db.one("SELECT id FROM shows WHERE id=?", (show_id,)):
            raise HTTPException(404, "No such show")
        db.x("INSERT OR REPLACE INTO up_next_hidden (show_id, at) VALUES (?, ?)", (show_id, now()))

    def top_comments(post: dict) -> tuple[list[dict], bool]:
        """The two comments the feed shows under a post (pinned, then the most liked), and whether it has more."""
        top = sorted_comments(post) if post["comment_count"] or post["comments_fetched"] else []
        return top[:2], len(top) > 2

    def sorted_comments(post: dict, csort: str = "top") -> list[dict]:
        """A post's own comments. 'top' (most relevant, as on the site): pinned first, then the most liked.
        'new': pinned first, then newest first."""
        items = ser.comments(post, 1, 100000, only_post=post["id"])["items"]
        if csort == "new":
            return items  # already pinned first, then newest first
        return sorted(items, key=lambda c: (not c["pinned"], -(c["like_count"] or 0)))

    @app.get("/items/{post_id}/comments-html", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def item_comments_html(request: Request, post_id: int, csort: str = "top", offset: int = 0, limit: int = 10):
        """More comments for a post in the feed, as HTML. X-More says whether there are more after these."""
        post = db.post(post_id)
        if not post:
            raise HTTPException(404, "No such post")
        items = sorted_comments(post, "new" if csort == "new" else "top")
        offset, limit = max(0, offset), max(1, min(limit, 50))
        resp = templates.TemplateResponse(request, "comments_part.html", {"items": items[offset:offset + limit]})
        resp.headers["X-More"] = "1" if len(items) > offset + limit else "0"
        return resp

    @app.get("/items/{post_id}", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def item_page(request: Request, post_id: int, csort: str = "top"):
        post = db.post(post_id)
        if not post:
            raise HTTPException(404, "No such post")
        item = ser.post_full(post)
        csort = "new" if csort == "new" else "top"
        comments = {"items": sorted_comments(post, csort)}
        show = db.one("SELECT id, name FROM shows WHERE id=?", (item["show"],))
        # Every show and tab the post is in, as the site lists it: its own show first
        show_names = {r["id"]: r["name"] for r in db.q("SELECT id, name FROM shows")}
        places = [{"show": pl["show"], "name": show_names.get(pl["show"], pl["show"]), "tab": pl["tab"]}
                  for pl in item.get("places") or [{"show": item["show"], "tab": t} for t in item.get("tabs") or [item["tab"]]]]
        audio_at = api_progress(item["audio"]["post_id"]) if item["audio"] else None
        video_at = api_progress(item["video"]["post_id"]) if item["video"] and item["video"].get("url") else None
        # The side list, like the site's "Recently uploaded": newest posts from the same show
        sql, args = item_query(show=item["show"], separate=True)
        more = [ser.post_summary(r) for r in db.q(f"SELECT * FROM ({sql}) WHERE id != ? LIMIT 8", args + [post["id"]])]
        tx = transcripts.row(item["item_id"]) if item.get("transcript") else None
        # Just Rolled With It matched by hand (0.18.0): an episode's Rolled, or the episodes a Rolled is about
        rolled = [p for p in (db.post(i) for i in item.get("rolled") or []) if p]
        covered = [p for p in (db.post(i) for i in item.get("covers") or []) if p]
        return render(request, "item.html", item=item, comments=comments["items"], show=show, places=places,
                      rolled=rolled, covered=covered,
                      progress=audio_at, tx=tx,
                      video_progress=video_at,
                      more=more, csort=csort)

    @app.get("/items/{post_id}/files", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def item_files_page(request: Request, post_id: int, f: str = ""):
        """The file inspector: every file of a post, and of its other versions, each opened in place."""
        post = db.post(post_id)
        if not post:
            raise HTTPException(404, "No such post")
        own = files_mod.post_files(paths, post)
        primary = ser.primary_of(post_id) or post
        others = [e for e in files_mod.item_files(paths, ser.members(primary)) if e["post_id"] != post_id]
        titles = {m["id"]: m["title"] for m in ser.members(primary)}
        return render(request, "files.html", post=post, own=own, others=others, titles=titles, pick=f)

    def archived_posts() -> list[dict]:
        return db.q("SELECT id, media, embeds, handover, documents, attachments, images, thumbnail, links "
                    "FROM posts WHERE status IN ('complete', 'partial', 'gone')")

    files_cache: dict = {}

    def files_summary() -> list[dict]:
        """Admin > Files and the stats' file counts. Counting looks at every file, so the answer is kept until a
        post's files change (or for 10 minutes, for files changed outside the archiver)."""
        key = tuple(db.one("SELECT COUNT(*) AS n, MAX(last_fetched) AS f, COUNT(handover) AS h, "
                           "SUM(LENGTH(files)) + SUM(LENGTH(media)) + SUM(LENGTH(documents)) AS s "
                           "FROM posts WHERE status IN ('complete', 'partial', 'gone')").values())
        hit = files_cache.get("v")
        if hit and hit[0] == key and time.monotonic() - hit[1] < 600:
            return hit[2]
        rows = files_mod.summary(paths, archived_posts())
        files_cache["v"] = (key, time.monotonic(), rows)
        return rows

    # ------------------------------------------------------------------ the record of timing transcripts
    RECORD_SORTS = {"at": lambda e: e.get("at") or "", "title": lambda e: (e["title"] or "").lower(),
                    "found": lambda e: e.get("found") or 0, "placed": lambda e: e.get("placed_share") or 0,
                    "duration": lambda e: e.get("duration") or 0, "took": lambda e: e.get("took") or 0,
                    "speed": lambda e: e.get("speed") or 0, "peak": lambda e: e.get("peak_mb") or 0}

    def transcript_records(sort: str, order: str) -> tuple[list[dict], dict]:
        """Every episode with a transcript, with its latest try's figures, and the totals."""
        rows = db.q("SELECT t.item_id, t.lines, t.aligned, t.timing, p.title, p.show_id FROM transcripts t "
                    "LEFT JOIN posts p ON p.id = t.item_id")
        tries = {r["item_id"]: r["n"] for r in db.q("SELECT item_id, COUNT(*) AS n FROM transcript_runs GROUP BY item_id")}
        show_names = {s["id"]: s["name"] for s in db.q("SELECT id, name FROM shows")}
        episodes = []
        for r in rows:
            f = transcripts_mod.record_figures(r["timing"])
            if f["result"] == "waiting":
                primary = db.post(r["item_id"])
                if not (primary and transcripts.sound(ser.members(primary))):
                    f["result"] = "no_sound"
            episodes.append(dict(f, item_id=r["item_id"], title=r["title"] or f"Post {r['item_id']}",
                                 show=show_names.get(r["show_id"]), lines=r["lines"], tries=tries.get(r["item_id"], 0)))
        done = [e for e in episodes if e["result"] in ("timed", "mismatch", "error")]
        rest = sorted((e for e in episodes if e not in done), key=lambda e: e["title"].lower())
        done.sort(key=RECORD_SORTS.get(sort, RECORD_SORTS["at"]), reverse=(order != "asc"))
        heard = [e for e in done if e["result"] in ("timed", "mismatch") and e.get("took")]
        timed = [e for e in done if e["result"] == "timed"]
        sound, took = sum(e.get("duration") or 0 for e in heard), sum(e.get("took") or 0 for e in heard)
        lines = sum((e.get("placed") or 0) + (e.get("unplaced") or 0) for e in timed)
        counts = {k: sum(1 for e in episodes if e["result"] == k) for k in ("timed", "mismatch", "error", "waiting", "no_sound")}
        totals = dict(counts, episodes=len(episodes), sound=sound, took=took,
                      speed=round(sound / took, 2) if took else None,
                      found=(sum(e.get("found") or 0 for e in timed) / len(timed)) if timed else None,
                      placed=(sum(e.get("placed") or 0 for e in timed) / lines) if lines else None,
                      peak=max((e.get("peak_mb") or 0 for e in heard), default=None),
                      tries=db.one("SELECT COUNT(*) AS n FROM transcript_runs")["n"])
        return done + rest, totals

    @app.get("/admin/transcripts", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def admin_transcripts(request: Request, sort: str = "at", order: str = "desc"):
        sort = sort if sort in RECORD_SORTS else "at"
        order = "asc" if order == "asc" else "desc"
        episodes, totals = transcript_records(sort, order)
        claims = [{"item_id": i, "by": c["by"], "until": c["until"], "title": (db.post(i) or {}).get("title")}
                  for i, c in sorted(transcripts.claims().items())]
        return render(request, "admin_transcripts.html", episodes=episodes, totals=totals, sort=sort, order=order,
                      claims=claims, program=transcripts_mod.pc_program_version())

    @app.get("/admin/transcripts.csv", dependencies=[Depends(web_auth)])
    def admin_transcripts_csv():
        """Every try at timing a transcript, newest first, for a spreadsheet."""
        out = io.StringIO()
        cols = ["item_id", "title", "at", "result", "error", "duration_s", "took_s", "speed_x", "load_s",
                "match_took_s", "peak_mb", "model", "threads", "sessions", "started", "heard_again", "words",
                "words_heard", "found", "lines_placed", "lines_not_placed", "where", "host", "device",
                "compared_with", "start_diff_median_s", "start_diff_p90_s", "within_1s"]
        w = csv.writer(out)
        w.writerow(cols)
        for r in transcripts.runs():
            f = transcripts_mod.record_figures(r["timing"])
            c = f.get("compare") or {}
            w.writerow([r["item_id"], r["title"], r["at"], f["result"], f.get("error"), f.get("duration"), f.get("took"),
                        f.get("speed"), f.get("load"), f.get("match_took"), f.get("peak_mb"), f.get("model"),
                        f["threads_text"], f.get("sessions"), f.get("started"), f.get("heard_now"), f.get("words"),
                        f.get("heard"), f.get("found"), f.get("placed"), f.get("unplaced"), f["where"], f.get("host"),
                        f.get("device"), c.get("model"), c.get("median"), c.get("p90"), c.get("within_1s")])
        return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="jrwi-transcript-timings.csv"'})

    @app.get("/admin/files", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def admin_files(request: Request):
        return render(request, "admin_files.html", rows=files_summary(),
                      previewable=files_mod.PREVIEWABLE)

    @app.get("/pages", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def pages_index(request: Request):
        return render(request, "pages.html", pages=db.q("SELECT path, title, fetched FROM pages ORDER BY path"))

    @app.get("/page/{path:path}", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def page_view(request: Request, path: str):
        row = db.one("SELECT * FROM pages WHERE path=?", ("/" + path.strip("/"),))
        if not row:
            raise HTTPException(404, "That page hasn't been saved")
        return render(request, "page.html", page=row, html=clean_html(row["main_html"]))

    # ------------------------------------------------------------------ admin

    @app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def admin(request: Request):
        runs = db.q("SELECT * FROM runs ORDER BY id DESC LIMIT 15")
        events = db.q("SELECT * FROM events ORDER BY id DESC LIMIT 20")
        rows = [r for r in db.q("SELECT id, title, handover FROM posts WHERE handover IS NOT NULL "
                                "ORDER BY published DESC, id DESC") if r["handover"].get("status")]
        counts: dict = {}
        for r in rows:
            counts[r["handover"].get("status")] = counts.get(r["handover"].get("status"), 0) + 1
        handovers = {"rows": rows, "counts": counts,
                     "freed": sum((r["handover"].get("freed") or 0) for r in rows if r["handover"].get("status") == "done"),
                     "found": sum(1 for r in rows if r["handover"].get("found_in") == "tubearchivist"),
                     "find": db.setting("ta_find")}
        ta_set = TubeArchivist.from_settings(db.settings()).configured
        settings = db.settings()
        return render(request, "admin.html", st=status_obj(), runs=runs, events=events, handovers=handovers, ta_set=ta_set,
                      every=settings["check_interval_hours"], back_days=settings["recheck_days"],
                      comment_days=settings["comment_refresh_days"],
                      last_reparse=db.setting("last_reparse"),
                      feed_set=bool((settings.get("podcast_feed") or "").strip()), feed=podcast.summary(db),
                      feed_every=settings["feed_minutes"], tx=transcripts_panel(settings),
                      configured=bool(db.setting("site_email") or os.environ.get("JRWI_EMAIL")))

    def transcripts_panel(settings: dict) -> dict:
        s = transcripts.summary()
        last = s.get("last")
        if last:
            row = db.post(last["item_id"])
            last["title"] = row["title"] if row else str(last["item_id"])
        return dict(s, read=settings["transcripts_read"], when=scheduler.transcripts_mode(),
                    start=settings["transcripts_from"], until=settings["transcripts_until"],
                    now_on=scheduler.timing_now(), manual=scheduler.transcripts_manual,
                    model=transcripts.model(), threads=transcripts.threads(), bg=background_obj(),
                    paused=scheduler.transcripts_paused)

    @app.post("/admin/check", dependencies=[Depends(web_auth)])
    def admin_check(full: str = Form("")):
        scheduler.check_now(full=bool(full))
        return RedirectResponse("/admin", 303)

    @app.post("/admin/stop", dependencies=[Depends(web_auth)])
    def admin_stop():
        scheduler.stop()
        return RedirectResponse("/admin", 303)

    @app.post("/admin/feed/read", dependencies=[Depends(web_auth)])
    def admin_read_feed():
        """Read the podcast feed now, whatever it said last time; a new episode the archive hasn't found starts a
        check, as when it's read between checks."""
        result = scheduler.read_feed(force=True)
        if result.get("start_check"):
            scheduler.check_now()
        return RedirectResponse("/admin#feed", 303)

    @app.get("/admin/problems", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def admin_problems(request: Request):
        return render(request, "problems.html", rows=api_problems())

    @app.get("/admin/settings", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def admin_settings(request: Request, saved: bool = False, msg: str | None = None):
        return render(request, "settings.html", s=db.settings(), saved=saved, msg=msg, ta_status=db.setting("ta_status"),
                      env_login=bool(os.environ.get("JRWI_EMAIL")),
                      has_session=any(True for _ in archiver.client.session.cookies))

    @app.post("/admin/settings", dependencies=[Depends(web_auth)])
    async def admin_settings_post(request: Request):
        form = await request.form()
        s = db.settings()
        for key in ("site_email", "notify_url", "public_url", "ta_url"):
            db.set_setting(key, (form.get(key) or "").strip())
        if form.get("ta_token"):
            db.set_setting("ta_token", form["ta_token"].strip())
        elif form.get("ta_token_clear"):
            db.set_setting("ta_token", "")
        feed = (form.get("podcast_feed") or "").strip()
        if feed and urlparse(feed).scheme in ("http", "https") and urlparse(feed).hostname:
            if feed != db.setting("podcast_feed"):
                db.set_setting("podcast_feed", feed)
                db.set_setting("feed_state", {})
                scheduler.feed_read = None   # read the new one soon
        elif form.get("podcast_feed_clear"):
            db.set_setting("podcast_feed", "")
            db.set_setting("feed_state", {})
        if form.get("site_password"):
            db.set_setting("site_password", form["site_password"])
            archiver.client.clear_cookies()
        for key, cast in (("check_interval_hours", float), ("max_height", int), ("comment_refresh_days", int),
                          ("request_delay", float), ("recheck_days", int), ("feed_minutes", int),
                          ("watched_minutes_left", float), ("transcript_threads", int)):
            try:
                value = cast(form.get(key) or s[key])
                if key == "watched_minutes_left":
                    value = min(max(value, 0.0), 60.0)
                db.set_setting(key, value)
            except ValueError:
                pass
        for key in ("video", "audio", "images", "attachments", "comments", "google_docs", "public_pages",
                    "youtube_embeds", "handover", "transcripts_read", "update_check", "site_background"):
            db.set_setting(key, form.get(key) == "on")
        if form.get("update_check") == "on" and not s.get("update_check"):
            scheduler.updates_wake.set()   # switched on: ask now
        if form.get("transcript_model") in ("base.en", "small.en", "medium.en"):
            db.set_setting("transcript_model", form["transcript_model"])
        if form.get("transcripts_when") in ("off", "hours", "always"):
            db.set_setting("transcripts_when", form["transcripts_when"])
        for key in ("transcripts_from", "transcripts_until"):
            if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", form.get(key) or ""):
                db.set_setting(key, form[key])
        scheduler.transcripts_paused = False
        scheduler.kick_background()   # what's on may have changed
        if form.get("new_web_password"):
            if len(form["new_web_password"]) >= 8:
                db.set_setting("web_password_hash", hash_password(form["new_web_password"]))
                request.session.update(auth=True, pw=db.setting("web_password_hash")[-12:])
        if form.get("regenerate_token"):
            db.set_setting("api_token", new_token())
        if form.get("coordinator_token") == "new":
            db.set_setting("coordinator_token", new_token())
        elif form.get("coordinator_token") == "remove":
            db.set_setting("coordinator_token", "")
        return RedirectResponse("/admin/settings?saved=1", 303)

    @app.post("/admin/updates/check", dependencies=[Depends(web_auth)])
    def admin_updates_check():
        """Ask now whether a newer version is out, as the archiver does once a day."""
        updates_mod.check(db)
        return RedirectResponse("/admin#version", 303)

    @app.post("/admin/test-ta", dependencies=[Depends(web_auth)])
    def admin_test_ta():
        ta = TubeArchivist.from_settings(db.settings())
        if not ta.configured:
            msg = "Enter TubeArchivist's address and API token, and save, first."
        else:
            try:
                msg = "TubeArchivist: " + ta.ping() + "."
                db.set_setting("ta_status", {"ok": True, "message": "reachable", "at": now()})
            except TaError as e:
                msg = f"TubeArchivist: {e}."
                db.set_setting("ta_status", {"ok": False, "message": str(e), "at": now()})
        return RedirectResponse("/admin/settings?msg=" + quote(msg), 303)

    def check_site_login() -> tuple[bool, str]:
        """Ask the members feed whether the saved session is logged in."""
        from ..site.client import SiteError, logged_in
        from ..site.parse import soup_of
        try:
            _, text = archiver.client.page(archiver.client.abs("/supporters"))
        except SiteError as e:
            return False, f"Couldn't reach jrwishow.com: {e}"
        if logged_in(soup_of(text)):
            return True, "Logged in to jrwishow.com."
        return False, "jrwishow.com shows the login button, so this login doesn't work."

    @app.post("/admin/test-login", dependencies=[Depends(web_auth)])
    def admin_test_login():
        from ..site.client import SiteError
        if archiver.status.running:
            return RedirectResponse("/admin/settings?msg=" + quote("A check is running; try again when it's done."), 303)
        s = db.settings()
        email = os.environ.get("JRWI_EMAIL") or s["site_email"]
        password = os.environ.get("JRWI_PASSWORD") or s["site_password"]
        try:
            archiver.client.login(email, password, debug_file=paths.data / "login-debug.txt")
            msg = "Login worked."
        except SiteError as e:
            msg = f"Login failed: {e} (the login details page has more)."
        return RedirectResponse("/admin/settings?msg=" + quote(msg), 303)

    @app.post("/admin/cookies", dependencies=[Depends(web_auth)])
    async def admin_cookies(request: Request):
        form = await request.form()
        raw = form.get("cookies_text") or ""
        upload = form.get("cookies_file")
        if upload is not None and hasattr(upload, "read"):
            data = await upload.read()
            if data:
                raw = data.decode("utf-8", errors="replace")
        if not raw.strip():
            return RedirectResponse("/admin/settings?msg=" + quote("No cookies were given."), 303)
        try:
            n = archiver.client.import_cookies(raw)
        except (ValueError, KeyError):
            n = 0
        if n == 0:
            msg = "That file has no jrwishow.com cookies. Export them while you're logged in on jrwishow.com."
        else:
            ok, detail = check_site_login()
            msg = f"Imported {n} cookies. {detail}"
        return RedirectResponse("/admin/settings?msg=" + quote(msg), 303)

    @app.get("/admin/login-details", dependencies=[Depends(web_auth)])
    def admin_login_details():
        f = paths.data / "login-debug.txt"
        if not f.exists():
            return Response("No failed login has been recorded.", media_type="text/plain")
        return Response(f.read_text(encoding="utf-8"), media_type="text/plain; charset=utf-8")

    def loose_tags() -> list[dict]:
        """The site's tags that no show's tags match: shows that aren't in the Shows menu, and other topics."""
        names = show_tag_names(db)
        return [t for t in db.q("SELECT * FROM tags ORDER BY count DESC, name")
                if t["name"] and not tag_role(t["name"], names) and norm(t["name"]) not in GENERIC_TAG_TABS]

    @app.get("/admin/shows", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def admin_shows(request: Request, error: str = ""):
        rows = [{**r, **ser.show(r), "art_source": r["art_source"], "source": r["source"]}
                for r in db.q("SELECT * FROM shows ORDER BY sort, name")]
        return render(request, "admin_shows.html", rows=rows, loose=loose_tags(), error=error)

    @app.post("/admin/shows/add", dependencies=[Depends(web_auth)])
    def admin_shows_add(name: str = Form(...), aliases: str = Form("")):
        db.set_setting("not_shows", [x for x in (db.setting("not_shows") or []) if norm(x) != norm(name)])
        try:
            add_show(db, name, aliases=[a.strip() for a in aliases.split(",") if a.strip()])
        except ValueError as e:
            return RedirectResponse(f"/admin/shows?error={quote(str(e))}", 303)
        classify_all(db)
        reorganize(db, paths)
        return RedirectResponse("/admin/shows", 303)

    @app.post("/admin/shows/{show_id}/remove", dependencies=[Depends(web_auth)])
    def admin_shows_remove(show_id: str):
        """Shows added here, or made from a tag, can go; a tag's show stays gone until it's made a show again. The
        Shows menu's come back on their own."""
        row = db.one("SELECT * FROM shows WHERE id=? AND source IN ('manual', 'tags')", (show_id,))
        if row:
            if row["source"] == "tags":
                db.set_setting("not_shows", sorted(set(db.setting("not_shows") or []) | {row["name"]}))
            db.x("DELETE FROM shows WHERE id=?", (show_id,))
            classify_all(db)
            reorganize(db, paths)
        return RedirectResponse("/admin/shows", 303)

    PICTURES_PER_PAGE = 40

    @app.get("/admin/shows/{show_id}", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def admin_show(request: Request, show_id: str, page: int = 1, error: str = "", done: str = "", target: str = ""):
        row = db.one("SELECT * FROM shows WHERE id=?", (show_id,))
        if not row:
            raise HTTPException(404, "No such show")
        from_posts = post_pictures(db, paths.archive, show_id)
        pages = max(1, math.ceil(len(from_posts) / PICTURES_PER_PAGE))
        page = min(max(1, page), pages)
        shown = from_posts[(page - 1) * PICTURES_PER_PAGE:page * PICTURES_PER_PAGE]
        return render(request, "admin_show.html", show=row, art=files_url(row["art"]),
                      override=row["art_source"] == "override", source=ART_SOURCES.get(row["art_source"] or "", ""),
                      saved=[(r, files_url(r)) for r in saved_overrides(paths.archive, row)],
                      choices=[(c, files_url(c)) for c in art_choices(row)],
                      from_posts=[{**p, "url": files_url(p["rel"])} for p in shown], page=page, pages=pages,
                      total=len(from_posts), max_mb=MAX_PICTURE // 1024 // 1024, error=error, done=done,
                      # 0.19.0: the same pictures can be picked for audio players (target=audio)
                      target="audio" if target == "audio" else "", audio_art=files_url(audio_art_rel(db, row)),
                      audio_choice=row.get("audio_art"))

    def rolled_editor_rows(show_id: str) -> tuple[list[dict], list[dict]]:
        """A show's Just Rolled With It items, oldest first, with what each is matched to and a suggestion, and the
        show's episodes, for the Rolled editor."""
        sql, args = item_query(show=show_id, tab="aftershow", order="asc", include_locked=True)
        rolled_rows = db.q(sql, args)
        sql, args = item_query(show=show_id, tab="episodes", order="asc", include_locked=True)
        # Only episodes with a video or audio: a post such as "Riptide #135 | Art Scene" carries the number too.
        # And no Rolled: one tagged with the show's own tag is in its Episodes too, with the episode's number
        # (0.18.1, reported by the user on 2026-12-12)
        episodes = [{"id": r["id"], "title": r["title"], "season": r["season"] or 1, "episode": r["episode"],
                     "date": r["published"]} for r in db.q(sql, args)
                    if r["path_kind"] in MEDIA_KINDS and not rolled_mod.is_rolled(db, r["id"])]
        numbered: dict[tuple, list[int]] = {}
        for e in episodes:
            if e["episode"] is not None:
                numbered.setdefault((e["season"], e["episode"]), []).append(e["id"])
        rows, before = [], None
        for r in rolled_rows:
            season = r["season"] or 1
            now_covers = rolled_mod.covers(db, r["id"])
            guess = rolled_mod.suggest({"title": r["title"], "season": season, "date": r["published"]}, episodes, before)
            rows.append({"id": r["id"], "title": r["title"], "date": (r["published"] or "")[:10], "season": season,
                         "spec": rolled_mod.spec_of(db, now_covers, season, numbered), "covers": now_covers,
                         "suggest": rolled_mod.spec_of(db, guess, season, numbered) if guess else "",
                         "locked": bool(r["locked"]) or r["status"] == "locked"})
            before = r["published"] or before
        return rows, episodes

    def render_rolled(request: Request, row: dict, rows: list[dict], episodes: list[dict], errors: dict | None = None,
                      typed: dict | None = None, saved: int | None = None) -> HTMLResponse:
        lookup: dict[str, list[int]] = {}
        for e in episodes:
            if e["episode"] is not None:
                lookup.setdefault(f"{e['season']}:{e['episode']}", []).append(e["id"])
        titles = {e["id"]: e["title"] for e in episodes}
        for r in rows:
            r["cover_titles"] = [(i, titles.get(i) or (db.post(i) or {}).get("title") or f"post {i}") for i in r["covers"]]
        return render(request, "admin_rolled.html", show=row, rows=rows, errors=errors or {}, typed=typed or {},
                      saved=saved, lookup=lookup, posts={str(e["id"]): e["title"] for e in episodes},
                      unmatched=sum(1 for r in rows if not r["covers"]),
                      seasons=sorted({r["season"] for r in rows}))

    @app.get("/admin/shows/{show_id}/rolled", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def admin_rolled(request: Request, show_id: str, saved: int | None = None):
        """The Rolled editor (0.18.0): which episodes each of a show's Just Rolled With It posts is about, typed as
        episode numbers, all saved at once."""
        row = db.one("SELECT * FROM shows WHERE id=?", (show_id,))
        if not row:
            raise HTTPException(404, "No such show")
        rows, episodes = rolled_editor_rows(show_id)
        return render_rolled(request, row, rows, episodes, saved=saved)

    @app.post("/admin/shows/{show_id}/rolled", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    async def admin_rolled_save(request: Request, show_id: str):
        """Saves every box that changed; one that can't be read is shown again with what was typed, and the
        others are saved."""
        row = db.one("SELECT * FROM shows WHERE id=?", (show_id,))
        if not row:
            raise HTTPException(404, "No such show")
        form = await request.form()
        rows, episodes = rolled_editor_rows(show_id)
        by_number: dict[tuple, list[int]] = {}
        for e in episodes:
            if e["episode"] is not None:
                by_number.setdefault((e["season"], e["episode"]), []).append(e["id"])
        known = {e["id"] for e in episodes}
        errors, typed, saved = {}, {}, 0
        for r in rows:
            text = str(form.get(f"covers_{r['id']}", r["spec"])).strip()
            if text == str(form.get(f"was_{r['id']}", r["spec"])).strip():
                continue
            try:
                ids: list[int] = []
                drop: set[int] = set()
                for token in rolled_mod.parse_spec(text, r["season"]):
                    if token[0] == "x":
                        drop.add(token[1])
                        continue
                    if token[0] == "p":
                        if token[1] not in known:
                            raise ValueError(f"p{token[1]} isn't one of this show's episodes")
                        ids.append(token[1])
                        continue
                    hit = by_number.get(token)
                    if not hit:
                        raise ValueError(f"this show has no episode {token[1]} in season {token[0]}")
                    ids += hit
                ids = [i for i in ids if i not in drop]
                if change_covers(r["id"], ids):
                    saved += 1
            except ValueError as e:
                errors[r["id"]], typed[r["id"]] = str(e), text
        if not errors:
            return RedirectResponse(f"/admin/shows/{quote(show_id)}/rolled?saved={saved}", 303)
        rows, episodes = rolled_editor_rows(show_id)
        return render_rolled(request, row, rows, episodes, errors=errors, typed=typed, saved=saved)

    def back_to_show(show_id: str, error: str = "", done: str = "", audio: bool = False) -> RedirectResponse:
        q = f"?error={quote(error)}" if error else (f"?done={quote(done)}" if done else "")
        if audio:
            q += ("&" if q else "?") + "target=audio"
        return RedirectResponse(f"/admin/shows/{quote(show_id)}{q}", 303)

    @app.post("/admin/shows/{show_id}/audio-art", dependencies=[Depends(web_auth)])
    def admin_show_audio_art(show_id: str, choice: str = Form(...)):
        """The show's picture for audio players (0.19.0): a picture in the archive, "show", "logo", or "auto" for
        each episode's own."""
        try:
            choose_audio_art(db, paths.archive, show_id, choice)
        except ValueError as e:
            return back_to_show(show_id, error=str(e), audio=True)
        return back_to_show(show_id, done="audio_off" if choice == "auto" else "audio_on", audio=True)

    @app.post("/admin/shows/{show_id}/audio-art/upload", dependencies=[Depends(web_auth)])
    async def admin_show_audio_art_upload(show_id: str, picture: UploadFile = File(...)):
        data = await picture.read(MAX_PICTURE + 1)
        try:
            if not data:
                raise ValueError("pick a picture to upload first")
            set_art_override(db, paths.archive, show_id, data, audio=True)
        except ValueError as e:
            return back_to_show(show_id, error=str(e), audio=True)
        return back_to_show(show_id, done="audio_on", audio=True)

    @app.post("/admin/shows/{show_id}/art", dependencies=[Depends(web_auth)])
    def admin_show_art(show_id: str, choice: str = Form(...)):
        """Override the show's picture with a picture in the archive or the JRWI logo, or (choice=auto) turn the
        override off."""
        try:
            choose_show_art(db, paths.archive, show_id, choice)
        except ValueError as e:
            return back_to_show(show_id, error=str(e))
        refresh_jellyfin(db, paths)
        return back_to_show(show_id, done="off" if choice == "auto" else "on")

    @app.post("/admin/shows/{show_id}/art/upload", dependencies=[Depends(web_auth)])
    async def admin_show_art_upload(show_id: str, picture: UploadFile = File(...)):
        data = await picture.read(MAX_PICTURE + 1)
        try:
            if not data:
                raise ValueError("pick a picture to upload first")
            set_art_override(db, paths.archive, show_id, data)
        except ValueError as e:
            return back_to_show(show_id, error=str(e))
        refresh_jellyfin(db, paths)
        return back_to_show(show_id, done="on")

    @app.post("/admin/shows/{show_id}/art/delete", dependencies=[Depends(web_auth)])
    def admin_show_art_delete(show_id: str, file: str = Form(...)):
        try:
            delete_saved_override(db, paths.archive, show_id, file)
        except ValueError as e:
            return back_to_show(show_id, error=str(e))
        return back_to_show(show_id, done="deleted")

    @app.post("/admin/shows", dependencies=[Depends(web_auth)])
    async def admin_shows_post(request: Request):
        form = await request.form()
        for r in db.q("SELECT id FROM shows"):
            if f"aliases_{r['id']}" in form:
                aliases = [a.strip() for a in form[f"aliases_{r['id']}"].split(",") if a.strip()]
                db.update("shows", "id", r["id"], {"aliases": aliases})
        classify_all(db)
        reorganize(db, paths)
        return RedirectResponse("/admin/shows", 303)

    @app.get("/admin/items/{post_id}", response_class=HTMLResponse, dependencies=[Depends(web_auth)])
    def admin_item(request: Request, post_id: int, queued: str = "", error: str = "", imported: str = "",
                   tx_error: str = "", kept: str = ""):
        p = db.post(post_id)
        if not p:
            raise HTTPException(404, "No such post")
        return render(request, "admin_item.html", p=p, shows=db.q("SELECT id, name FROM shows ORDER BY sort"),
                      tabs=TABS, queued=queued, st=status_obj(), ho=handover_of(p), yt=youtube_of(p), error=error,
                      tx=transcript_of(p),
                      imported=imported, tx_error=tx_error, kept=bool(kept),
                      date_line=None if p.get("published") else debug.date_line(paths, p))

    @app.get("/admin/items/{post_id}/debug.zip", dependencies=[Depends(web_auth)])
    def admin_post_debug_zip(post_id: int):
        """Everything the archive holds about a post, and what the archiver reads from its saved pages now, in one
        file for working out what went wrong (asked for by the user on 2026-11-30). No settings, passwords or tokens,
        and the post's video, audio, pictures and attachments are listed, not included (see debug.py)."""
        p = db.post(post_id)
        if not p:
            raise HTTPException(404, "No such post")
        primary = ser.primary_of(post_id) or p
        members = ser.members(primary)
        api: dict = {}
        for key, make in (("post", lambda: post_out(p, full=True)), ("item", lambda: item_out(primary, full=True)),
                          ("post_files", lambda: files_mod.post_files(paths, p)),
                          ("item_files", lambda: files_mod.item_files(paths, members))):
            try:
                api[key] = make()
            except Exception as e:   # a post the API can't give is worth seeing too
                api[key] = {"error": f"{type(e).__name__}: {e}"}
        row = transcripts.row(primary["id"])
        tx = ({"row": dict(row), "shift": transcripts.shift(primary["id"]),
               "tries": [{"at": r["at"], "timing": r["timing"]} for r in transcripts.runs(primary["id"])][:20]}
              if row else None)
        # The episode as computers that hear it see it, and TubeArchivist's own answer now (0.14.17)
        extra: dict = {}
        try:
            job = transcripts.job(primary, members)
            extra["transcript-job.json"] = job or {
                "job": None, "why": transcripts.why_no_sound(members) if not transcripts.sound(members)
                else "its transcript hasn't been read into lines"}
        except Exception as e:
            extra["transcript-job.json"] = {"error": f"{type(e).__name__}: {e}"}
        ta: list = []
        for yid in dict.fromkeys(e["youtube_id"] for m in members for e in m.get("embeds") or []
                                 if e.get("kind") == "youtube" and e.get("youtube_id")):
            transcripts._ta_seen.pop(yid, None)   # asked afresh
            try:
                video, why = transcripts.ta_video(yid)
            except Exception as e:
                video, why = None, f"{type(e).__name__}: {e}"
            if video:
                ta.append({"youtube_id": yid, "title": video.get("title"), "media_url": video.get("media_url"),
                           "media_size": video.get("media_size"), "size_used": video.get("_size"),
                           "duration": (video.get("player") or {}).get("duration"),
                           "published": video.get("published"), "date_downloaded": video.get("date_downloaded"),
                           "vid_last_refresh": video.get("vid_last_refresh"), "active": video.get("active"),
                           "channel_id": (video.get("channel") or {}).get("channel_id"),
                           "streams": [{k: st.get(k) for k in ("type", "codec", "bitrate", "width", "height")}
                                       for st in video.get("streams") or [] if isinstance(st, dict)]})
            else:
                ta.append({"youtube_id": yid, "why": why})
        extra["tubearchivist.json"] = ta
        tmp_dir = paths.data / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="post-debug-", suffix=".zip", dir=tmp_dir)
        os.close(fd)
        try:
            debug.write_zip(Path(name), db=db, paths=paths, post=p, primary=primary, members=members, api=api,
                            transcript=tx, version=VERSION, extra=extra)
        except Exception:
            Path(name).unlink(missing_ok=True)
            raise
        return FileResponse(name, media_type="application/zip", filename=f"jrwi-post-debug-{post_id}.zip",
                            background=BackgroundTask(lambda: Path(name).unlink(missing_ok=True)))

    def transcript_of(p: dict) -> dict | None:
        """The transcript of the episode this post is in, for its admin page, or None."""
        primary = ser.primary_of(p["id"]) or p
        row = transcripts.row(primary["id"])
        if not row:
            return None
        return {"item_id": primary["id"], "document": row["document"], "lines": row["lines"],
                "aligned": bool(row["aligned"]), "timing": row["timing"] or {}, "bg": background_obj(),
                "shift": transcripts.shift(primary["id"]),
                "runs": [dict(transcripts_mod.record_figures(r["timing"]), at=r["at"])
                         for r in transcripts.runs(primary["id"])]}

    def handover_of(p: dict) -> dict | None:
        """The hand-over to TubeArchivist of the episode this post is in: which post has (or had) the archived video,
        and where it stands."""
        primary = ser.primary_of(p["id"]) or p
        holder = next((m for m in ser.members(primary) if (m.get("handover") or {}).get("youtube_id")), None)
        if not holder:
            return None
        h = holder["handover"]
        return {"post": holder, "h": h, "text": handover.STATUSES.get(h.get("status"), ""),
                "gone": bool(holder.get("site_gone")), "tolerance": handover.TOLERANCE}

    def youtube_of(p: dict) -> dict | None:
        """The episode's YouTube videos for its admin page (0.24.0), when it has more than one or one was found in
        TubeArchivist: which it plays and why, each with whether TubeArchivist has it, its length and its gap."""
        primary = ser.primary_of(p["id"]) or p
        members = ser.members(primary)
        versions = handover.ranked(db, members)
        if not versions or (len(versions) == 1 and not versions[0]["embed"].get("found_in")
                            and not handover.choice(db, primary["id"])["youtube_id"]):
            return None
        out = []
        for n, v in enumerate(versions):
            h = db.post(v["post"]["id"]).get("handover") or {}
            shift = h.get("yt_shift") if h.get("youtube_post") == v["post"]["id"] and h.get("yt_shift_checked") else None
            out.append({"youtube_id": v["youtube_id"], "url": v["embed"].get("url"), "post": v["post"],
                        "in_ta": v["in_ta"], "lacks": handover.ta_lacks(db, v["youtube_id"]),
                        "duration": v["duration"], "published": v["published"], "used": n == 0,
                        "found_in": v["embed"].get("found_in"), "found_by": v["embed"].get("found_by"),
                        "shift": shift})
        return {"item_id": primary["id"], "versions": out, "why": versions[0].get("why"),
                "picked": handover.choice(db, primary["id"])["youtube_id"], "ref": handover.reference_length(members)}

    @app.post("/admin/items/{post_id}/youtube", dependencies=[Depends(web_auth)])
    def admin_item_youtube(post_id: int, choice: str = Form(...), youtube_id: str = Form("")):
        """Which YouTube video the episode plays (0.24.0): use (this one), auto (leave it to the archiver), or
        reject (a video found in TubeArchivist that isn't this episode's)."""
        p = db.post(post_id)
        if not p:
            raise HTTPException(404, "No such post")
        primary = ser.primary_of(post_id) or p
        members = ser.members(primary)
        ids = {e["youtube_id"] for _, e in handover.youtube_versions(members)}
        try:
            if choice == "auto":
                handover.pick(db, primary["id"], None)
            elif choice == "use":
                if youtube_id not in ids:
                    raise ValueError("that isn't one of this episode's YouTube videos")
                handover.pick(db, primary["id"], youtube_id)
            elif choice == "reject":
                handover.reject(db, members, youtube_id)
            else:
                raise ValueError("unknown choice")
        except ValueError as e:
            return RedirectResponse(f"/admin/items/{post_id}?error={quote(str(e))}#youtube", 303)
        db.event("youtube_changed", "The YouTube video this episode plays was set" if choice == "use" else
                 "The YouTube video this episode plays is the archiver's pick" if choice == "auto" else
                 f"YouTube video {youtube_id} was taken off", primary["id"], primary["title"] or "",
                 {"item_id": primary["id"], "youtube_id": youtube_id or None, "choice": choice})
        return RedirectResponse(f"/admin/items/{post_id}#youtube", 303)

    @app.post("/admin/items/{post_id}/handover", dependencies=[Depends(web_auth)])
    def admin_item_handover(post_id: int, choice: str = Form(...)):
        """keep: keep the archived video; allow: let it be handed over again; force: delete it at the next check even
        though the lengths differ; redownload: download the members-only video again (while the site still has it)
        and keep it; reject: a YouTube version found in TubeArchivist isn't this episode's (0.14.14)."""
        p = db.post(post_id)
        if not p:
            raise HTTPException(404, "No such post")
        try:
            if choice == "redownload":
                if not handover.is_done(p):
                    raise ValueError("the archived video is still there")
                handover.remember(db, post_id, p["handover"], status="keep", force=None)
                db.update("posts", "id", post_id, {"refetch": "page"})
                started = scheduler.check_now()
                return RedirectResponse(f"/admin/items/{post_id}?queued={'now' if started else 'later'}", 303)
            handover.set_choice(db, post_id, choice)
        except ValueError as e:
            return RedirectResponse(f"/admin/items/{post_id}?error={quote(str(e))}", 303)
        return RedirectResponse(f"/admin/items/{post_id}", 303)

    @app.post("/admin/items/{post_id}", dependencies=[Depends(web_auth)])
    async def admin_item_post(request: Request, post_id: int):
        form = await request.form()
        fields = {"show_override": form.get("show_override") or None, "tab_override": form.get("tab_override") or None}
        ep = (form.get("episode_override") or "").strip()
        fields["episode_override"] = int(ep) if ep.isdigit() else None
        season = (form.get("season_override") or "").strip()
        fields["season_override"] = int(season) if season.isdigit() else None
        db.update("posts", "id", post_id, fields)
        classify_all(db)
        reorganize(db, paths)
        return RedirectResponse(f"/admin/items/{post_id}", 303)

    @app.post("/admin/items/{post_id}/refetch", dependencies=[Depends(web_auth)])
    def admin_item_refetch(post_id: int, what: str = Form("page")):
        """Download a post again from the site: its page and comments, or (what=files) everything, files included."""
        if not db.post(post_id):
            raise HTTPException(404, "No such post")
        db.update("posts", "id", post_id, {"refetch": "files" if what == "files" else "page"})
        started = scheduler.check_now()
        return RedirectResponse(f"/admin/items/{post_id}?queued={'now' if started else 'later'}", 303)

    @app.post("/admin/refetch-all", dependencies=[Depends(web_auth)])
    def admin_refetch_all():
        """Fetch every archived post's page and comments again. Downloaded files are kept."""
        db.x("UPDATE posts SET refetch='page' WHERE status IN ('complete', 'partial') AND refetch IS NULL")
        scheduler.check_now()
        return RedirectResponse("/admin", 303)

    @app.get("/admin/items/{post_id}/transcript-job.zip", dependencies=[Depends(web_auth)])
    def admin_transcript_job_zip(post_id: int):
        """The job and its sound in one file, for the PC program's file mode (no network on the PC needed)."""
        primary, members = job_target(post_id)
        job = transcripts.job(primary, members)
        sound = transcripts.sound(members)
        if not job or not sound:
            raise HTTPException(404, "This episode has no read transcript, or no archived audio or video")
        tmp_dir = paths.data / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="job-", suffix=".zip", dir=tmp_dir)
        os.close(fd)
        try:
            sound_file = transcripts.fetch(sound)   # TubeArchivist's copy: its sound copied out first
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            Path(name).unlink(missing_ok=True)
            raise HTTPException(502, str(e)) from None
        with zipfile.ZipFile(name, "w", zipfile.ZIP_STORED) as z:   # sound is compressed already
            z.writestr("job.json", json.dumps(job, ensure_ascii=False, indent=1))
            z.write(sound_file, "sound/" + sound_file.name)
        return FileResponse(name, media_type="application/zip", filename=f"jrwi-job-{primary['id']}.zip",
                            background=BackgroundTask(lambda: Path(name).unlink(missing_ok=True)))

    @app.post("/admin/items/{post_id}/transcript-shift", dependencies=[Depends(web_auth)])
    def admin_transcript_shift(post_id: int, seconds: str = Form("0")):
        """Show this episode's lines later (or, below 0, earlier) by a number of seconds, in every app (0.14.11)."""
        p = db.post(post_id)
        if not p:
            raise HTTPException(404, "no such post")
        primary = ser.primary_of(post_id) or p
        back = f"/admin/items/{post_id}"
        try:
            value = float((seconds or "0").strip().replace(",", "."))
            if not math.isfinite(value):
                raise ValueError
        except ValueError:
            return RedirectResponse(f"{back}?tx_error={quote('the shift is a number of seconds, such as 0.5 or -1')}"
                                    "#transcripts", 303)
        transcripts.set_shift(primary["id"], value)
        return RedirectResponse(f"{back}#transcripts", 303)

    @app.get("/admin/items/{post_id}/transcript-debug.zip", dependencies=[Depends(web_auth)])
    def admin_transcript_debug_zip(post_id: int):
        """What the archiver keeps of an episode's transcript and timing, in one file, for working out what went
        wrong (asked for by the user on 2026-11-23): the transcript PDF, its lines as read and as timed, the words
        heard for the timing in use with their times, and every try. No settings, tokens or passwords, and not the
        sound itself."""
        primary, members = job_target(post_id)
        item_id = primary["id"]
        stored = transcripts._load(transcripts.lines_file(item_id))
        if not stored:
            raise HTTPException(404, "This episode's transcript hasn't been read")
        heard = transcripts._load(transcripts.heard_file(item_id))
        row = transcripts.row(item_id) or {}
        sound = transcripts.sound(members)
        doc = stored.get("document") or {}
        about = {
            "item_id": item_id, "title": primary.get("title"), "archiver": VERSION,
            "reading_version": transcripts_mod.VERSION, "made": datetime.now(timezone.utc).isoformat(),
            "transcript": {"document": doc.get("path"), "size": doc.get("size"), "lines": row.get("lines"),
                           "shift": transcripts.shift(item_id),
                           "aligned": bool(row.get("aligned")), "read_version": stored.get("version"),
                           "timeline": stored.get("timeline")},
            "timing_in_use": row.get("timing") or {},
            "sound": ({"post_id": sound["post_id"], "timeline": sound["timeline"], "size": sound["size"],
                       "duration": sound.get("duration"), "name": Path(sound["path"]).name,
                       "source": "tubearchivist" if sound.get("tubearchivist") else "archive"} if sound else None),
            "heard": ({"model": (heard.get("key") or {}).get("model"), "size": (heard.get("key") or {}).get("size"),
                       "until": heard.get("until"), "words": len(heard.get("words") or []), "took": heard.get("took")}
                      if heard else None),
            "hearing": dict(transcripts_mod.HEARING),
            "files": {"lines.json": "the lines as read, with their times when timed",
                      "heard.json": "the words heard for the timing in use: [start, end, word] in seconds",
                      "tries.json": "every try at timing this episode, newest first",
                      "transcript.pdf": "the transcript the lines were read from"}}
        tries = [{"at": r["at"], "timing": r["timing"]} for r in transcripts.runs(item_id)]
        tmp_dir = paths.data / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="debug-", suffix=".zip", dir=tmp_dir)
        os.close(fd)
        with zipfile.ZipFile(name, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("about.json", json.dumps(about, ensure_ascii=False, indent=1))
            z.writestr("lines.json", json.dumps(stored.get("lines") or [], ensure_ascii=False, indent=0))
            if heard:
                z.writestr("heard.json", json.dumps({k: v for k, v in heard.items() if k != "key"} |
                                                    {"model": (heard.get("key") or {}).get("model")},
                                                    ensure_ascii=False))
            z.writestr("tries.json", json.dumps(tries, ensure_ascii=False, indent=1))
            pdf = paths.archive / doc["path"] if doc.get("path") else None
            if pdf and pdf.is_file():
                z.write(pdf, "transcript.pdf")
        return FileResponse(name, media_type="application/zip", filename=f"jrwi-transcript-debug-{item_id}.zip",
                            background=BackgroundTask(lambda: Path(name).unlink(missing_ok=True)))

    @app.post("/admin/items/{post_id}/transcript-import", dependencies=[Depends(web_auth)])
    async def admin_transcript_import(post_id: int, result: UploadFile = File(...)):
        """A result file the PC program wrote, imported as the API's import does."""
        primary, members = job_target(post_id)
        back = f"/admin/items/{post_id}"
        try:
            data = await result.read(60_000_001)
            if not data or len(data) > 60_000_000:
                raise ValueError("pick the result file the PC program wrote")
            try:
                payload = json.loads(data)
            except ValueError:
                raise ValueError("that isn't a result file from the PC program") from None
            if not isinstance(payload, dict):
                raise ValueError("that isn't a result file from the PC program")
            if payload.get("item_id") and int(payload["item_id"]) != primary["id"]:
                raise ValueError("that result is for another episode")
            out = await run_in_threadpool(transcripts.import_heard, primary, members, payload)
        except ValueError as e:
            return RedirectResponse(f"{back}?tx_error={quote(str(e))}#transcripts", 303)
        kept = "" if out.get("replaced", True) else "&kept=1"
        return RedirectResponse(f"{back}?imported={quote(out['used'])}{kept}#transcripts", 303)

    @app.get("/admin/transcripts/jrwi_hear.py", dependencies=[Depends(web_auth)])
    def admin_pc_program():
        """The PC program, from this version of the archiver."""
        return FileResponse(transcripts_mod.PC_PROGRAM_FILE, media_type="text/x-python",
                            filename="jrwi_hear.py")

    @app.post("/admin/transcripts/time", dependencies=[Depends(web_auth)])
    def admin_transcripts_time(item: str = Form("")):
        """Time one episode's transcript now: the one given, or the newest not timed yet (the try-it button)."""
        target = int(item) if item.strip().isdigit() else None
        if target is not None:
            primary = ser.primary_of(target)
            target = primary["id"] if primary else None
        scheduler.transcript_now(target)
        back = f"/admin/items/{item}" if item.strip().isdigit() else "/admin"
        return RedirectResponse(back + "#transcripts", 303)

    @app.post("/admin/transcripts/all", dependencies=[Depends(web_auth)])
    def admin_transcripts_all():
        """Time every transcript not timed yet, until all are done, whatever the schedule in Settings."""
        scheduler.transcripts_all_now()
        return RedirectResponse("/admin", 303)

    @app.post("/admin/transcripts/pause", dependencies=[Depends(web_auth)])
    def admin_transcripts_pause():
        scheduler.pause_transcripts()
        return RedirectResponse("/admin#transcripts", 303)

    @app.post("/admin/reparse", dependencies=[Depends(web_auth)])
    def admin_reparse():
        scheduler.reparse_now()
        return RedirectResponse("/admin", 303)

    return app
