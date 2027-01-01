"""Timed transcripts (contract v0.23).

A transcript is a PDF of a post whose name says it's one: a linked Google Doc or Drive file ("Episode transcription
here. [1RkmhusZ].pdf") or an attachment. The ones JRWI posts are Word files opened in Google Docs, laid out the same
way: each speaker's name in bold on a line of its own, then what they said; notes in brackets ("[laughter]") inside a
speech or on a line of their own. They give no times.

Reading turns the PDF into lines by that layout. Timing hears the episode once with faster-whisper, which gives the
words it heard with their times, and matches the transcript's words to them: runs of words that agree pin the lines
down, and a line whose words weren't heard goes right after the line before it, or gets no time when it sits by a long
gap, where there's no telling which side it belongs on. Mishearing a word costs little, as lines only need some of
their words found, so a small, quick model does.

Reading and timing run in a child process (python -m jrwi.transcripts), one episode at a time, so the speech model's
memory (about 1.5 GB for small.en) goes back to the system the moment it's done and the service itself never loads it.
Hearing goes in ten-minute pieces, each saved as it's done, so a check, the podcast feed or Stop can take over at any
time and the episode carries on from there later.
"""

from __future__ import annotations

import bisect
import gzip
import json
import logging
import os
import queue
import re
import resource
import statistics
import subprocess
import sys
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable
from urllib.parse import unquote

from . import VERSION as ARCHIVER
from . import search

log = logging.getLogger("jrwi.transcripts")

NAMED = re.compile(r"transcri(?:pt|ption)", re.I)
NOTE = re.compile(r"\[[^\]]*\]")
NOTE_ONLY = re.compile(r"^\s*(\[[^\]]*\]\s*)+$")
LEADING_NOTE = re.compile(r"^\s*\[[^\]]*\]")
LEADING_ASIDE = re.compile(r"^\s*(\[[^\]]*\]|\([^()]{1,60}\))")   # a note in brackets or parentheses first
# Not spoken, so not looked for in what was heard: notes in brackets, and the short ones in parentheses the early
# transcripts have ("(laughs)", "(Laughter)", "(interrupting)")
UNSPOKEN = re.compile(r"\[[^\]]*\]|\([^()]{1,60}\)")
# "Name: what they said", as the early transcripts have it, sometimes with a space before the colon ("Grizzly : ...")
COLON_NAME = re.compile(r"^([A-Z][\w .'’()&-]{0,40}?)\s*:\s+(\S.*)$")
LINE_NAME = re.compile(r"^([A-Z][\w .'’()&-]{0,40}?)\s*:(?:\s|$)")
# A time written before (or after) a speaker's name by a transcribing tool, as some transcripts kept:
# "[00:01:09.300] - Bizly", "00:01:09 Bizly:", "Bizly (01:09)". Alone, it heads a line with no speaker.
_TIME = r"[\[(]?\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?[\])]?"
TIMESTAMP = re.compile(rf"^\s*{_TIME}\s*(?:[-–—|:]\s*)?")
TRAILING_TIMESTAMP = re.compile(rf"\s*(?:[-–—|]\s*)?{_TIME}\s*$")
TIMESTAMP_NAME = re.compile(rf"^\s*{_TIME}\s*(?:[-–—|:]\s*)?([^\W\d][\w .'’()&-]{{0,40}}?)?\s*:?\s*$")
SPLIT = re.compile(r"[\s\-‐-―/]+")

CHUNK = 600.0        # seconds of sound heard at a time
OVERLAP = 10.0       # heard twice where two pieces meet, so no word is cut in half
# How the episode is heard, here and on another computer (contract v0.24: a job hands these over, so a PC hears the
# same way and its words match the same way)
HEARING = {"chunk": CHUNK, "overlap": OVERLAP, "language": "en", "beam_size": 1, "word_timestamps": True,
           "vad_filter": True, "condition_on_previous_text": False}
# The speakers' names were handed to the model as hotwords until 0.14.7. faster-whisper puts hotwords where the
# text said just before goes in the prompt, and the model took to writing the names out in a loop in place of what
# was said: with large-v3-turbo, 79% of the words "heard" in Wonderlust #4 were "Speaker 1" over and
# over (31 of its 57 minutes), and 26% of Unwitness Protection Program's Case File 1 (34 minutes in 973 bursts),
# whose speech was lost there. So none are given; a misheard name costs a word or two in matching.
HOTWORDS = False
MAX_IMPORT_WORDS = 400_000   # far more than a long episode has (about 35,000 words in three hours)
PACE = 0.3           # seconds a word takes, when an episode has too little running speech to measure its own
PAUSE = 0.3          # silence before a heard word of this long or longer: it starts a stretch of speech (settle)
SETTLE_MAX = 0.5     # the most such a word's start is moved later: a word stretched over seconds may have taken
                     # in the silence after it rather than before, and a line a little early beats one late
SHIFT_MAX = 30.0     # the most an episode's lines can be moved by hand on its admin page, either way (seconds)
LONG_GAP = 10.0      # a line with nothing heard, next to a longer gap, gets no time
MODELS = ("base.en", "small.en", "medium.en")
# Of how lines are read and matched: a change reads every transcript again and matches the words already heard to
# the new lines, without hearing anything again. 2 (0.14.5): the early "Name: what they said" transcripts.
# 3 (0.14.11): words after a pause start where they likely begin, and each episode's own pace (see settle).
# 4 (0.25.0): long turns are cut into parts, each with its own times (cut and part_times, contract v0.42).
# 5 (0.26.1): a time the transcriber left before a name ("[00:01:09.300] - Bizly") isn't part of it (TIMESTAMP).
VERSION = 5
# Claims on jobs (contract v0.28): how long a computer that's about to hear an episode keeps it, unless it renews
CLAIM_MINUTES = 30
CLAIM_MAX_MINUTES = 240
PC_PROGRAM_FILE = Path(__file__).resolve().parent / "pc" / "jrwi_hear.py"


def pc_program_version() -> str | None:
    """The version of the PC program this archiver hands out (jrwi/pc/jrwi_hear.py), for the ping and the jobs."""
    global _PC_PROGRAM
    if _PC_PROGRAM is None:
        try:
            m = re.search(r'^PROGRAM = "([^"]+)"', PC_PROGRAM_FILE.read_text(encoding="utf-8"), re.M)
            _PC_PROGRAM = m.group(1) if m else ""
        except OSError:
            _PC_PROGRAM = ""
    return _PC_PROGRAM or None


_PC_PROGRAM: str | None = None


# ------------------------------------------------------------------ finding

def find(members: list[dict], archive: Path) -> dict | None:
    """The item's transcript: a PDF whose name says transcript, from its audio post first, then its main post,
    then its other posts. None when it has none, or it isn't saved."""
    def rank(i_m):
        i, m = i_m
        return (0 if (m.get("media") or {}).get("audio") else 1 if i == 0 else 2, i)
    for _, m in sorted(enumerate(members), key=rank):
        for entry in list(m.get("documents") or []) + list(m.get("attachments") or []):
            name, rel = entry.get("name") or "", entry.get("url") or ""
            if not rel or not NAMED.search(name) or not name.lower().endswith(".pdf"):
                continue
            rel = unquote(rel.removeprefix("/files/"))
            path = archive / rel
            if path.is_file():
                return {"post_id": m["id"], "path": rel, "name": name, "size": path.stat().st_size}
    return None


# ------------------------------------------------------------------ reading (in the child)

def _physical_lines(pdf):
    for pno, page in enumerate(pdf.pages, 1):
        lines = []
        for w in page.extract_words(extra_attrs=["fontname"], use_text_flow=True):
            bold = "bold" in (w.get("fontname") or "").lower()
            if lines and abs(w["top"] - lines[-1]["top"]) <= 2:
                line = lines[-1]
                line["text"] += " " + w["text"]
                line["x1"] = w["x1"]
                line["bold"] = line["bold"] and bold
            else:
                lines.append({"top": w["top"], "bottom": w["bottom"], "x1": w["x1"], "text": w["text"],
                              "bold": bold, "page": pno})
        page.close()   # pdfplumber keeps every page otherwise: 470 MB for 359 pages rather than 55
        yield from lines


def _paragraphs(pdf):
    """Lines joined into paragraphs: wrapped lines sit closer together than paragraphs do, and a name is bold."""
    para, prev = None, None
    for line in _physical_lines(pdf):
        if para is None or line["bold"] != para["bold"]:
            starts = True
        elif line["page"] != prev["page"]:
            # Over a page break the paragraph goes on, unless the last line ended short and this one opens with a note
            starts = prev["x1"] < 480 and bool(LEADING_ASIDE.match(line["text"]))
        else:
            starts = line["top"] - prev["bottom"] > 8
        if starts:
            if para:
                yield para
            para = {"text": line["text"], "bold": line["bold"], "lines": [line["text"]]}
        else:
            para["text"] += " " + line["text"]
            para["lines"].append(line["text"])
        prev = line
    if para:
        yield para


def read_pdf(path: Path) -> list[dict]:
    """A transcript's lines: {"speaker", "text"}, a note or a group's line ("[all the players] Whoa!") of its own
    with speaker None. Two layouts: each name in bold on a line of its own, or "Name: what they said" in plain text
    under a title and cast list (the early transcripts, whose title is bold). Whichever there's more of decides; a
    transcript with neither is read paragraph by paragraph."""
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        paras = list(_paragraphs(pdf))
    return read_paragraphs(paras)


def _untime(paras: list[dict]) -> list[dict]:
    """Take out the times some transcribers left before each name. A paragraph that's a time with a name, or a time
    alone, is a name line however it's set (a time alone names no one: "(Laughter)" under it is nobody's line);
    a time at the start of a plain line ("00:01:09 Bizly: Hi") goes, leaving "Bizly: Hi"."""
    out = []
    for p in paras:
        m = TIMESTAMP_NAME.match(p["text"])
        if m:
            out.append({**p, "bold": True, "text": (m.group(1) or "").strip(), "timed_name": True})
            continue
        if p["bold"]:
            name = TRAILING_TIMESTAMP.sub("", TIMESTAMP.sub("", p["text"]))
            out.append({**p, "text": name} if name.strip() else {**p, "text": "", "timed_name": True})
            continue
        lines = [TIMESTAMP.sub("", t) if TIMESTAMP.match(t) and COLON_NAME.match(TIMESTAMP.sub("", t)) else t
                 for t in p.get("lines") or [p["text"]]]
        out.append({**p, "lines": lines, "text": " ".join(lines)})
    return out


def read_paragraphs(paras: list[dict]) -> list[dict]:
    paras = _untime(paras)
    bold = sum(1 for p in paras if p["bold"])
    colon = sum(1 for p in paras if not p["bold"] and COLON_NAME.match(p["text"].strip()))
    return _by_bold_names(paras) if bold > colon else _by_colon_names(paras)


def _by_bold_names(paras: list[dict]) -> list[dict]:
    out, speaker, turn = [], None, None
    for p in paras:
        text = p["text"].strip()
        if p["bold"]:
            speaker, turn = (text.rstrip(":").strip() or None), None
        elif NOTE_ONLY.match(text) or (turn is not None and LEADING_NOTE.match(text)):
            out.append({"speaker": None, "text": text})
            turn = None
        elif turn is None:
            turn = {"speaker": speaker, "text": text}
            out.append(turn)
        else:
            turn["text"] += "\n" + text
    return out


def _by_colon_names(paras: list[dict]) -> list[dict]:
    # How often each name opens a line: a speaker's comes up again and again, a title's or a cast list's once
    seen: dict[str, int] = {}
    for p in paras:
        for t in p.get("lines") or [p["text"]]:
            m = LINE_NAME.match(t)
            if m and not p["bold"]:
                seen[m.group(1).strip()] = seen.get(m.group(1).strip(), 0) + 1
    # Turns with no gap between them come out as one paragraph, so a paragraph is cut where a line opens with the
    # name of someone who speaks more than once
    pieces: list[tuple[bool, list[str]]] = []
    for p in paras:
        cur = None
        for t in p.get("lines") or [p["text"]]:
            m = None if p["bold"] else LINE_NAME.match(t)
            if cur is None or (m and seen.get(m.group(1).strip(), 0) >= 2):
                cur = [t]
                pieces.append((p["bold"], cur))
            else:
                cur.append(t)

    def speaker_of(piece) -> str | None:
        m = None if piece[0] else COLON_NAME.match(" ".join(piece[1]).strip())
        return m.group(1).strip() if m else None
    # The title and cast list come before the first line of someone who speaks often: notes, a line each
    first = next((k for k, piece in enumerate(pieces) if seen.get(speaker_of(piece) or "", 0) >= 3), 0)
    out = []
    for k, (is_bold, ls) in enumerate(pieces):
        if k < first:
            out.extend({"speaker": None, "text": t.strip()} for t in ls if t.strip())
            continue
        text = " ".join(ls).strip()
        m = None if is_bold else COLON_NAME.match(text)
        out.append({"speaker": m.group(1).strip(), "text": m.group(2).strip()} if m else {"speaker": None, "text": text})
    return out


# ------------------------------------------------------------------ matching

def norm(word: str) -> str:
    w = word.lower().replace("’", "'").replace("‘", "'")
    return re.sub(r"[^a-z0-9']", "", w).strip("'")


def tokens(text: str) -> list[str]:
    """The words of a line as they'd be heard: notes in brackets or parentheses aren't spoken."""
    return [t for t in (norm(w) for w in SPLIT.split(UNSPOKEN.sub(" ", text))) if t]


def heard_tokens(words: list) -> list[tuple[str, float, float]]:
    """Heard words as [start, end, word], split the way the transcript's are, each part with its share of the time."""
    out = []
    for start, end, word in words:
        parts = [t for t in (norm(w) for w in SPLIT.split(word)) if t]
        for k, t in enumerate(parts):
            step = (end - start) / len(parts)
            out.append((t, start + k * step, start + (k + 1) * step))
    return out


def _lis(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The longest run of pairs (sorted by their first) whose seconds go up too."""
    tails: list[int] = []
    at: list[int] = []
    prev: list[int | None] = [None] * len(pairs)
    for k, (_, j) in enumerate(pairs):
        pos = bisect.bisect_left(tails, j)
        if pos == len(tails):
            tails.append(j)
            at.append(k)
        else:
            tails[pos], at[pos] = j, k
        prev[k] = at[pos - 1] if pos else None
    out, k = [], (at[-1] if at else None)
    while k is not None:
        out.append(pairs[k])
        k = prev[k]
    return out[::-1]


def _blocks(a: list[str], b: list[str]) -> list[tuple[int, int, int]]:
    """Runs of words two long word lists share, in order, as (i, j, n). Three words in a row that occur once in each
    pin the lists to each other, as patience diff does, so a phrase said many times ("okay", "I think") can't pull
    a stretch out of place; the stretches between are matched as difflib does."""
    def unique_triples(seq: list[str], lo: int, hi: int) -> dict:
        seen: dict = {}
        for k in range(lo, hi - 2):
            g = (seq[k], seq[k + 1], seq[k + 2])
            seen[g] = None if g in seen else k
        return {g: k for g, k in seen.items() if k is not None}

    out: list[tuple[int, int, int]] = []

    def fill(alo: int, ahi: int, blo: int, bhi: int, depth: int) -> None:
        if alo >= ahi or blo >= bhi:
            return
        if (ahi - alo) * (bhi - blo) > 4_000_000 and depth < 4:
            ua, ub = unique_triples(a, alo, ahi), unique_triples(b, blo, bhi)
            anchors = _lis(sorted((ua[g], ub[g]) for g in ua.keys() & ub.keys()))
            if anchors:
                ca, cb = alo, blo
                for i, j in anchors:
                    if i < ca or j < cb:
                        continue
                    fill(ca, i, cb, j, depth + 1)
                    out.append((i, j, 3))
                    ca, cb = i + 3, j + 3
                fill(ca, ahi, cb, bhi, depth + 1)
                return
        for i, j, n in SequenceMatcher(None, a[alo:ahi], b[blo:bhi], autojunk=False).get_matching_blocks():
            if n:
                out.append((alo + i, blo + j, n))

    fill(0, len(a), 0, len(b), 0)
    merged: list[tuple[int, int, int]] = []
    for i, j, n in sorted(out):
        if merged and merged[-1][0] + merged[-1][2] == i and merged[-1][1] + merged[-1][2] == j:
            merged[-1] = (merged[-1][0], merged[-1][1], merged[-1][2] + n)
        else:
            merged.append((i, j, n))
    return merged


def _letters(word: str) -> int:
    return min(sum(1 for c in word if c.isalnum()), 10)


def settle(words: list) -> tuple[list, float]:
    """The words heard, each one after a pause starting where it likely begins, and the episode's pace (seconds a
    word takes in its running speech). The model stretches a word after a pause back into the silence before it: on
    Unwitness Protection Program Empty Graves Case File 1 (Debug data the user sent on 2026-11-25), words after a
    pause came out about 0.44 s long, against 0.16 to 0.24 s for words with as many letters in running speech, so
    the lines that begin there (925 of its 2,110) started about 0.18 s early, and the transcript was seen to run a
    little ahead. Such a word now starts no earlier than its end less the median length, in this episode's running
    speech, of words with as many letters, moved by SETTLE_MAX at most. Ends aren't moved. Since 0.14.11 (reading
    version 3)."""
    run: dict[int, list[float]] = {}
    prev_end = None
    for start, end, word in words:
        if prev_end is not None and start - prev_end <= 0.02 and end > start:
            run.setdefault(_letters(word), []).append(end - start)
        prev_end = end
    every = [d for v in run.values() for d in v]
    pace = PACE if len(every) < 200 else min(max(statistics.median(every), 0.15), 0.45)
    usual = {n: statistics.median(v) for n, v in run.items() if len(v) >= 20}
    out = []
    prev_end = None
    for start, end, word in words:
        if usual and (prev_end is None or start - prev_end >= PAUSE):
            n = _letters(word)
            d = usual[n] if n in usual else usual[min(usual, key=lambda m: abs(m - n))]
            if end - start > d:
                start = min(end - d, start + SETTLE_MAX)
        out.append([start, end, word])
        prev_end = end
    return out, pace


# Parts of a long turn (contract v0.42, the Tubedroid chat's suggestion 16): a turn is cut at the ends of its
# sentences and at its paragraphs, so a player can light up where in it the sound is
PART_MIN_WORDS = 4       # a shorter sentence joins the one after it ("Okay. Yeah. No, no." would flicker)
PART_MAX_WORDS = 40      # a longer run without a full stop is cut at a comma, dash or ellipsis near its middle
PART_LINE_WORDS = 12     # a turn of fewer spoken words isn't cut: it's read at a glance
SENTENCE_END = re.compile(r"(?:[.?!…]+[\"'”’)\]]*)(?=\s)")
SOFT_BREAK = re.compile(r"(?:,|;|:|…|\.\.\.|\s[-–—]|[–—])[\"'”’)\]]*(?=\s)")
# With none of those, before a word that starts a clause, as long spoken sentences run on with "and"
CLAUSE_WORD = re.compile(r"\s(?=(?:and|but|because|so|then|or|which|when|while)\s)", re.I)
NOT_AN_END = re.compile(r"(?:^|\s)(?:mr|mrs|ms|dr|st|jr|sr|vs|etc|e\.g|i\.e|[a-z])\.$", re.I)


def _spoken(text: str) -> int:
    return len(tokens(text))


def _soft_cuts(text: str, lo: int, hi: int) -> list[int]:
    """Cut points in text[lo:hi], a run without a full stop that's too long: at the comma, dash or ellipsis nearest
    its middle by spoken words (with none, before an "and", "but", "because" and the like), then the same for each
    half."""
    if _spoken(text[lo:hi]) <= PART_MAX_WORDS:
        return []
    half = _spoken(text[lo:hi]) / 2
    best = None
    for m in SOFT_BREAK.finditer(text, lo, hi):
        at = m.end()
        while at < hi and text[at].isspace():
            at += 1
        if lo < at < hi and not _inside_note(text, at):
            score = abs(_spoken(text[lo:at]) - half)
            if best is None or score < best[0]:
                best = (score, at)
    if best is None:
        for m in CLAUSE_WORD.finditer(text, lo, hi):
            at = m.end()
            if lo < at < hi and not _inside_note(text, at):
                score = abs(_spoken(text[lo:at]) - half)
                if best is None or score < best[0]:
                    best = (score, at)
    if best is None:
        return []
    at = best[1]
    return _soft_cuts(text, lo, at) + [at] + _soft_cuts(text, at, hi)


def _inside_note(text: str, at: int) -> bool:
    return any(m.start() < at < m.end() for m in UNSPOKEN.finditer(text))


def cut(text: str) -> list[int]:
    """Where a turn's parts begin, as indexes into its text (the first is 0), or [] when it isn't cut. Cut after
    the end of a sentence and at each paragraph, never inside a note, with short sentences joined to the next one
    (or the one before, at the end of a paragraph) and long runs cut at a comma or dash. Every cut is between two
    words, so the parts' words are the turn's words."""
    if _spoken(text) < PART_LINE_WORDS:
        return []
    # (where it begins, whether a paragraph begins there)
    points: dict[int, bool] = {}
    for m in SENTENCE_END.finditer(text):
        if NOT_AN_END.search(text[:m.end()].rstrip("\"'”’)]")) and not text[m.start()] in "?!…":
            continue
        at = m.end()
        while at < len(text) and text[at].isspace():
            at += 1
        if 0 < at < len(text) and not _inside_note(text, at):
            points[at] = "\n" in text[m.end():at]
    for m in re.finditer(r"\n\s*", text):
        at = m.end()
        if 0 < at < len(text) and not _inside_note(text, at):
            points[at] = True
    starts = [0] + sorted(points)
    bounds = starts + [len(text)]
    # Long runs without a full stop
    more = []
    for a, b in zip(bounds, bounds[1:]):
        more += _soft_cuts(text, a, b)
    for at in more:
        points.setdefault(at, False)
    starts = [0] + sorted(points)
    paragraph = [True] + [points[s] for s in starts[1:]]
    # Short ones join a neighbour: the one after, unless a paragraph begins there, then the one before
    changed = True
    while changed and len(starts) > 1:
        changed = False
        ends = starts[1:] + [len(text)]
        for k, (a, b) in enumerate(zip(starts, ends)):
            if _spoken(text[a:b]) >= PART_MIN_WORDS:
                continue
            after_ok = k + 1 < len(starts) and not paragraph[k + 1]
            if after_ok:
                del starts[k + 1], paragraph[k + 1]
            elif k > 0:
                del starts[k], paragraph[k]
            elif k + 1 < len(starts):   # the first, before a paragraph: it still goes with what follows
                del starts[k + 1], paragraph[k + 1]
            else:
                continue
            changed = True
            break
    if len(starts) < 2:
        return []
    # Each part's spoken words must add up to the turn's, so their times can be read off the words matched
    if sum(_spoken(text[a:b]) for a, b in zip(starts, starts[1:] + [len(text)])) != _spoken(text):
        return []
    return starts


def utf16(text: str, at: int) -> int:
    """An index into text in UTF-16 units, as JavaScript and Kotlin count, from Python's (in characters)."""
    return len(text[:at].encode("utf-16-le")) // 2


def part_times(text: str, at: list, k0: int, pace: float, start: float, end: float) -> list[dict] | None:
    """The parts of a timed turn, from the times of its words (at[k0:...], None where a word wasn't heard): each
    part from its first word heard, moved back by the pace for the words before it, to its last, moved on the same
    way. A part none of whose words were heard joins the one before it (the first, the one after), so every part
    has a time of its own. None when the turn isn't cut, or comes out as one part."""
    starts = cut(text)
    if not starts:
        return None
    parts = []
    k = k0
    for a, b in zip(starts, starts[1:] + [len(text)]):
        n = _spoken(text[a:b])
        heard = [j for j in range(k, k + n) if at[j] is not None]
        if heard:
            s = at[heard[0]][0] - (heard[0] - k) * pace
            e = at[heard[-1]][1] + (k + n - 1 - heard[-1]) * pace
            parts.append({"from": a, "start": s, "end": e})
        elif parts:
            pass                       # joins the one before: its text runs on to the next part's "from"
        else:
            parts.append({"from": a, "start": None, "end": None})
        k += n
    if parts and parts[0]["start"] is None:   # the first had nothing heard: it joins the one after
        if len(parts) < 2:
            return None
        parts[1]["from"] = 0
        parts.pop(0)
    if len(parts) < 2:
        return None
    parts[0]["start"] = start
    prev = start
    for p in parts:
        p["start"] = min(max(p["start"], prev), end)
        prev = p["start"]
    for i, p in enumerate(parts):
        nxt = parts[i + 1]["start"] if i + 1 < len(parts) else end
        p["end"] = end if i + 1 == len(parts) else max(p["start"], min(p["end"], nxt))
    return [{"start": round(p["start"], 2), "end": round(p["end"], 2), "from": utf16(text, p["from"])}
            for p in parts]


def match(lines: list[dict], words: list) -> dict:
    """Each line's start and end from the words heard. Returns {"lines": [...], "placed", "unplaced", "found"}:
    "found" is the share of the transcript's words that were heard, which says whether it's this episode's."""
    ref = [(t, i) for i, line in enumerate(lines) for t in tokens(line["text"])]
    words, pace = settle(words)
    hyp = heard_tokens(words)
    out = [dict(line, start=None, end=None) for line in lines]
    if not ref or not hyp:
        return {"lines": out, "placed": 0, "unplaced": len(lines), "found": 0.0}
    blocks = _blocks([t for t, _ in ref], [t for t, *_ in hyp])
    at: list[tuple[float, float] | None] = [None] * len(ref)
    for a, b, n in blocks:
        if n >= 2:   # two words or more in a row agree: an anchor
            for k in range(n):
                at[a + k] = hyp[b + k][1:]
    anchored = [k for k in range(len(ref)) if at[k] is not None]
    for a, b, n in blocks:
        if n == 1 and at[a] is None:
            # One word alone counts only where it falls between the anchors around it, at a likely pace
            j = bisect.bisect(anchored, a)
            lo = at[anchored[j - 1]][0] if j > 0 else float("-inf")
            hi = at[anchored[j]][0] if j < len(anchored) else float("inf")
            span = anchored[j] - anchored[j - 1] if 0 < j < len(anchored) else 50
            if lo <= hyp[b][1] <= hi and hi - lo < span * 1.5 + 30:
                at[a] = hyp[b][1:]
    found = sum(1 for x in at if x is not None) / len(ref)
    word_at = at   # (at is used for something else below)
    first_ref: dict[int, int] = {}
    last_ref: dict[int, int] = {}
    for k, (_, i) in enumerate(ref):
        first_ref.setdefault(i, k)
        last_ref[i] = k
    first: dict[int, float] = {}
    last: dict[int, float] = {}
    for k, (_, i) in enumerate(ref):
        if at[k] is not None:
            if i not in first:
                first[i] = max(0.0, at[k][0] - (k - first_ref[i]) * pace)
            last[i] = at[k][1] + (last_ref[i] - k) * pace
    n = len(out)
    starts: list[float | None] = [None] * n
    ends: list[float | None] = [None] * n
    prev = 0.0
    for i in range(n):   # starts in order: a line can't begin before the one above it
        if i in first:
            starts[i] = max(first[i], prev)
            ends[i] = max(starts[i], last[i])
            prev = starts[i]
    next_known: list[float | None] = [None] * n
    upcoming = None
    for i in range(n - 1, -1, -1):
        next_known[i] = upcoming
        if starts[i] is not None:
            upcoming = starts[i]
    prev_end = 0.0
    for i in range(n):
        if starts[i] is None:
            # Nothing of it heard: right after the line before, unless a long gap follows, where it can't be told
            # which side it's on, so it's shown without a time
            at = prev_end + 0.3 if i else 0.0
            nxt = next_known[i]
            if nxt is not None and nxt - at > LONG_GAP:
                continue
            if nxt is not None:
                at = min(at, nxt)
            starts[i] = ends[i] = at
        prev_end = ends[i]
    for i in range(n):
        if starts[i] is not None:
            nxt = next_known[i]
            end = ends[i] if nxt is None else min(ends[i], max(starts[i], nxt))
            out[i]["start"], out[i]["end"] = round(starts[i], 2), round(end, 2)
            if i in first:   # heard: a long turn's parts get times of their own (contract v0.42)
                parts = part_times(out[i]["text"], word_at, first_ref[i], pace, out[i]["start"], out[i]["end"])
                if parts:
                    out[i]["parts"] = parts
    placed = sum(1 for x in out if x["start"] is not None)
    return {"lines": out, "placed": placed, "unplaced": len(out) - placed, "found": round(found, 3),
            "words": len(ref)}


# ------------------------------------------------------------------ hearing (in the child)

def _decode(audio: Path, start: float, length: float):
    """A piece of the sound as 16 kHz mono floats, as Whisper takes it: about 38 MB for ten minutes."""
    import numpy as np
    from .site.download import ffmpeg_exe
    exe = ffmpeg_exe() or "ffmpeg"
    raw = subprocess.run([exe, "-nostdin", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(audio),
                          "-ac", "1", "-ar", "16000", "-f", "s16le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


PROGRESS_EVERY = 5.0   # seconds between the hearing's "how far" lines within a piece


class Pace:
    """How long the episode being heard has left, from how fast it has gone since hearing began (this time: an
    episode carried on from a saved piece counts from there, and loading the model doesn't count)."""

    def __init__(self) -> None:
        self.since: float | None = None
        self.share: float = 0.0

    def reset(self) -> None:
        self.since = None

    def left(self, share: float, now: float | None = None) -> float | None:
        now = time.monotonic() if now is None else now
        if self.since is None:
            self.since, self.share = now, share
            return None
        took, gained = now - self.since, share - self.share
        if took < 60 or gained < 0.005:
            return None   # too soon to tell
        return took * (1 - share) / gained


def left_text(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "under a minute left"
    if minutes < 60:
        return f"about {minutes} min left"
    hours, minutes = divmod(minutes, 60)
    return f"about {hours} h {minutes} min left" if minutes else f"about {hours} h left"


def _emit(msg: dict) -> None:
    msg["rss_mb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def hear(audio: Path, total: float, start_at: float, model_name: str, threads: int, models_dir: Path,
         hotwords: str | None) -> None:
    """Hear the sound from start_at to the end, a piece at a time, writing each piece's words as a line of JSON."""
    fake = os.environ.get("JRWI_FAKE_HEARING")
    if fake:   # tests: the words come from a file, in the pieces they'd come in
        words = json.loads(Path(fake).read_text())
        t = start_at
        while t < total:
            _emit({"from": t, "to": min(t + CHUNK, total),
                   "words": [w for w in words if t <= w[0] < t + CHUNK]})
            t += CHUNK
        return
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    from faster_whisper import WhisperModel
    _emit({"loading": model_name})
    began = time.monotonic()
    model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=threads,
                         download_root=str(models_dir))
    _emit({"ready": round(time.monotonic() - began, 1)})
    t = start_at
    while t < total - 0.5:
        length = min(CHUNK + OVERLAP, total - t)
        lo = t + OVERLAP / 2 if t > 0 else 0.0
        hi = t + CHUNK + OVERLAP / 2 if t + CHUNK < total else float("inf")
        segments, _ = model.transcribe(_decode(audio, t, length), language=HEARING["language"],
                                       beam_size=HEARING["beam_size"], word_timestamps=True,
                                       vad_filter=HEARING["vad_filter"],
                                       condition_on_previous_text=HEARING["condition_on_previous_text"],
                                       hotwords=hotwords or None)
        words = []
        told = time.monotonic()
        for seg in segments:   # heard as they're asked for, so how far it's got can be told as it goes
            for w in seg.words or []:
                s = t + w.start
                if lo <= s < hi and w.word.strip():
                    words.append([round(s, 2), round(t + w.end, 2), w.word.strip()])
            if time.monotonic() - told >= PROGRESS_EVERY:
                _emit({"at": round(min(t + seg.end, t + CHUNK, total), 1)})
                told = time.monotonic()
        _emit({"from": t, "to": min(t + CHUNK, total), "words": words})
        t += CHUNK


def _main(argv: list[str]) -> int:
    cmd = argv[0]
    if cmd == "read":
        lines = read_pdf(Path(argv[1]))
        Path(argv[2]).write_text(json.dumps(lines, ensure_ascii=False))
        _emit({"lines": len(lines)})
    elif cmd == "match":
        lines = json.loads(Path(argv[1]).read_text())
        words = json.loads(gzip.decompress(Path(argv[2]).read_bytes()))["words"]
        result = match(lines, words)
        Path(argv[3]).write_text(json.dumps(result, ensure_ascii=False))
        _emit({k: result[k] for k in ("placed", "unplaced", "found")})
    elif cmd == "hear":
        audio, total, start_at, model_name, threads, models_dir = argv[1:7]
        hear(Path(audio), float(total), float(start_at), model_name, int(threads), Path(models_dir),
             argv[7] if len(argv) > 7 else None)
    return 0


# ------------------------------------------------------------------ the job (in the service)

class Yielded(Exception):
    """Told to give way (Pause, another episode asked for, the end of the hours set): what was heard so far is
    kept, and the episode carries on later."""


class SoundChanged(Exception):
    """The file being heard changed or went while it was heard, as a check running alongside can do (downloading
    it again, moving it in the Jellyfin folder, handing the video over to TubeArchivist). Not the episode's fault:
    nothing is recorded, and it's tried again with what's there next time."""


class ModelProblem(Exception):
    """The speech model couldn't be downloaded or loaded: no episode is to blame, so the job stops."""


class Claimed(Exception):
    """Another computer, or the server, is hearing this episode (contract v0.28). claim: who, and until when."""

    def __init__(self, claim: dict) -> None:
        super().__init__(f"{claim.get('by')} is hearing it")
        self.claim = claim


class Transcripts:
    def __init__(self, db, paths, status) -> None:
        self.db = db
        self.paths = paths
        self.status = status
        self.dir = paths.archive / "transcripts"
        self._ta_seen: dict[str, tuple] = {}     # YouTube ID -> (when, TubeArchivist's video or None, why not, ttl,
        #                                          whether TubeArchivist couldn't be asked)
        self._fetch_lock = threading.Lock()
        self._claim_lock = threading.Lock()
        self.hearing: int | None = None   # the item the server's own timing is hearing now, if any

    # telling the coordinator and the apps (contract v0.34)
    def tell(self, type_: str, item_id: int, data: dict, message: str = "") -> None:
        """Record a transcript or job event for GET /api/events and the stream."""
        post = self.db.post(item_id) or {}
        self.db.event(type_, message, item_id, post.get("title") or "", {"item_id": item_id, **data})

    def todo_done(self, item_id: int) -> None:
        todo = [i for i in (self.db.setting("jobs_todo") or []) if i != item_id]
        self.db.set_setting("jobs_todo", todo)

    def announce_waiting(self) -> int:
        """job_waiting for every episode that has come to wait to be heard, and is free (no one has claimed it),
        since the last time: newly read, its sound changed, or a claim let go or run out. The first time, it only
        notes what waits, so an update doesn't announce every episode. Returns how many were announced."""
        todo = self.db.setting("jobs_todo")
        if todo is None:
            return 0
        claimed = set(self.claims())
        free = [i for i in todo if i not in claimed]
        announced = self.db.setting("jobs_announced")
        self.db.set_setting("jobs_announced", free)
        if announced is None:
            return 0
        new = [i for i in free if i not in set(announced)]
        for i in new:
            self.tell("job_waiting", i, {}, "Waiting to be heard")
        return len(new)

    # files
    def lines_file(self, item_id: int) -> Path:
        return self.dir / f"{item_id}.json.gz"

    def heard_file(self, item_id: int) -> Path:
        return self.dir / f"{item_id}.heard.json.gz"

    @staticmethod
    def _write(path: Path, data) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(gzip.compress(json.dumps(data, ensure_ascii=False).encode(), 6))
        tmp.replace(path)

    @staticmethod
    def _load(path: Path):
        try:
            return json.loads(gzip.decompress(path.read_bytes()))
        except (OSError, ValueError):
            return None

    def has(self, item_id: int) -> bool:
        return self.db.one("SELECT 1 FROM transcripts WHERE item_id=?", (item_id,)) is not None

    def row(self, item_id: int) -> dict | None:
        return self.db.one("SELECT * FROM transcripts WHERE item_id=?", (item_id,))

    def threads(self) -> int:
        try:
            n = int(self.db.setting("transcript_threads") or 0)
        except (TypeError, ValueError):
            n = 0
        return n if n > 0 else max(1, min(8, (os.cpu_count() or 2) // 2))

    def model(self) -> str:
        m = self.db.setting("transcript_model") or "small.en"
        return m if m in MODELS else "small.en"

    # the sound to hear
    def sound(self, members: list[dict]) -> dict | None:
        """The archived audio, or else the archived video's sound, or else (since 0.14.2) the sound of
        TubeArchivist's copy of the episode's YouTube video: {path, timeline, post_id, size, duration}, and for
        TubeArchivist's copy `tubearchivist`, its YouTube ID. Its path is where its sound is copied out to (fetch),
        and its size is the size of TubeArchivist's file, which says whether it's the same video."""
        for part, root in (("audio", self.paths.archive), ("video", self.paths.media)):
            for m in members:
                media = (m.get("media") or {}).get(part)
                if media and media.get("path") and (root / media["path"]).is_file():
                    f = root / media["path"]
                    return {"path": str(f), "timeline": part, "post_id": m["id"], "size": f.stat().st_size,
                            "duration": media.get("duration")}
        from .handover import youtube_version
        yt = youtube_version(members, self.db)
        if not yt:
            return None
        yid = yt[1]["youtube_id"]
        video, _ = self.ta_video(yid)
        if not video:
            return None
        from .tubearchivist import TubeArchivist
        handed = [str((m.get("handover") or {}).get("at") or "") for m in members]
        return {"path": str(self.ta_sound_file(yid)), "timeline": "video", "post_id": yt[0]["id"],
                "size": video["_size"], "duration": TubeArchivist.duration(video), "tubearchivist": yid,
                "handed_at": max(handed) or None}

    @staticmethod
    def same_sound(rec: dict, sound: dict) -> bool:
        """Whether a timing or a try was made from this sound. A file is told by its size. TubeArchivist's copy is
        also told by its YouTube video and length (since 0.14.17): with its "Embed metadata" setting on, TubeArchivist
        writes tags into a video's file again when it refreshes the video, which changes the file's size and not its
        sound, so its size alone made every episode heard from it count as unheard (reported by the user and the
        Winchivist chat on 2026-11-30, for all of Wonderlust)."""
        if rec.get("sound_size") == sound["size"]:
            return True
        yid = sound.get("tubearchivist")
        if not yid or rec.get("timeline") not in (None, "video"):
            return False
        if rec.get("sound_youtube_id"):
            if rec["sound_youtube_id"] != yid:
                return False
        else:
            # Made before 0.14.17, which didn't note the video: from this post, and after any hand-over, so not from
            # an archived video that was deleted since
            if rec.get("sound_post") != sound["post_id"]:
                return False
            if sound.get("handed_at") and str(rec.get("at") or "") <= sound["handed_at"]:
                return False
        a, b = rec.get("duration"), sound.get("duration")
        try:
            return bool(a and b) and abs(float(a) - float(b)) <= 2
        except (TypeError, ValueError):
            return False

    def why_no_sound(self, members: list[dict]) -> str:
        from .handover import youtube_version
        yt = youtube_version(members, self.db)
        if not yt:
            return "it has no audio or video in the archive, and no YouTube video"
        _, why = self.ta_video(yt[1]["youtube_id"])
        return f"its video is only on YouTube, and {why or 'TubeArchivist does not have it yet'}"

    def _ta(self):
        from .tubearchivist import TubeArchivist
        return TubeArchivist(self.db.setting("ta_url") or "", self.db.setting("ta_token") or "")

    def ta_video(self, youtube_id: str) -> tuple[dict | None, str | None]:
        """TubeArchivist's copy of a YouTube video, with `_size` and `_url` added, or (None, why not). Asked at most
        once an hour (every 15 minutes while it doesn't have it)."""
        hit = self._ta_seen.get(youtube_id)
        if hit and time.monotonic() - hit[0] < hit[3]:
            return hit[1], hit[2]
        ta = self._ta()
        video, why, ttl, unreachable = None, None, 3600, False
        if not ta.configured:
            why, ttl = "TubeArchivist isn't connected in the archiver's Settings, so its copy can't be heard", 60
        else:
            try:
                found = ta.video(youtube_id)
                url = ta.file_url(found) if found else None
                if not url:
                    why, ttl = "TubeArchivist doesn't have it yet", 900
                else:
                    size = found.get("media_size")
                    if not isinstance(size, (int, float)) or size <= 0:
                        import requests
                        r = requests.head(url, headers=ta.headers, timeout=20, allow_redirects=True)
                        size = int(r.headers.get("Content-Length") or 0)
                    video = dict(found, _size=int(size or 0), _url=url)
            except Exception as e:   # TubeArchivist down or refusing: said, and asked again in 5 minutes
                why, ttl, unreachable = f"TubeArchivist couldn't be asked ({type(e).__name__}: {e})", 300, True
        self._ta_seen[youtube_id] = (time.monotonic(), video, why, ttl, unreachable)
        return video, why

    def ta_unreachable(self, members: list[dict]) -> bool:
        """Whether the episode's sound would be TubeArchivist's copy, and TubeArchivist couldn't be asked about it
        just now (as opposed to not having it)."""
        from .handover import youtube_version
        yt = youtube_version(members, self.db)
        if not yt:
            return False
        video, _ = self.ta_video(yt[1]["youtube_id"])
        hit = self._ta_seen.get(yt[1]["youtube_id"])
        return video is None and bool(hit and hit[4])

    def ta_sound_file(self, youtube_id: str) -> Path:
        return self.paths.data / "transcripts" / "sound" / f"{youtube_id}.mka"

    def fetch(self, sound: dict) -> Path:
        """The sound as a file here. For TubeArchivist's copy, its sound track is copied out of it once, without
        converting it (it reads the whole video from TubeArchivist, so a long episode takes a minute or two), and
        kept until the episode has been timed or two days have passed."""
        f = Path(sound["path"])
        yid = sound.get("tubearchivist")
        if not yid:
            return f
        meta = f.with_suffix(".json")

        def ready() -> bool:
            try:
                return f.is_file() and json.loads(meta.read_text()).get("size") == sound["size"]
            except (OSError, ValueError):
                return False

        if ready():
            return f
        with self._fetch_lock:
            if ready():
                return f
            video, why = self.ta_video(yid)
            if not video:
                raise RuntimeError(why or "TubeArchivist doesn't have the video")
            from .site.download import ffmpeg_exe
            exe = ffmpeg_exe()
            if not exe:
                raise RuntimeError("ffmpeg is needed to copy the sound out of TubeArchivist's copy")
            f.parent.mkdir(parents=True, exist_ok=True)
            for old in f.parent.iterdir():   # copies left behind (never timed) go after two days
                try:
                    if time.time() - old.stat().st_mtime > 2 * 86400:
                        old.unlink()
                except OSError:
                    pass
            part = f.with_name(f.stem + ".part.mka")
            headers = "".join(f"{k}: {v}\r\n" for k, v in self._ta().headers.items())
            r = subprocess.run([exe, "-v", "error", "-y", "-headers", headers, "-i", video["_url"], "-map", "0:a:0",
                                "-vn", "-c", "copy", "-f", "matroska", str(part)],
                               capture_output=True, text=True, timeout=3600)
            if r.returncode != 0 or not part.is_file() or not part.stat().st_size:
                part.unlink(missing_ok=True)
                raise RuntimeError("the sound couldn't be copied out of TubeArchivist's copy: "
                                   + (r.stderr.strip().splitlines() or ["no sound track"])[-1][:300])
            part.replace(f)
            meta.write_text(json.dumps({"size": sound["size"], "youtube_id": yid}))
        return f

    def drop_sound(self, sound: dict) -> None:
        """TubeArchivist's copy's sound, once its episode is timed."""
        if sound.get("tubearchivist"):
            Path(sound["path"]).unlink(missing_ok=True)
            Path(sound["path"]).with_suffix(".json").unlink(missing_ok=True)

    def items(self, ser) -> list[tuple[dict, list[dict], dict]]:
        """Every item with a transcript, newest first."""
        out = []
        for primary in self.db.q("SELECT * FROM posts WHERE pair_id IS NULL AND status IN ('complete', 'partial') "
                                 "ORDER BY published DESC, id DESC"):
            members = ser.members(primary)
            doc = find(members, self.paths.archive)
            if doc:
                out.append((primary, members, doc))
        return out

    # children
    def _child(self, args: list[str], on_line: Callable[[dict], None] | None, should_yield: Callable[[], bool]) -> dict:
        """Run python -m jrwi.transcripts with args at a low priority, handing each line it writes to on_line.
        Stops it when should_yield() says so (Yielded). Returns the last line."""
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", OMP_NUM_THREADS=str(self.threads()),
                   HF_HOME=str(self.paths.data / "models" / "hf"), HF_HUB_DISABLE_TELEMETRY="1")
        proc = subprocess.Popen([sys.executable, "-m", "jrwi.transcripts", *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env,
                                preexec_fn=lambda: os.nice(10))
        lines: queue.Queue = queue.Queue()
        reader = threading.Thread(target=lambda: [lines.put(x) for x in proc.stdout] and None, daemon=True)
        reader.start()
        errors: list[str] = []
        err_reader = threading.Thread(target=lambda: errors.extend(proc.stderr), daemon=True)
        err_reader.start()
        last: dict = {}
        try:
            while True:
                try:
                    line = lines.get(timeout=1)
                except queue.Empty:
                    if proc.poll() is not None and not reader.is_alive():
                        break
                    if should_yield():
                        raise Yielded()
                    continue
                try:
                    last = json.loads(line)
                except ValueError:
                    continue
                if on_line:
                    on_line(last)
                if should_yield():
                    raise Yielded()
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        proc.wait()
        err_reader.join(timeout=2)
        if proc.returncode:
            tail = "".join(errors).strip().splitlines()[-1:] or [f"exit {proc.returncode}"]
            raise RuntimeError(tail[0][:300])
        return last

    # reading
    def read(self, primary: dict, doc: dict, should_yield, members: list[dict] | None = None) -> dict:
        """Read the transcript into lines. An episode that was timed keeps its timing: the words heard for the timing
        in use are matched to the new lines, without hearing anything again. That's done before anything is written,
        so a pause halfway loses nothing and the transcript is simply read again later."""
        before = (self.row(primary["id"]) or {}).get("timing") or {}
        # A timed episode heard from TubeArchivist's copy, while TubeArchivist can't be asked: read later, keeping its
        # timing, rather than writing its lines without times (0.14.17, the Winchivist chat's ask 4c)
        if members and before.get("at") and before.get("found") is not None and not self.sound(members) \
                and self.ta_unreachable(members):
            raise RuntimeError("TubeArchivist couldn't be asked about the episode's video, so its transcript is read "
                               "again later, keeping its timing")
        tmp = self.dir / f"{primary['id']}.lines.tmp"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._child(["read", str(self.paths.archive / doc["path"]), str(tmp)], None, should_yield)
        lines = json.loads(tmp.read_text())
        tmp.unlink(missing_ok=True)
        again = None
        if members and lines:
            try:
                again = self._match_again(primary, members, lines, before, should_yield)
            except Yielded:
                raise
            except Exception as e:
                log.warning("matching the transcript of %s again failed: %s", primary["id"], e)
        self._write(self.lines_file(primary["id"]), {"version": VERSION, "document": doc, "aligned": False,
                                                     "timeline": None, "lines": [dict(l, start=None, end=None)
                                                                                 for l in lines]})
        search.index_lines(self.db, primary["id"], lines)   # what the search finds (0.27.0)
        self.db.upsert("transcripts", "item_id", {
            "item_id": primary["id"], "document": doc["path"], "doc_size": doc["size"], "lines": len(lines),
            "aligned": 0, "timing": {}, "updated_at": _now()})
        if again:
            sound, result, aligned, timing = again
            self._store(primary, {"document": doc}, lines, sound, result, aligned, timing)
            self.record(primary, timing)
        self.tell("transcript_changed", primary["id"], {"why": "read", "lines": len(lines),
                                                        "aligned": bool(again and again[2])}, "Transcript read")
        return {"lines": len(lines), "matched_again": bool(again)}

    def _match_again(self, primary: dict, members: list[dict], lines: list, before: dict, should_yield):
        """For a transcript read again: the words heard for the timing in use, matched to the new lines, as
        (sound, result, aligned, timing). None when there's no such timing, or its sound changed since."""
        if not (before.get("at") and before.get("found") is not None):
            return None
        sound = self.sound(members)
        heard = self._load(self.heard_file(primary["id"])) or {}
        key = heard.get("key") or {}
        if not sound or not heard.get("words") or not self.same_sound(before, sound) \
                or key.get("size") != before.get("sound_size") or key.get("model") != before.get("model"):
            return None
        lines = [{"speaker": l["speaker"], "text": l["text"]} for l in lines]
        result, match_took = self._match(primary["id"], lines, self.heard_file(primary["id"]), should_yield)
        aligned = self._aligned(result, lines)
        timing = {k: v for k, v in before.items() if k not in ("compare", "compare_in_use", "used", "error")}
        timing.update(heard_now=False, read_again=True, match_took=match_took, words=result.get("words"),
                      found=result["found"], placed=result["placed"], unplaced=result["unplaced"], at=_now(),
                      error=None if aligned else self._mismatch(result))
        return sound, result, aligned, timing

    # timing
    def time(self, primary: dict, members: list[dict], should_yield, progress=None) -> dict:
        """Hear the item's sound (carrying on from what was heard before) and time its lines."""
        item_id = primary["id"]
        stored = self._load(self.lines_file(item_id)) or {}
        lines = [{"speaker": l["speaker"], "text": l["text"]} for l in stored.get("lines") or []]
        sound = self.sound(members)
        if not lines or not sound:
            raise RuntimeError("no transcript lines" if not lines else "no archived audio or video to hear")
        total = float(sound["duration"] or 0)
        if not total and not sound.get("tubearchivist"):
            from .sync import probe_duration
            total = float(probe_duration(Path(sound["path"])) or 0)
        if not total and sound.get("tubearchivist"):
            from .sync import probe_duration
            total = float(probe_duration(self.fetch(sound)) or 0)
        if not total:
            raise RuntimeError("the sound's length isn't known")
        model = self.model()
        # Without hotwords (0.14.7): words heard with them aren't carried on from, or matched again here
        key = {"path": sound["path"], "size": sound["size"], "model": model, "hotwords": False}
        heard = self._load(self.heard_file(item_id)) or {}
        if heard.get("key") != key:
            heard = {"key": key, "until": 0.0, "words": [], "took": 0.0, "peak_mb": 0}
        heard_now = heard["until"] < total - 0.5   # or only matched again, from what was heard before
        hot = None   # no hotwords since 0.14.7: see HOTWORDS
        if heard["until"] < total - 0.5:
            began = time.monotonic()
            # For the record: when hearing began, how often it was started (carrying on after a pause counts), and
            # every thread count it ran with, as the setting can change between pieces
            heard["started"] = heard.get("started") or _now()
            heard["sessions"] = int(heard.get("sessions") or 0) + 1
            if self.threads() not in heard.setdefault("threads_used", []):
                heard["threads_used"].append(self.threads())

            def piece(msg: dict) -> None:
                heard["peak_mb"] = max(heard.get("peak_mb") or 0, int(msg.get("rss_mb") or 0))
                if "words" in msg:
                    heard["words"].extend(msg["words"])
                    heard["until"] = msg["to"]
                    heard["took"] = round(heard.get("took", 0.0) + (time.monotonic() - piece.since), 1)
                    piece.since = time.monotonic()
                    self._write(self.heard_file(item_id), heard)
                    if progress:
                        progress(heard["until"] / total, "hearing")
                elif "at" in msg and progress:
                    progress(max(heard["until"], float(msg["at"])) / total, "hearing")
                elif "loading" in msg and progress:
                    progress(heard["until"] / total, "loading the speech model (downloaded once, the first time)")
                elif "ready" in msg:
                    heard["load"] = msg["ready"]
                    piece.ready = True
                    piece.since = time.monotonic()
            if sound.get("tubearchivist"):
                if progress:
                    progress(heard["until"] / total, "copying the sound out of TubeArchivist's copy")
                self.fetch(sound)
                began = time.monotonic()
            piece.since = began
            piece.ready = bool(os.environ.get("JRWI_FAKE_HEARING"))
            if progress:
                progress(heard["until"] / total, "hearing")
            try:
                self._child(["hear", sound["path"], str(total), str(heard["until"]), model, str(self.threads()),
                             str(self.paths.data / "models"), *([hot] if hot else [])], piece, should_yield)
            except RuntimeError as e:
                if not _same_file(sound):
                    raise SoundChanged(sound["path"]) from None
                if not piece.ready:
                    raise ModelProblem(f"the speech model {model} couldn't be loaded: {e}") from None
                raise
        if not _same_file(sound):
            raise SoundChanged(sound["path"])
        if progress:
            progress(1.0, "matching the lines to what was heard")
        result, match_took = self._match(item_id, lines, self.heard_file(item_id), should_yield)
        aligned = self._aligned(result, lines)
        timing = {"source": "server", "timeline": sound["timeline"], "sound_post": sound["post_id"],
                  "duration": round(total, 1), "sound_youtube_id": sound.get("tubearchivist"),
                  "sound_size": sound["size"], "model": model, "threads": (heard.get("threads_used") or
                                                                             [self.threads()])[-1],
                  "threads_used": heard.get("threads_used") or [self.threads()], "took": heard["took"],
                  "load": heard.get("load"), "peak_mb": heard["peak_mb"], "started": heard.get("started"),
                  "sessions": heard.get("sessions") or 1, "match_took": match_took, "heard_now": heard_now,
                  "heard": len(heard["words"]), "words": result.get("words"), "found": result["found"],
                  "placed": result["placed"], "unplaced": result["unplaced"], "at": _now(),
                  "error": None if aligned else self._mismatch(result), "no_hotwords": True}
        self._store(primary, stored, lines, sound, result, aligned, timing)
        self.record(primary, timing)
        self.drop_sound(sound)
        return timing

    def _match(self, item_id: int, lines: list, heard_path: Path, should_yield=lambda: False) -> tuple[dict, float]:
        """Match the transcript's lines to the words in a heard file, in a child process. (result, seconds)"""
        src = self.dir / f"{item_id}.match-in.json"
        dest = self.dir / f"{item_id}.match-out.json"
        src.write_text(json.dumps(lines, ensure_ascii=False))
        began = time.monotonic()
        try:
            self._child(["match", str(src), str(heard_path), str(dest)], None, should_yield)
            return json.loads(dest.read_text()), round(time.monotonic() - began, 1)
        finally:
            src.unlink(missing_ok=True)
            dest.unlink(missing_ok=True)

    @staticmethod
    def _aligned(result: dict, lines: list) -> bool:
        # A transcript that isn't this episode's (a link to another one) matches next to nothing
        return result["found"] >= 0.3 and result["placed"] >= 0.5 * max(1, len(lines))

    @staticmethod
    def _mismatch(result: dict) -> str:
        return (f"only {round(result['found'] * 100)}% of the transcript's words were heard, so it doesn't seem to "
                "be this episode's")

    def _store(self, primary: dict, stored: dict, lines: list, sound: dict, result: dict, aligned: bool,
               timing: dict) -> None:
        """Keep the timed lines (or, when the transcript isn't this episode's, the lines without times)."""
        self._write(self.lines_file(primary["id"]), {"version": VERSION, "document": stored.get("document"),
                                                     "aligned": aligned, "timeline": sound["timeline"],
                                                     "lines": result["lines"] if aligned else
                                                     [dict(l, start=None, end=None) for l in lines]})
        self.db.update("transcripts", "item_id", primary["id"], {"aligned": int(aligned), "timing": timing,
                                                                 "updated_at": _now()})

    # hearing on another computer (contract v0.24, every episode since v0.25)
    def job(self, primary: dict, members: list[dict], runs: list[dict] | None = None,
            claims: dict | None = None) -> dict | None:
        """What another computer needs to hear this episode as the archiver would: where its sound is, how to hear
        it, and the speakers' names to listen for, with which models have heard it already. None without read
        lines or sound."""
        stored = self._load(self.lines_file(primary["id"])) or {}
        lines = stored.get("lines") or []
        sound = self.sound(members)
        if not lines or not sound:
            return None
        duration = sound["duration"]
        if not duration and not sound.get("tubearchivist"):
            from .sync import probe_duration
            duration = probe_duration(Path(sound["path"]))
        row = self.row(primary["id"]) or {}
        timing = row.get("timing") or {}
        current = timing if timing.get("at") and self.same_sound(timing, sound) else {}
        part = sound["timeline"]
        return {"item_id": primary["id"], "title": primary.get("title"), "lines": len(lines),
                "timed": bool(row.get("aligned")),
                "timed_with": current.get("model") if current.get("found") is not None else None,
                "found": current.get("found"), "source": current.get("source") if current else None,
                "heard_with": self.heard_with(primary["id"], sound, runs),
                # v0.32: timed, from a sound other than this one (another file, or another video or length)
                "sound_changed": bool(row.get("aligned") and timing.get("at") and not current),
                "sound": {"post_id": sound["post_id"], "timeline": part, "size": sound["size"],
                          "duration": round(float(duration), 1) if duration else None,
                          "url": (f"/api/transcripts/sound/{sound['post_id']}" if sound.get("tubearchivist") else
                                  f"/api/{part}/{sound['post_id']}"), "name": Path(sound["path"]).name,
                          "source": "tubearchivist" if sound.get("tubearchivist") else "archive"},
                "hotwords": None, "hearing": dict(HEARING), "archiver": ARCHIVER,   # see HOTWORDS
                "program": pc_program_version(),
                "claimed": (self.claims() if claims is None else claims).get(primary["id"])}

    def heard_with(self, item_id: int, sound: dict, runs: list[dict] | None = None) -> list[str]:
        """The models that have heard this sound to the end and been matched, here or on another computer."""
        if runs is None:
            runs = [r["timing"] for r in self.runs(item_id)]
        # Only hearings without hotwords count (0.14.7), so run --all hears what was heard with them once more
        return sorted({t["model"] for t in runs if t and t.get("model") and t.get("found") is not None
                       and t.get("no_hotwords")
                       and (t.get("sound_size") is None or self.same_sound(t, sound))})

    def jobs(self, ser, limit: int | None = 20, every: bool = False) -> dict:
        """Episodes as jobs, newest first: those not timed yet, or with every, every episode whose transcript has
        been read and that has sound, timed or not. left_out says which episodes with a transcript can't be
        jobs, and why."""
        found = self.items(ser)
        runs: dict[int, list] = {}
        for r in self.db.q("SELECT item_id, timing FROM transcript_runs"):
            runs.setdefault(r["item_id"], []).append(r["timing"])
        out, left_out = [], []
        claims = self.claims()
        for primary, members, _ in (found if every else self.to_time(found)):
            if limit is not None and len(out) >= limit:
                break
            j = self.job(primary, members, runs.get(primary["id"], []), claims)
            if j:
                out.append(j)
            elif every:
                why = (self.why_no_sound(members) if not self.sound(members) else
                       "its transcript hasn't been read into lines yet (Settings > Transcripts > Read transcripts)")
                left_out.append({"item_id": primary["id"], "title": primary.get("title"), "why": why})
        return {"jobs": out, "left_out": left_out, "episodes": len(found)}

    # claims (contract v0.28): a computer about to hear an episode says so, and the server and other computers skip it
    def claims(self) -> dict[int, dict]:
        """Who is hearing which episode now: claims that haven't run out, and the server's own hearing."""
        out = {r["item_id"]: {"by": r["by"], "until": r["until"]}
               for r in self.db.q("SELECT item_id, by, until FROM transcript_claims WHERE until > ?", (_now(),))}
        if self.hearing is not None:
            out[self.hearing] = {"by": "server", "until": None}
        return out

    def claim(self, item_id: int, by: str, minutes: int = CLAIM_MINUTES, claim_id: str | None = None) -> dict:
        """Claim an episode for hearing, or renew a claim (claim_id from an earlier answer). Raises Claimed when the
        server is hearing it or another claim that hasn't run out has it."""
        import secrets
        from datetime import datetime, timedelta, timezone
        minutes = max(1, min(int(minutes), CLAIM_MAX_MINUTES))
        with self._claim_lock:
            if self.hearing == item_id:
                raise Claimed({"by": "server", "until": None})
            row = self.db.one("SELECT * FROM transcript_claims WHERE item_id=?", (item_id,))
            if row and row["until"] > _now() and (not claim_id or row["claim"] != claim_id):
                raise Claimed({"by": row["by"], "until": row["until"]})
            until = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")
            cid = claim_id or secrets.token_urlsafe(12)
            since = row["at"] if row and row["claim"] == cid else _now()   # a renewal keeps when it began
            self.db.upsert("transcript_claims", "item_id", {"item_id": item_id, "claim": cid, "by": by,
                                                            "until": until, "at": since})
        if not (row and row["claim"] == cid and row["until"] > _now()):
            self.tell("job_claimed", item_id, {"by": by, "until": until}, f"Being heard by {by}")
            self.announce_waiting()
        return {"item_id": item_id, "claim": cid, "by": by, "until": until}

    def release(self, item_id: int, claim_id: str | None = None) -> bool:
        """Let go of a claim: the one given, or with None any claim on the episode (its words came in)."""
        where, args = (("item_id=?", (item_id,)) if claim_id is None else
                       ("item_id=? AND claim=?", (item_id, claim_id)))
        with self._claim_lock:
            found = self.db.one(f"SELECT by FROM transcript_claims WHERE {where}", args)
            if found:
                self.db.x(f"DELETE FROM transcript_claims WHERE {where}", args)
        if found and claim_id is not None:
            self.tell("job_released", item_id, {"by": found["by"]}, f"{found['by']} let go of it")
            self.announce_waiting()
        return bool(found)

    def _start_hearing(self, item_id: int, respect_claims: bool) -> bool:
        """The server's own timing takes an episode, unless another computer has claimed it (an episode asked for
        on the admin page is heard anyway)."""
        with self._claim_lock:
            if respect_claims and self.db.one("SELECT 1 FROM transcript_claims WHERE item_id=? AND until > ?",
                                              (item_id, _now())):
                return False
            self.hearing = item_id
            return True

    def import_heard(self, primary: dict, members: list[dict], payload: dict) -> dict:
        """Time an episode with words heard on another computer: each result (one per model) is matched as the
        archiver's own would be, every one is recorded, and the one that found the most of the transcript's words
        is kept. Two or more are compared. Raises ValueError when it can't be used."""
        item_id = primary["id"]
        stored = self._load(self.lines_file(item_id)) or {}
        lines = [{"speaker": l["speaker"], "text": l["text"]} for l in stored.get("lines") or []]
        sound = self.sound(members)
        if not lines:
            raise ValueError("this episode's transcript hasn't been read")
        if not sound:
            raise ValueError("this episode has no archived audio or video")
        if int(payload.get("sound_size") or 0) != sound["size"]:
            raise ValueError("this episode's sound isn't the one that was heard: it changed since, or the result is "
                             "for another episode")
        results = payload.get("results")
        if not isinstance(results, list) or not results or len(results) > 6:
            raise ValueError("there are no results in it")
        self.dir.mkdir(parents=True, exist_ok=True)
        tries = []
        for res in results:
            words = res.get("words")
            if not isinstance(words, list) or len(words) > MAX_IMPORT_WORDS:
                raise ValueError("a result's words are missing or too many")
            try:
                words = [[round(float(w[0]), 2), round(float(w[1]), 2), str(w[2])[:80]] for w in words]
            except (TypeError, ValueError, IndexError):
                raise ValueError("a result's words aren't [start, end, word]") from None
            model = str(res.get("model") or "?")[:64]
            tmp = self.dir / f"{item_id}.import.json.gz"
            self._write(tmp, {"words": words})
            try:
                result, match_took = self._match(item_id, lines, tmp)
            finally:
                tmp.unlink(missing_ok=True)
            aligned = self._aligned(result, lines)

            def num(key, cast=float):
                try:
                    return cast(res[key]) if res.get(key) is not None else None
                except (TypeError, ValueError):
                    return None
            threads, workers = num("threads", int), num("workers", int)
            timing = {"source": "pc", "host": str(res.get("host") or "")[:80] or None,
                      "device": str(res.get("device") or "")[:40] or None,
                      "compute_type": str(res.get("compute_type") or "")[:20] or None,
                      "program": str(res.get("program") or "")[:20] or None,
                      "timeline": sound["timeline"], "sound_post": sound["post_id"],
                      "sound_youtube_id": sound.get("tubearchivist"),
                      "duration": round(float(res.get("until") or sound["duration"] or 0), 1) or None,
                      "sound_size": sound["size"], "model": model, "threads": threads, "workers": workers,
                      "threads_used": [threads] if threads else [], "batch": num("batch", int),
                      "took": num("took"), "load": num("load"), "decode": num("decode"), "peak_mb": num("peak_mb", int),
                      "started": None, "sessions": 1, "match_took": match_took, "heard_now": True,
                      "heard": len(words), "words": result.get("words"), "found": result["found"],
                      "placed": result["placed"], "unplaced": result["unplaced"], "at": _now(),
                      "error": None if aligned else self._mismatch(result), "no_hotwords": True}
            tries.append({"timing": timing, "result": result, "aligned": aligned, "words": words})
        if len(tries) > 1:
            base = tries[0]
            for other in tries[1:]:
                c = compare_lines(base["result"]["lines"], other["result"]["lines"])
                other["timing"]["compare"] = dict(c, model=base["timing"]["model"])
                base["timing"].setdefault("compare", dict(c, model=other["timing"]["model"]))
        # The timing in use now, if it was made from this same sound: each try is compared with it too, and it stays
        # in use when it found more of the transcript's words than the best of these (v0.25)
        row = self.row(item_id) or {}
        current = row.get("timing") or {}
        if not (current.get("at") and current.get("found") is not None and self.same_sound(current, sound)):
            current = {}
        before = None
        if current:
            before = {"model": current.get("model"), "source": current.get("source") or "server",
                      "found": current["found"], "at": current.get("at")}
            if row.get("aligned") and stored.get("aligned"):
                for x in tries:
                    c = compare_lines(stored.get("lines") or [], x["result"]["lines"])
                    x["timing"]["compare_in_use"] = dict(c, model=current.get("model"), source=before["source"])
        best = max(tries, key=lambda x: (x["aligned"], x["result"]["found"]))
        replaced = not current or (best["aligned"], best["result"]["found"]) >= (bool(row.get("aligned")),
                                                                               current["found"])
        if replaced:
            best["timing"]["used"] = True
            self._store(primary, stored, lines, sound, best["result"], best["aligned"], best["timing"])
            # What was heard, as if heard here, so Time it again only matches again (with the same model)
            self._write(self.heard_file(item_id), {
                "key": {"path": sound["path"], "size": sound["size"], "model": best["timing"]["model"],
                        "hotwords": False},
                "until": best["timing"]["duration"] or 0.0, "words": best["words"],
                "took": best["timing"]["took"] or 0.0, "peak_mb": best["timing"]["peak_mb"] or 0,
                "load": best["timing"]["load"], "sessions": 1, "threads_used": best["timing"]["threads_used"]})
        for x in tries:
            self.record(primary, x["timing"])
        self.drop_sound(sound)
        self.release(item_id)   # heard: whoever claimed it is done with it (v0.28)
        self.todo_done(item_id)
        self.tell("job_timed", item_id, {"model": best["timing"]["model"] if replaced else before["model"],
                                         "source": "pc" if replaced else before["source"], "replaced": replaced},
                  "Heard on another computer")
        if replaced:
            self.tell("transcript_changed", item_id, {"why": "timed", "aligned": best["aligned"]}, "Transcript timed")
        self.announce_waiting()
        return {"item_id": item_id, "used": best["timing"]["model"] if replaced else (before["model"] or "?"),
                "replaced": replaced, "before": before,
                "tries": [{k: x["timing"].get(k) for k in ("model", "device", "found", "placed", "unplaced", "took",
                                                            "load", "duration", "peak_mb", "error", "compare",
                                                            "compare_in_use", "used")}
                          | {"speed": record_figures(x["timing"])["speed"]} for x in tries]}

    def record(self, primary: dict, timing: dict) -> None:
        """Keep this try in the record of every timing (Admin > Transcripts), beside the episode's latest."""
        self.db.x("INSERT INTO transcript_runs (item_id, title, at, timing) VALUES (?, ?, ?, ?)",
                  (primary["id"], primary.get("title"), timing.get("at"), json.dumps(timing)))

    def runs(self, item_id: int | None = None) -> list[dict]:
        if item_id is None:
            return self.db.q("SELECT * FROM transcript_runs ORDER BY at DESC, id DESC")
        return self.db.q("SELECT * FROM transcript_runs WHERE item_id=? ORDER BY at DESC, id DESC", (item_id,))

    # what needs doing
    def to_read(self, found: list) -> list:
        out = []
        for primary, members, doc in found:
            row = self.row(primary["id"])
            stored = self._load(self.lines_file(primary["id"])) if row else None
            if not row or row["document"] != doc["path"] or row["doc_size"] != doc["size"] or not stored \
                    or stored.get("version") != VERSION:
                out.append((primary, members, doc))
        return out

    def to_time(self, found: list) -> list:
        out = []
        for primary, members, doc in found:
            row = self.row(primary["id"])
            sound = self.sound(members)
            if not row or not sound:
                continue
            timing = row["timing"] or {}
            if timing.get("at") and (timing.get("sound_size") is None or self.same_sound(timing, sound)):
                continue   # done, or tried: a mismatch stays as it is until the transcript or the sound changes
            out.append((primary, members, doc))
        return out

    def newest_untimed(self, found: list) -> int | None:
        """The newest item with a transcript that has sound to hear and hasn't been timed or tried, read or not."""
        claimed = self.claims()
        for primary, members, doc in found:
            row = self.row(primary["id"])
            if primary["id"] in claimed:
                continue   # another computer is hearing it (v0.28)
            if self.sound(members) and (not row or (not row["aligned"] and not (row["timing"] or {}).get("at"))):
                return primary["id"]
        return None

    def forget_gone(self, found: list) -> None:
        keep = {p["id"] for p, _, _ in found}
        for row in self.db.q("SELECT item_id FROM transcripts"):
            if row["item_id"] not in keep:
                self.db.x("DELETE FROM transcripts WHERE item_id=?", (row["item_id"],))
                self.lines_file(row["item_id"]).unlink(missing_ok=True)
                self.heard_file(row["item_id"]).unlink(missing_ok=True)
                search.drop_lines(self.db, row["item_id"])

    def run(self, ser, should_yield, one: int | None = None, read_on: bool = True, timing_on: bool = False) -> dict:
        """Read new and changed transcripts, then time them (newest first) when timing is on, or the one asked for.
        Returns what was done; raises Yielded when something else needs the scheduler."""
        found = self.items(ser)
        self.forget_gone(found)
        done = {"read": 0, "timed": 0}
        pending = self.to_read(found) if read_on else []
        if one is not None:
            pending = [x for x in pending if x[0]["id"] == one]
        if pending:
            self.status.begin("transcripts", total=len(pending), phase="Reading transcripts")
            for i, (primary, members, doc) in enumerate(pending):
                self.status.set(done=i, detail=primary["title"] or str(primary["id"]))
                try:
                    self.read(primary, doc, should_yield, members)
                    done["read"] += 1
                except Yielded:
                    raise
                except Exception as e:
                    log.warning("reading the transcript of %s failed: %s", primary["id"], e)
        todo = self.to_time(found)
        self.db.set_setting("jobs_todo", [p["id"] for p, _, _ in todo])
        self.announce_waiting()
        if one is not None:
            work = [x for x in found if x[0]["id"] == one]
        else:
            work = todo if timing_on else []
        if work:
            self.status.begin("transcripts", total=len(work), phase="Timing transcripts")
            for i, (primary, members, doc) in enumerate(work):
                title = primary["title"] or str(primary["id"])

                pace = Pace()

                def progress(share: float, what: str, i=i, title=title, pace=pace) -> None:
                    share = min(1.0, share)
                    detail = f"{title} · {what}, {round(share * 100)}%"
                    if what == "hearing":
                        left = pace.left(share)
                        if left is not None:
                            detail += f", {left_text(left)}"
                    else:
                        pace.reset()   # loading the model, or matching: not hearing
                    self.status.set(done=i, current=round(share, 3), detail=detail)
                if not self._start_hearing(primary["id"], respect_claims=one is None):
                    log.info("transcripts: %s is being heard on another computer; skipped", primary["id"])
                    continue
                self.tell("job_claimed", primary["id"], {"by": "server", "until": None}, "Being heard by the server")
                timed = None
                try:
                    timed = self.time(primary, members, should_yield, progress)
                    done["timed"] += 1
                    self.db.set_setting("transcripts_problem", "")
                except (Yielded, ModelProblem):
                    raise
                except SoundChanged:
                    log.info("the sound of %s changed while it was heard; it's heard again next time", primary["id"])
                except Exception as e:
                    log.warning("timing the transcript of %s failed: %s", primary["id"], e)
                    self.record(primary, {"error": str(e)[:300], "at": _now(), "model": self.model(),
                                          "threads": self.threads()})
                    self.db.update("transcripts", "item_id", primary["id"], {
                        "timing": {"error": str(e)[:300], "at": _now()}, "updated_at": _now()})
                finally:
                    self.hearing = None
                    if timed is not None:
                        self.todo_done(primary["id"])
                        self.tell("job_timed", primary["id"], {"model": timed.get("model"), "source": "server",
                                                               "replaced": True}, "Heard by the server")
                        self.tell("transcript_changed", primary["id"],
                                  {"why": "timed", "aligned": not timed.get("error")}, "Transcript timed")
                    else:
                        self.tell("job_released", primary["id"], {"by": "server"}, "The server stopped hearing it")
                    self.announce_waiting()
        return done

    # for the API
    def shift(self, item_id: int) -> float:
        """How many seconds later this episode's lines are shown, set by hand on its admin page (0.14.11)."""
        row = self.db.one("SELECT seconds FROM transcript_shift WHERE item_id=?", (item_id,))
        return float(row["seconds"]) if row else 0.0

    def set_shift(self, item_id: int, seconds: float) -> float:
        seconds = round(max(-SHIFT_MAX, min(SHIFT_MAX, float(seconds))), 2)
        before = self.shift(item_id)
        if seconds == 0:
            self.db.x("DELETE FROM transcript_shift WHERE item_id=?", (item_id,))
        else:
            self.db.upsert("transcript_shift", "item_id", {"item_id": item_id, "seconds": seconds, "at": _now()})
        if seconds != before:
            self.tell("transcript_changed", item_id, {"why": "shift", "shift": seconds}, "Transcript moved")
        return seconds

    def lines_for(self, item_id: int, timeline: str | None, offset: float, plus: float = 0.0) -> dict | None:
        """The lines, with times moved to the timeline asked for (audio = video + offset, as sync says), then by
        plus seconds (to a YouTube upload's own timeline, say: see youtube_upload_shift), and by the episode's own
        shift, set by hand on its admin page."""
        stored = self._load(self.lines_file(item_id))
        if not stored:
            return None
        by_hand = self.shift(item_id)
        shift = plus + by_hand
        if stored.get("aligned") and timeline and stored.get("timeline") and timeline != stored["timeline"]:
            shift += -offset if stored["timeline"] == "audio" else offset
        lines = []
        for l in stored["lines"]:
            s, e = l.get("start"), l.get("end")
            parts = None
            if s is not None and stored.get("aligned"):
                s, e = round(max(0.0, s + shift), 2), round(max(0.0, (e if e is not None else s) + shift), 2)
                if l.get("parts"):   # (contract v0.42) moved the same way; the first keeps the line's start
                    parts = [{"start": round(max(0.0, p["start"] + shift), 2),
                              "end": round(max(0.0, p["end"] + shift), 2), "from": p["from"]} for p in l["parts"]]
                    parts[0]["start"], parts[-1]["end"] = s, e
            else:
                s = e = None
            line = {"start": s, "end": e, "speaker": l.get("speaker"), "text": l.get("text")}
            if parts:
                line["parts"] = parts
            lines.append(line)
        return {"aligned": bool(stored.get("aligned")), "lines": lines, "document": (stored.get("document") or {}).get("path"),
                "shift": by_hand}

    def summary(self) -> dict:
        rows = self.db.q("SELECT * FROM transcripts")
        timed = [r for r in rows if (r["timing"] or {}).get("at") and (r["timing"] or {}).get("took") is not None]
        last = max(timed, key=lambda r: r["timing"]["at"], default=None)
        return {"count": len(rows), "aligned": sum(1 for r in rows if r["aligned"]),
                "problem": self.db.setting("transcripts_problem") or None,
                "failed": sum(1 for r in rows if (r["timing"] or {}).get("error")),
                "last": dict(last["timing"], item_id=last["item_id"]) if last else None}


def compare_lines(a: list[dict], b: list[dict]) -> dict:
    """How far apart two timings of the same lines put them: of the lines both placed, how many seconds their
    starts differ (the median, and nine in ten within), and how many each placed that the other didn't."""
    diffs, only_a, only_b = [], 0, 0
    for x, y in zip(a, b):
        sx, sy = x.get("start"), y.get("start")
        if sx is not None and sy is not None:
            diffs.append(abs(sx - sy))
        elif sx is not None:
            only_a += 1
        elif sy is not None:
            only_b += 1
    diffs.sort()

    def at(q):
        return round(diffs[min(len(diffs) - 1, int(q * len(diffs)))], 2) if diffs else None
    return {"both": len(diffs), "median": at(0.5), "p90": at(0.9),
            "within_1s": round(sum(1 for d in diffs if d <= 1.0) / len(diffs), 3) if diffs else None,
            "only_this": only_a, "only_other": only_b}


def youtube_upload_shift(post_id: int, members: list[dict]) -> float | None:
    """For the YouTube post of an episode whose archived video is kept: how much later the same moment is in it than
    in the archived video, as measured through TubeArchivist's copy (handover.youtube_shift), or None when that isn't
    known (yet). Its transcript lines are then the archived video's moved by this much (0.14.8, contract v0.27)."""
    for m in members:
        h = m.get("handover") or {}
        if h.get("youtube_post") == post_id and h.get("status") != "done" and h.get("yt_shift_checked") \
                and h.get("yt_shift") is not None:
            return float(h["yt_shift"])
    return None


def handed_over_shift(timing: dict | None, members: list[dict], video: dict | None) -> float:
    """Lines heard from an archived video that has since been handed over to TubeArchivist are in that video's
    timeline; the YouTube video now in its place is later by the gap the hand-over measured. 0 otherwise. Until
    the episode is heard again from the YouTube video (its sound changed, so it's timed again)."""
    sound_post = (timing or {}).get("sound_post")
    if not sound_post or (timing or {}).get("timeline") != "video" or (video and video.get("post_id") == sound_post):
        return 0.0
    for m in members:
        h = m.get("handover") or {}
        if m["id"] == sound_post and h.get("status") == "done" and h.get("shift_checked"):
            return float(h.get("shift") or 0.0)
    return 0.0


def record_figures(timing: dict | None) -> dict:
    """A try's figures as the records page shows them: what came of it, how fast it heard (the episode's length over
    the time hearing took), and the share of lines placed."""
    tm = dict(timing or {})
    took, duration, placed, unplaced = tm.get("took"), tm.get("duration"), tm.get("placed"), tm.get("unplaced")
    if not tm.get("at"):
        result = "waiting"
    elif tm.get("error"):
        result = "mismatch" if tm.get("found") is not None else "error"
    else:
        result = "timed"
    lines = (placed or 0) + (unplaced or 0)
    used = tm.get("threads_used") or ([tm["threads"]] if tm.get("threads") else [])
    text = (", ".join(str(n) for n in used) + (" thread" if used == [1] else " threads")) if used else ""
    if tm.get("device") and str(tm["device"]).startswith("cuda"):
        text = "GPU" + (f", batches of {tm['batch']}" if tm.get("batch") else "")
    elif tm.get("workers") and tm["workers"] > 1 and used:
        text = f"{tm['workers']} × {used[-1]} threads"
    return dict(tm, result=result, speed=round(duration / took, 2) if took and duration else None,
                placed_share=(placed / lines) if placed is not None and lines else None,
                threads_text=text, where="PC" if tm.get("source") == "pc" else "server")


# Lines placed as a colour, for the admin pages (asked for by the user on 2026-11-23): deep purple at 40% and under,
# through the plasma colour map's magenta, pink and orange, to the archive's own yellow at 95% and over
PLACED_STOPS = ("#6a00a8", "#8f0da4", "#b12a90", "#cc4778", "#e16462", "#f2844b", "#fca636", "#fcce25", "#f4e434")
PLACED_LOW, PLACED_HIGH = 0.40, 0.95
_INK = (0x1B, 0x08, 0x33)   # --accent-ink


def _rgb(hex_colour: str) -> tuple[int, int, int]:
    h = hex_colour.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _luminance(rgb) -> float:
    def lin(c):
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a, b) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def placed_colour(share: float) -> tuple[str, str]:
    """(background, text) for a share of lines placed: the background along PLACED_STOPS, the text in white or the
    archive's dark ink, whichever stands out more on it."""
    t = min(1.0, max(0.0, (float(share) - PLACED_LOW) / (PLACED_HIGH - PLACED_LOW)))
    pos = t * (len(PLACED_STOPS) - 1)
    i = min(int(pos), len(PLACED_STOPS) - 2)
    a, b = _rgb(PLACED_STOPS[i]), _rgb(PLACED_STOPS[i + 1])
    rgb = tuple(round(x + (y - x) * (pos - i)) for x, y in zip(a, b))
    text = "#1b0833" if _contrast(rgb, _INK) >= _contrast(rgb, (255, 255, 255)) else "#ffffff"
    return "#%02x%02x%02x" % rgb, text


def _same_file(sound: dict) -> bool:
    """Whether the sound being heard is still there as it was when hearing began. TubeArchivist's copy is copied
    out before hearing, and a check never changes it."""
    if sound.get("tubearchivist"):
        return True
    try:
        return os.stat(sound["path"]).st_size == sound["size"]
    except OSError:
        return False


def _now() -> str:
    from .db import now
    return now()


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
