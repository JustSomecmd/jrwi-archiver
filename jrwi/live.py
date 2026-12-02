"""What the archiver tells the media coordinator and the apps as it happens (contract v0.34).

Three things live here, shared by the threads that make changes and the web app's stream (GET /api/stream):

- A counter raised whenever an event is recorded, so a stream knows to look in the events table.
- Messages that aren't kept as events, as they come too often: progress saves and the status of a check. A stream
  sends them as they come, without an id, as they can't be asked for again.
- The files the archiver changed in Jellyfin's folder, gathered while a check (or a hand-over) runs and recorded as
  one files_changed event at the end, for the coordinator to pass to Jellyfin's POST /Library/Media/Updated.
"""
from __future__ import annotations

import threading
from collections import deque

_lock = threading.Lock()
_events_gen = 0          # raised with every event recorded
_seq = 0                 # the number of the last message that isn't an event
_messages: deque = deque(maxlen=500)   # (seq, type, data)
_streams = 0

MAX_STREAMS = 16


def events_changed() -> None:
    global _events_gen
    with _lock:
        _events_gen += 1


def events_gen() -> int:
    return _events_gen


def publish(type_: str, data: dict) -> None:
    """A message for the streams that isn't kept: a progress save, or the status of a check."""
    global _seq
    with _lock:
        _seq += 1
        _messages.append((_seq, type_, data))


def last_seq() -> int:
    return _seq


def messages_after(seq: int) -> list[tuple[int, str, dict]]:
    with _lock:
        return [m for m in _messages if m[0] > seq]


def open_stream() -> bool:
    """Room for one more stream (at most MAX_STREAMS at once, as each holds a connection)."""
    global _streams
    with _lock:
        if _streams >= MAX_STREAMS:
            return False
        _streams += 1
        return True


def close_stream() -> None:
    global _streams
    with _lock:
        _streams = max(0, _streams - 1)


# ---------------------------------------------------------------- files changed in Jellyfin's folder

_changes: dict[str, str] = {}   # path relative to Jellyfin's folder -> created, modified or deleted
MAX_PATHS = 500                 # past this, the event says the whole folder changed


def file_changed(rel: str, change: str) -> None:
    """Note a file the archiver created, changed or deleted in Jellyfin's folder (rel: relative to that folder)."""
    with _lock:
        before = _changes.get(rel)
        if before == "created" and change == "modified":
            return   # still new to Jellyfin
        if before == "deleted" and change == "created":
            change = "modified"   # moved away and back: the same path, changed
        if before == "created" and change == "deleted":
            _changes.pop(rel, None)   # never seen by Jellyfin
            return
        _changes[rel] = change


def flush_files(db) -> int | None:
    """Record what changed in Jellyfin's folder since the last flush as one files_changed event. Returns its id, or
    None when nothing changed."""
    with _lock:
        if not _changes:
            return None
        items = sorted(_changes.items())
        _changes.clear()
    if len(items) > MAX_PATHS:
        data = {"all": True, "paths": [], "count": len(items)}
    else:
        data = {"all": False, "paths": [{"path": p, "change": c} for p, c in items], "count": len(items)}
    n = len(items)
    return db.event("files_changed", f"{n} file{'s' if n != 1 else ''} changed in Jellyfin's folder", data=data)
