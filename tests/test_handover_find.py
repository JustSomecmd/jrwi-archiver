"""Finding an episode's YouTube version in TubeArchivist when the site hasn't posted one (0.14.14): how titles are
matched, and how a channel's videos are listed. Imports are inside the tests, as jrwi.config reads JRWI_SITE when
it's first imported, which test_e2e sets for its mock site."""

from __future__ import annotations


def video(yid, title, duration):
    return {"youtube_id": yid, "title": title, "duration": duration, "size": None, "channel_id": "UCjrwi"}


def test_matching_by_title_or_by_show_number_name_and_length():
    from jrwi.handover import _match
    post = {"title": "Through the Fire | Riptide #136", "episode": 136}
    names = ["riptide"]
    # The same title, as the site's own YouTube posts have: a numbered episode needs no length to agree
    hit = _match(post, 11695.0, [video("a", "Something Else | Riptide #135", 11000.0),
                                 video("b", "Through the Fire | Riptide #136", 11702.0)], names)
    assert hit[0]["youtube_id"] == "b" and hit[1] == "the same title and length"
    assert _match(post, 11695.0, [video("b", "Through the Fire | Riptide #136", 9000.0)], names)[1] == "the same title"
    # Retitled on YouTube: the same show, number and name, and the same length within 10 seconds
    retitled = video("c", "Riptide #136: Through the Fire (D&D Actual Play)", 11700.0)
    assert _match(post, 11695.0, [retitled], names)[1] == "the same show, number, name and length"
    assert _match(post, 11695.0, [{**retitled, "duration": 11800.0}], names) is None
    assert _match(post, 11695.0, [video("d", "Riptide #137: Through the Fire", 11695.0)], names) is None
    assert _match({**post, "show_id": None}, 11695.0, [retitled], []) is None
    # A title without a number needs the lengths to agree too
    q_and_a = {"title": "Live Q&A", "episode": None}
    assert _match(q_and_a, 3600.0, [video("e", "Live Q&A", 1200.0)], names) is None
    assert _match(q_and_a, 3600.0, [video("e", "Live Q&A", 3605.0)], names)[0]["youtube_id"] == "e"


def test_listing_a_channel_reads_it_whole_once_then_only_whats_new(tmp_path):
    from jrwi import handover
    from jrwi.db import Db
    db = Db(tmp_path / "jrwi.db")
    pages = {1: [{"youtube_id": f"v{i}", "title": f"Video {i}", "player": {"duration": 60}} for i in range(25)],
             2: [{"youtube_id": f"v{i}", "title": f"Video {i}", "player": {"duration": 60}} for i in range(25, 40)]}
    asked = []

    class TA:
        def channel_videos(self, channel, page):
            asked.append(page)
            return pages.get(page, []), page < max(pages)

    assert handover.list_channels(db, TA(), ["UCjrwi"]) == 40 and asked == [1, 2]
    assert db.setting("ta_listing") == {"UCjrwi": {"complete": True, "page": 1}}
    # Caught up: one page, and only as far as something new
    asked.clear()
    assert handover.list_channels(db, TA(), ["UCjrwi"]) == 0 and asked == [1]
    pages[1] = [{"youtube_id": "new1", "title": "New", "player": {"duration": 61}}] + pages[1][:24]
    asked.clear()
    assert handover.list_channels(db, TA(), ["UCjrwi"]) == 1 and asked == [1, 2]
    row = db.one("SELECT * FROM ta_videos WHERE youtube_id='new1'")
    assert row["channel_id"] == "UCjrwi" and row["duration"] == 61.0
