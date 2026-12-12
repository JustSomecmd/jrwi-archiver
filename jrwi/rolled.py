"""Which episodes each Just Rolled With It post is about (0.18.0, contract v0.36, asked for by the user on 2026-12-12).

The user matches them by hand on a show's Rolled page in the admin (with suggestions to take or leave), so an app
can ask, once an episode ends, whether to watch its Rolled or go on to the next episode. One Rolled can be about
several episodes ("#23 and #24", "[CASE FILE 1 & 2]"), and an episode could have more than one Rolled.

Links are kept between posts, and read through the items those posts belong to now, so they survive a version of
an episode turning up later and becoming its main post."""
from __future__ import annotations

import re

from .db import Db, now

# The numbers a Rolled's title gives, past a season's own ("Season 2", "S2E3" keeps the 3)
NUMBER_RE = re.compile(r"(?<![\w.])#?(\d{1,3})(?:\s*(?:-|–|—|to|thru|through)\s*#?(\d{1,3}))?(?![\w.])", re.I)
SEASON_WORD_RE = re.compile(r"\b(?:season|s)\s*\d{1,2}\b", re.I)


def item_id(db: Db, post_id: int) -> int | None:
    """The item a post belongs to now: its main post's ID."""
    p = db.one("SELECT id, pair_id FROM posts WHERE id=?", (post_id,))
    if not p:
        return None
    return p["pair_id"] or p["id"]


def is_rolled(db: Db, item: int) -> bool:
    """Whether an item is a Just Rolled With It: in a show's aftershow tab. One tagged only with its show's plain tag
    is in the show's Episodes too, and its title carries the episode's number ("Just Rolled With It | Riptide #136"),
    so a typed number matched it as well as the episode (reported by the user on 2026-12-12)."""
    p = db.one("SELECT tab, tabs, places FROM posts WHERE id=?", (item,)) or {}
    return p.get("tab") == "aftershow" or "aftershow" in (p.get("tabs") or []) or \
        any(str(pl).endswith(":aftershow") for pl in (p.get("places") or []))


def drop_rolled_episodes(db: Db) -> int:
    """Takes out matches that made a Rolled about another Rolled, which 0.18.0's editor let through when a typed
    number was a Rolled's too (reported by the user on 2026-12-12). Returns how many it took out."""
    gone = 0
    for r in db.q("SELECT rolled_post, episode_post FROM rolled_links"):
        ep = item_id(db, r["episode_post"])
        if ep is None or is_rolled(db, ep):
            db.x("DELETE FROM rolled_links WHERE rolled_post=? AND episode_post=?", (r["rolled_post"], r["episode_post"]))
            gone += 1
    return gone


def member_ids(db: Db, item: int) -> list[int]:
    return [item] + [r["id"] for r in db.q("SELECT id FROM posts WHERE pair_id=?", (item,))]


def episode_key(db: Db, item: int) -> tuple:
    """Where an episode sits in its show's Episodes, oldest first, as the Episodes tab orders them."""
    p = db.one("SELECT season, episode, episode_sort, published, id FROM posts WHERE id=?", (item,)) or {}
    sort = p.get("episode_sort") if p.get("episode_sort") is not None else p.get("episode")
    return (p.get("season") or 1, sort if sort is not None else 1e9, p.get("published") or "", p.get("id") or 0)


def _linked(db: Db, column: str, other: str, ids: list[int]) -> list[int]:
    marks = ",".join("?" * len(ids))
    rows = db.q(f"SELECT {other} AS p FROM rolled_links WHERE {column} IN ({marks})", ids)
    out: list[int] = []
    for r in rows:
        i = item_id(db, r["p"])
        if i is not None and i not in out and i not in ids:
            out.append(i)
    return out


def covers(db: Db, item: int) -> list[int]:
    """The episodes (item IDs) a Rolled item is about, in episode order. Any post of the item will do."""
    item = item_id(db, item) or item
    return sorted(_linked(db, "rolled_post", "episode_post", member_ids(db, item)), key=lambda i: episode_key(db, i))


def rolled_for(db: Db, item: int) -> list[int]:
    """The Rolled items about an episode, oldest first. Any post of the item will do."""
    item = item_id(db, item) or item
    found = _linked(db, "episode_post", "rolled_post", member_ids(db, item))
    return sorted(found, key=lambda i: ((db.one("SELECT published FROM posts WHERE id=?", (i,)) or {}).get("published") or "", i))


def set_covers(db: Db, rolled_post: int, episode_posts: list[int]) -> tuple[list[int], list[int]]:
    """Make a Rolled item about exactly these episodes (any of their posts' IDs). Returns (before, after) as item
    IDs, so the caller can tell whether anything changed."""
    rolled = item_id(db, rolled_post)
    if rolled is None:
        raise ValueError("no such post")
    before = covers(db, rolled)
    wanted: list[int] = []
    for p in episode_posts:
        i = item_id(db, p)
        if i is None:
            raise ValueError(f"no post {p}")
        if i == rolled:
            raise ValueError("a Rolled can't be about itself")
        if is_rolled(db, i):
            raise ValueError(f"post {p} is a Just Rolled With It, not an episode")
        if i not in wanted:
            wanted.append(i)
    marks = ",".join("?" * len(ids := member_ids(db, rolled)))
    db.x(f"DELETE FROM rolled_links WHERE rolled_post IN ({marks})", ids)
    at = now()
    for i in wanted:
        db.x("INSERT OR IGNORE INTO rolled_links (rolled_post, episode_post, at) VALUES (?, ?, ?)", (rolled, i, at))
    return before, covers(db, rolled)


def all_links(db: Db, show: str | None = None) -> list[dict]:
    """Every Rolled item with the episodes it's about, as {"rolled": id, "episodes": [ids]}, oldest Rolled first.
    show keeps those whose Rolled or an episode is in that show."""
    seen: dict[int, None] = {}
    for r in db.q("SELECT l.rolled_post FROM rolled_links l JOIN posts p ON p.id = l.rolled_post "
                  "ORDER BY p.published, p.id"):
        i = item_id(db, r["rolled_post"])
        if i is not None:
            seen.setdefault(i)
    out = []
    for i in seen:
        eps = covers(db, i)
        if not eps:
            continue
        if show:
            ids = [i] + eps
            marks = ",".join("?" * len(ids))
            hit = db.one(f"SELECT 1 FROM posts WHERE id IN ({marks}) AND (show_id = ? OR EXISTS (SELECT 1 FROM "
                         f"json_each(posts.places) pl WHERE pl.value LIKE ?))", ids + [show, f"{show}:%"])
            if not hit:
                continue
        out.append({"rolled": i, "episodes": eps})
    return out


def numbers_in(title: str) -> list[int]:
    """The episode numbers a Rolled's title names: "#136" is [136], "#23 and #24" and "[CASE FILE 1 & 2]" are both
    pairs, "#13-15" is 13 to 15. A season's number ("Season 2") isn't one."""
    text = SEASON_WORD_RE.sub(" ", title or "")
    out: list[int] = []
    for m in NUMBER_RE.finditer(text):
        a, b = int(m.group(1)), m.group(2)
        span = range(a, int(b) + 1) if b and 0 < int(b) - a <= 20 else [a]
        out += [n for n in span if n not in out]
    return out


def parse_spec(text: str, default_season: int) -> list[tuple]:
    """What the editor's box says, as (season, number) pairs: "13", "13-15", "13, 15", "S2 3-4", "S1 9, S2 1".
    A season written before numbers holds until the next one. "p12345" is an episode by its post ID, as ("p", id),
    for one without a number. Raises ValueError for anything else."""
    season, out = default_season, []
    for raw in re.split(r"[,;\s]+", (text or "").strip()):
        if not raw:
            continue
        m = re.fullmatch(r"(?i)s(\d{1,2})(?:e(\d{1,3})(?:-(?:s\d{1,2}e)?(\d{1,3}))?)?:?", raw)
        if m:
            season = int(m.group(1))
            if m.group(2):
                a, b = int(m.group(2)), int(m.group(3) or m.group(2))
                out += [(season, n) for n in range(a, b + 1)]
            continue
        m = re.fullmatch(r"(?i)-p(\d{1,12})", raw)
        if m:
            out.append(("x", int(m.group(1))))   # leaves out an episode a number matched, by its post ID
            continue
        m = re.fullmatch(r"(?i)p(\d{1,12})", raw)
        if m:
            out.append(("p", int(m.group(1))))   # an episode by its post ID, for one without a number
            continue
        m = re.fullmatch(r"#?(\d{1,3})(?:-#?(\d{1,3}))?", raw)
        if not m:
            raise ValueError(f"can't read \"{raw}\": write episode numbers, such as 13, 13-15 or S2 3")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if b < a or b - a > 50:
            raise ValueError(f"\"{raw}\" isn't a range of episodes")
        out += [(season, n) for n in range(a, b + 1)]
    return list(dict.fromkeys(out))


def spec_of(db: Db, items: list[int], default_season: int, numbered: dict | None = None) -> str:
    """The editor's text for a Rolled's episodes: "13-15", or "S1 9, S2 1" across seasons. numbered, the show's
    episodes by (season, number), says when a number stands for more episodes than these (Riptide's two #68s): the
    ones left out are then written as "-p<post>", so the box reads back as the same episodes."""
    pairs, loose, chosen = [], [], set(items)
    for i in items:
        p = db.one("SELECT season, episode FROM posts WHERE id=?", (i,)) or {}
        if p.get("episode") is None:
            loose.append(f"p{i}")   # an episode without a number, by its post ID
        else:
            pairs.append((p.get("season") or 1, p["episode"]))
    pairs = sorted(set(pairs))
    left_out = [f"-p{other}" for pair in pairs for other in (numbered or {}).get(pair, []) if other not in chosen]
    parts, season = [], default_season
    k = 0
    while k < len(pairs):
        s, a = pairs[k]
        b = a
        while k + 1 < len(pairs) and pairs[k + 1] == (s, b + 1):
            k += 1
            b += 1
        text = f"{a}-{b}" if b > a else f"{a}"
        if s != season:
            text, season = f"S{s} {text}", s
        parts.append(text)
        k += 1
    return ", ".join(parts + loose + left_out)


def suggest(rolled: dict, episodes: list[dict], earlier_rolled_day: str | None) -> list[int]:
    """A guess at the episodes a Rolled is about, for the editor to offer: those its title numbers, in its season,
    else the episodes that came out since the Rolled before it, up to its own day. rolled and episodes are item
    summaries with "season", "episode" and "date"."""
    season = rolled.get("season") or 1
    day = (rolled.get("date") or "")[:10]
    numbers = numbers_in(rolled.get("title") or "")
    if numbers:
        by_number = [e for e in episodes if (e.get("season") or 1) == season and e.get("episode") in numbers]
        if {e["episode"] for e in by_number} == set(numbers):
            # A number two episodes share (Riptide's two #68s): the one out before the Rolled, else both
            out = []
            for n in numbers:
                same = [e for e in by_number if e["episode"] == n]
                before = [e for e in same if (e.get("date") or "")[:10] <= day] if day else same
                out += [e["id"] for e in (before[-1:] if len(same) > 1 and before else same)]
            return out
    if not day:
        return []
    since = (earlier_rolled_day or "")[:10]
    return [e["id"] for e in episodes
            if since < (e.get("date") or "")[:10] <= day and (e.get("season") or 1) == season]
