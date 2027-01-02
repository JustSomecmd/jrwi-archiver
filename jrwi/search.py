"""Searching what's said in the transcripts and written in the comments (0.27.0, contract v0.44, the Tubedroid
chat's suggestion 18).

Both are kept in SQLite's full-text index (FTS5): a transcript's lines, one row a turn, when it's read, and a post's
comments whenever they're saved. The index holds only the text, the episode or post and the line or comment, so
timing an episode again doesn't touch it: the times are looked up in the lines file for the episodes on the page.

What counts as found: every word, in any order, anywhere in one turn or one comment, whatever the capitals and
accents, with the last word allowed to be unfinished (it's searched while typing). Words in quotation marks are
those words in that order. When nothing has them all, what has most of them is given, marked `near`.
"""
from __future__ import annotations

import logging
import re
import unicodedata

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .db import Db

log = logging.getLogger("jrwi.search")

SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS line_search USING fts5(
    text, item_id UNINDEXED, line UNINDEXED, tokenize = "unicode61 remove_diacritics 2");
CREATE VIRTUAL TABLE IF NOT EXISTS comment_search USING fts5(
    body_text, comment_id UNINDEXED, post_id UNINDEXED, tokenize = "unicode61 remove_diacritics 2");
-- Which transcripts are in line_search, and from which reading of them
CREATE TABLE IF NOT EXISTS line_search_items (item_id INTEGER PRIMARY KEY, lines INTEGER, version INTEGER, at TEXT);
"""
# Raised when what goes into the index changes, so it's built again once
INDEX_VERSION = 1
NEAR_ROWS = 20000          # rows looked at when nothing has every word
CLOSE = 4                  # words between them at most for "close together", ranked after the words as typed
SNIPPET = 220              # characters of a turn or comment around what matched

_available: bool | None = None


def setup(db: "Db") -> bool:
    """Make the index's tables. False when this SQLite has no FTS5, and searching is then not offered."""
    global _available
    try:
        with db.lock:
            db.conn.executescript(SCHEMA)
        _available = True
    except Exception as e:   # sqlite3.OperationalError: no such module: fts5
        log.warning("searching transcripts and comments is off: this SQLite has no full-text index (%s)", e)
        _available = False
    return _available


def available() -> bool:
    return bool(_available)


# ------------------------------------------------------------------ filling the index

class _transaction:
    """One transaction (the connection otherwise commits each statement, which is slow for thousands of rows).
    Inside another, it leaves that one to commit."""
    def __init__(self, db: "Db"):
        self.db, self.mine = db, False

    def __enter__(self):
        if not self.db.conn.in_transaction:
            self.db.conn.execute("BEGIN")
            self.mine = True

    def __exit__(self, kind, *_):
        if self.mine:
            self.db.conn.execute("ROLLBACK" if kind else "COMMIT")

def index_lines(db: "Db", item_id: int, lines: list[dict]) -> None:
    """Put an episode's transcript in the index in place of what was there: its turns, numbered as in `lines`."""
    if not available():
        return
    from .transcripts import _now
    with db.lock, _transaction(db):
        db.conn.execute("DELETE FROM line_search WHERE item_id = ?", (item_id,))
        db.conn.executemany("INSERT INTO line_search (text, item_id, line) VALUES (?, ?, ?)",
                            [(l.get("text") or "", item_id, k) for k, l in enumerate(lines) if (l.get("text") or "").strip()])
        db.conn.execute("INSERT OR REPLACE INTO line_search_items (item_id, lines, version, at) VALUES (?, ?, ?, ?)",
                        (item_id, len(lines), INDEX_VERSION, _now()))


def drop_lines(db: "Db", item_id: int) -> None:
    if not available():
        return
    with db.lock, _transaction(db):
        db.conn.execute("DELETE FROM line_search WHERE item_id = ?", (item_id,))
        db.conn.execute("DELETE FROM line_search_items WHERE item_id = ?", (item_id,))


def index_comments(db: "Db", post_id: int) -> None:
    """Put a post's comments in the index in place of what was there, all at once (one at a time is far slower)."""
    if not available():
        return
    with db.lock, _transaction(db):
        db.conn.execute("DELETE FROM comment_search WHERE post_id = ?", (post_id,))
        db.conn.execute("INSERT INTO comment_search (body_text, comment_id, post_id) SELECT body_text, id, post_id "
                        "FROM comments WHERE post_id = ? AND COALESCE(body_text, '') != ''", (post_id,))


def build(db: "Db", transcripts) -> dict:
    """Fill the index with what isn't in it yet: every comment, once after the update that brought searching (or
    changed what's indexed), and every transcript read whose lines aren't in it. Safe to run again."""
    if not available():
        return {"transcripts": 0, "comments": 0}
    done = {"transcripts": 0, "comments": 0}
    if db.setting("comment_search_version") != INDEX_VERSION:
        with db.lock, _transaction(db):
            db.conn.execute("DELETE FROM comment_search")
            db.conn.execute("INSERT INTO comment_search (body_text, comment_id, post_id) SELECT body_text, id, post_id "
                            "FROM comments WHERE COALESCE(body_text, '') != ''")
        done["comments"] = db.one("SELECT COUNT(*) AS n FROM comment_search")["n"]
        db.set_setting("comment_search_version", INDEX_VERSION)
    indexed = {r["item_id"]: r for r in db.q("SELECT * FROM line_search_items")}
    for row in db.q("SELECT item_id, lines FROM transcripts"):
        have = indexed.get(row["item_id"])
        if have and have["version"] == INDEX_VERSION and have["lines"] == row["lines"]:
            continue
        stored = transcripts._load(transcripts.lines_file(row["item_id"]))
        if stored and stored.get("lines") is not None:
            index_lines(db, row["item_id"], stored["lines"])
            done["transcripts"] += 1
    # Transcripts gone from the archive
    known = {r["item_id"] for r in db.q("SELECT item_id FROM transcripts")}
    for item_id in set(indexed) - known:
        drop_lines(db, item_id)
    if done["transcripts"] or done["comments"]:
        log.info("search index: %d transcripts and %d comments put in", done["transcripts"], done["comments"])
    return done


# ------------------------------------------------------------------ what's typed

WORD = re.compile(r"\w+")


def fold(s: str) -> str:
    """As the index compares: small letters, no accents."""
    return "".join(c for c in unicodedata.normalize("NFKD", s.casefold()) if not unicodedata.combining(c))


def parse(q: str) -> list[dict]:
    """What's typed, as terms: {"words": [...], "phrase": bool, "prefix": bool}. A word outside quotation marks is a
    term of its own; the last one may be unfinished, unless a space follows it."""
    terms = []
    for m in re.finditer(r'"([^"]*)"?|(\S+)', q or ""):
        if m.group(1) is not None:
            words = [fold(w) for w in WORD.findall(m.group(1))]
            if words:
                terms.append({"words": words, "phrase": True, "prefix": False})
        else:
            for w in WORD.findall(m.group(2)):
                terms.append({"words": [fold(w)], "phrase": False, "prefix": False})
    if terms and not terms[-1]["phrase"] and q and not q[-1].isspace() and not q.rstrip().endswith('"'):
        terms[-1]["prefix"] = True
    return terms


def fts_query(terms: list[dict], any_of: bool = False) -> str:
    """The terms as FTS5 writes them, each in quotation marks so nothing typed is read as a command."""
    def one(t):
        text = " ".join(w.replace('"', '""') for w in t["words"])
        return f'"{text}"' + ("*" if t["prefix"] else "")
    return (" OR " if any_of else " ").join(one(t) for t in terms)


# ------------------------------------------------------------------ marking what matched

def _folded(text: str) -> tuple[str, list[int]]:
    """The text folded, with where each folded character came from."""
    out, where = [], []
    for k, c in enumerate(text):
        f = fold(c)
        out.append(f)
        where.extend([k] * len(f))
    return "".join(out), where


def _utf16(text: str, at: int) -> int:
    return len(text[:at].encode("utf-16-le")) // 2


def find(text: str, terms: list[dict]) -> tuple[list[tuple[int, int]], int]:
    """Where in text each term is (in characters), and how many of the terms are there."""
    folded, where = _folded(text)
    spans, found = [], 0
    for t in terms:
        pat = r"\W+".join(re.escape(w) for w in t["words"])
        # An unfinished word is marked whole, as it reads
        pat = rf"(?<!\w){pat}" + (r"\w*" if t["prefix"] else r"(?!\w)")
        hits = [(where[m.start()], where[m.end() - 1] + 1) for m in re.finditer(pat, folded)]
        if hits:
            found += 1
            spans += hits
    spans.sort()
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged, found


def char_marks(text: str, marks: list[list[int]]) -> list[list[int]]:
    """Marks in UTF-16 units back to Python's characters, for the web page."""
    units, at = [], 0
    for c in text:
        units.append(at)
        at += 2 if ord(c) > 0xFFFF else 1
    units.append(at)
    back = {u: k for k, u in enumerate(units)}
    return [[back.get(a, a), back.get(b, b)] for a, b in marks]


def snippet(text: str, spans: list[tuple[int, int]]) -> tuple[str, list[list[int]], int]:
    """A piece of text around its first match, with the marks in it in UTF-16 units, and where in text the piece
    begins. Long turns are paragraphs, so only the part around what was found is given."""
    text = text or ""
    if len(text) <= SNIPPET:
        lo, hi = 0, len(text)
    else:
        first = spans[0][0] if spans else 0
        lo = max(0, first - SNIPPET // 3)
        if lo:
            space = text.find(" ", lo)
            lo = space + 1 if 0 <= space < first else lo
        hi = min(len(text), lo + SNIPPET)
        if hi < len(text):
            space = text.rfind(" ", lo, hi)
            hi = space if space > max(lo, (spans[0][1] if spans else lo)) else hi
    piece = text[lo:hi]
    head = "… " if lo else ""
    tail = " …" if hi < len(text) else ""
    marks = [[_utf16(piece, max(a, lo) - lo) + len(head), _utf16(piece, min(b, hi) - lo) + len(head)]
             for a, b in spans if b > lo and a < hi]
    return head + piece + tail, marks, lo


# ------------------------------------------------------------------ searching

def _rows(db: "Db", table: str, cols: str, match: str, extra: str = "", args: tuple = (), limit: int | None = None):
    sql = f"SELECT {cols}, bm25({table}) AS rank FROM {table} WHERE {table} MATCH ? {extra} ORDER BY rank"
    if limit:
        sql += f" LIMIT {int(limit)}"
    try:
        return db.q(sql, (match,) + tuple(args))
    except Exception as e:   # what FTS5 can't read, though every term is quoted
        log.info("search %r couldn't be read: %s", match, e)
        return []


def as_typed(terms: list[dict]) -> str | None:
    """Every word typed, as one phrase in the order typed (the last unfinished when it is), for ranking."""
    words = [w for t in terms for w in t["words"]]
    if len(words) < 2:
        return None
    return '"' + " ".join(w.replace('"', '""') for w in words) + '"' + ("*" if terms[-1]["prefix"] else "")


def close_together(terms: list[dict]) -> str | None:
    if len(terms) < 2:
        return None
    return f"NEAR({fts_query(terms)}, {CLOSE})"


def _tiered(db: "Db", table: str, key: str, terms: list[dict], rows: list[dict]) -> list[dict]:
    """Rows with the words as typed first (tier 0), then with them close together (1), then anywhere (2), so the
    line someone remembers comes before long turns that only have the same common words (0.27.1). Within a tier,
    bm25 as before."""
    keys = key.split(", ")
    tier = {}
    for t, match in ((1, close_together(terms)), (0, as_typed(terms))):
        if match:
            for r in _rows(db, table, key, match):
                tier[tuple(r[k] for k in keys)] = t
    return [dict(r, tier=tier.get(tuple(r[k] for k in keys), 2)) for r in rows]


def line_rows(db: "Db", terms: list[dict]) -> tuple[list[dict], bool]:
    """Every line with every term, or when there's none (and more than one term), the lines with the most of them,
    marked near. Each row: item_id, line, rank, tier (0 the words as typed, 1 close together, 2 anywhere), found."""
    if not terms:
        return [], False
    rows = _rows(db, "line_search", "item_id, line", fts_query(terms))
    if rows or len(terms) == 1:
        return _tiered(db, "line_search", "item_id, line", terms, [dict(r, found=len(terms)) for r in rows]), False
    rows = _rows(db, "line_search", "item_id, line, text", fts_query(terms, any_of=True), limit=NEAR_ROWS)
    return _most(rows, terms, "text"), True


def comment_rows(db: "Db", terms: list[dict]) -> tuple[list[dict], bool]:
    if not terms:
        return [], False
    rows = _rows(db, "comment_search", "comment_id, post_id", fts_query(terms))
    if rows or len(terms) == 1:
        return _tiered(db, "comment_search", "comment_id, post_id", terms,
                       [dict(r, found=len(terms)) for r in rows]), False
    rows = _rows(db, "comment_search", "comment_id, post_id, body_text", fts_query(terms, any_of=True),
                 limit=NEAR_ROWS)
    return _most(rows, terms, "body_text"), True


def _most(rows: list[dict], terms: list[dict], col: str) -> list[dict]:
    counted = []
    for r in rows:
        n = find(r[col] or "", terms)[1]
        if n:
            counted.append({**{k: v for k, v in r.items() if k != col}, "found": n, "tier": 2})
    best = max((r["found"] for r in counted), default=0)
    return [r for r in counted if r["found"] == best]
