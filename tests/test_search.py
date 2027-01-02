"""Searching transcripts and comments (0.27.0, contract v0.44)."""
import json

from jrwi import search
from jrwi.db import Db


def test_what_is_typed():
    t = search.parse('Lighthouse "the old keeper" Cafe')
    assert [x["words"] for x in t] == [["lighthouse"], ["the", "old", "keeper"], ["cafe"]]
    assert [x["prefix"] for x in t] == [False, False, True]
    assert not search.parse("lighthouse ")[-1]["prefix"]
    assert search.fts_query(t) == '"lighthouse" "the old keeper" "cafe"*'
    assert search.parse('"') == [] and search.parse("") == []
    # Capitals and accents don't matter, and marks come in UTF-16 units
    spans, n = search.find("Café at the LIGHTHOUSE 😀 lighthouses", search.parse("cafe lighthouse"))
    assert n == 2 and len(spans) == 3
    text, marks, _ = search.snippet("😀 Café", search.find("😀 Café", search.parse("cafe "))[0])
    assert marks == [[3, 7]] and search.char_marks(text, marks) == [[2, 6]]


def test_the_index_is_filled_and_searched(tmp_path):
    db = Db(tmp_path / "t.db")
    assert search.available()
    db.x("INSERT INTO comments (id, post_id, body_text) VALUES ('1:1', 1, 'The lighthouse keeper waved')")
    db.x("INSERT INTO comments (id, post_id, body_text) VALUES ('1:2', 1, 'A keeper of secrets')")

    class Tx:   # a transcripts store with one episode read
        def lines_file(self, item_id):
            return tmp_path / f"{item_id}.json"

        def _load(self, path):
            return json.loads(path.read_text()) if path.exists() else None
    (tmp_path / "7.json").write_text(json.dumps({"lines": [{"text": "Hello there."},
                                                           {"text": "The keeper never comes down from the lighthouse."}]}))
    db.x("INSERT INTO transcripts (item_id, lines) VALUES (7, 2)")
    done = search.build(db, Tx())
    assert done == {"transcripts": 1, "comments": 2}
    assert search.build(db, Tx()) == {"transcripts": 0, "comments": 0}   # nothing twice
    rows, near = search.line_rows(db, search.parse("lighthouse keeper "))
    assert [(r["item_id"], r["line"]) for r in rows] == [(7, 1)] and not near
    rows, near = search.comment_rows(db, search.parse("keeper secrets "))
    assert [r["comment_id"] for r in rows] == ["1:2"] and not near
    rows, near = search.comment_rows(db, search.parse("keeper waved lighthouse beacon "))
    assert [r["comment_id"] for r in rows] == ["1:1"] and near
    # A post's comments saved again replace its rows, all at once
    db.x("DELETE FROM comments WHERE post_id = 1")
    search.index_comments(db, 1)
    assert search.comment_rows(db, search.parse("keeper "))[0] == []
    search.drop_lines(db, 7)
    assert search.line_rows(db, search.parse("keeper "))[0] == []


def test_the_words_as_typed_come_first(tmp_path):
    """0.27.1: a line with the words as typed, then one with them close together, before long turns that only
    have the same words somewhere in them."""
    db = Db(tmp_path / "t.db")
    filler = " ".join(f"w{k}" for k in range(60))
    search.index_lines(db, 1, [{"text": f"You {filler} would"}, {"text": "would you go there"},
                               {"text": "You never would"}, {"text": "You would not."}])
    rows, _ = search.line_rows(db, search.parse("you would "))
    best = sorted(rows, key=lambda r: (r["tier"], r["rank"]))
    assert [r["line"] for r in best] == [3, 2, 1, 0] and [r["tier"] for r in best] == [0, 1, 1, 2]
