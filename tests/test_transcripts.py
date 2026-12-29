"""Timed transcripts: reading them by font, and placing their lines from words heard with mistakes."""

import random
import tempfile
from pathlib import Path

from jrwi.transcripts import find, match, read_pdf, tokens

from transcript_pdf import write, write_early

TURNS = [
    ("Zach", "There's something wrong with this town and no one seems to notice. The people walk around smiling, "
             "but their faces are wrong. We are outnumbered by what lives in the dark."),
    ("Charlie", "What?"),
    ("Nate", "What the fuck?"),
    (None, "[laughter]"),
    ("Condi", "Okay."),
    ("Zach", "Lui, you lay in a cocoon, hiding from the cold around you. [sighs] Your breathing is heavy."),
    (None, "[all the players] Whoa!"),
    ("Mrs. Duponte", "Lui, you know you have to get up. It is time to go. It was time to go 20 minutes ago."),
]


def test_a_transcript_is_read_by_its_bold_names():
    pdf = Path(tempfile.mkdtemp()) / "t.pdf"
    write(pdf, TURNS * 30)   # several pages, so turns go over page breaks
    lines = read_pdf(pdf)
    # The standard font of this test file gives ’ for ', which matching treats the same
    assert [(l["speaker"], l["text"].replace("’", "'")) for l in lines[:8]] == TURNS
    assert len(lines) == len(TURNS) * 30


EARLY = [
    ("Grizzly", "[multiple voices layered] Ayooo! It's ya boy Grizzly! I control the whole show."),
    (None, "[Schmove by Shady Cicada plays]"),
    ("Condi", "I sure am, pal."),
    ("Charlie", "Yar har har!"),
    ("Condi", "Yar har har!"),
    ("Grizzly", "The air is fresh but salty, and the sky is painted with the orange and purple colours of sunset, "
                "as a large rosewood ship glides across these pink tinted waters."),
    (None, "(Laughter)"),
    ("Captain Rose", "(laughs) Welcome aboard the Midnight Rose."),
]


def test_an_early_transcript_is_read_by_name_and_colon():
    """The early layout (asked for on 2026-11-23): a bold title over a cast list, then "Name : what they said",
    sometimes two turns with no gap between. The bold title mustn't be taken for a speaker of everything below it."""
    pdf = Path(tempfile.mkdtemp()) / "early.pdf"
    head = ["Dungeon Master & NPCS: Grizzly", "Arlin James: Bizly", "Finn Tidestrider: Slimecicle (Charlie)",
            "Prologue - The Hole in the Sea"]
    turns = EARLY * 20
    write_early(pdf, "Just Roll With It: Riptide", head, turns,
                joined={k for k in range(len(turns)) if k % len(EARLY) in (4, 5)})
    lines = read_pdf(pdf)
    assert [(l["speaker"], l["text"]) for l in lines[:5]] == [(None, "Just Roll With It: Riptide")] + \
        [(None, h) for h in head]
    assert [(l["speaker"], l["text"].replace("’", "'")) for l in lines[5:5 + len(EARLY)]] == EARLY
    assert len(lines) == 5 + len(turns)
    assert tokens("(laughs) Welcome aboard. (Laughter)") == ["welcome", "aboard"]


def test_a_transcript_is_found_by_its_name():
    root = Path(tempfile.mkdtemp())
    (root / "google-docs").mkdir()
    (root / "google-docs" / "Episode transcription here. [1RkmhusZ].pdf").write_bytes(b"%PDF-1.4")
    (root / "google-docs" / "Character sheet [abc].pdf").write_bytes(b"%PDF-1.4")
    video = {"id": 300, "media": {"video": {"path": "x.mp4"}},
             "documents": [{"name": "Character sheet [abc].pdf", "url": "google-docs/Character sheet [abc].pdf"}]}
    audio = {"id": 298, "media": {"audio": {"path": "x.m4a"}},
             "documents": [{"name": "Episode transcription here. [1RkmhusZ].pdf",
                            "url": "google-docs/Episode transcription here. [1RkmhusZ].pdf"}]}
    found = find([video, audio], root)
    assert found["post_id"] == 298 and found["path"].endswith("[1RkmhusZ].pdf")
    assert find([video], root) is None


def heard_from(lines, misheard: float, seed: int = 3):
    """What a recogniser might hear: the transcript's words at a speaking pace, with some lost or wrong."""
    rnd = random.Random(seed)
    truth, words, t = [], [], 5.0
    for l in lines:
        t += rnd.uniform(0.3, 1.2)
        truth.append(t)
        for w in tokens(l["text"]):
            d = rnd.uniform(0.2, 0.4)
            r = rnd.random()
            if r >= misheard:
                words.append([round(t, 2), round(t + d, 2), w])
            elif r < misheard / 3:
                words.append([round(t, 2), round(t + d, 2), "mumble"])
            t += d
    return truth, words


def varied_lines(n: int, seed: int = 5) -> list[dict]:
    """Lines of made-up speech: short replies and long narration, words repeating as speech does."""
    rnd = random.Random(seed)
    common = "okay yeah what the a to and I you it is that no so oh".split()
    vocab = common * 6 + [f"word{k}" for k in range(900)]
    out = []
    for _ in range(n):
        size = rnd.choice([1, 1, 2, 3, 5, 8, 12, 20, 40])
        out.append({"speaker": rnd.choice(["Zach", "Charlie", "Nate", "Condi"]),
                    "text": " ".join(rnd.choice(vocab) for _ in range(size)).capitalize() + "."})
        if rnd.random() < 0.04:
            out.append({"speaker": None, "text": "[laughter]"})
    return out


def test_lines_are_placed_from_words_heard_with_mistakes():
    lines = varied_lines(1500)
    truth, words = heard_from(lines, 0.3)
    result = match(lines, words)
    assert result["found"] > 0.5
    errors = sorted(abs(l["start"] - truth[i]) for i, l in enumerate(result["lines"])
                    if l["start"] is not None and tokens(l["text"]))
    assert errors[len(errors) // 2] < 0.5 and errors[int(len(errors) * 0.9)] < 2.5
    starts = [l["start"] for l in result["lines"] if l["start"] is not None]
    assert starts == sorted(starts)
    # A note isn't spoken; it goes right after the line before it
    k = next(i for i, l in enumerate(result["lines"]) if l["speaker"] is None and l["start"] is not None)
    assert result["lines"][k]["start"] >= result["lines"][k - 1]["start"]


def test_another_episodes_transcript_doesnt_match():
    lines = varied_lines(800, seed=1)
    _, words = heard_from(varied_lines(800, seed=2), 0.2)
    assert match(lines, words)["found"] < 0.3


def test_a_line_by_a_long_gap_with_nothing_heard_gets_no_time():
    lines = [{"speaker": "A", "text": "one two three four five"}, {"speaker": "B", "text": "Okay."},
             {"speaker": "A", "text": "six seven eight nine ten"}]
    words = [[1.0, 1.2, "one"], [1.2, 1.4, "two"], [1.4, 1.6, "three"], [1.6, 1.8, "four"], [1.8, 2.0, "five"],
             [300.0, 300.2, "six"], [300.2, 300.4, "seven"], [300.4, 300.6, "eight"]]
    out = match(lines, words)["lines"]
    assert out[0]["start"] == 1.0 and out[2]["start"] == 300.0 and out[1]["start"] is None


def test_time_left_while_hearing():
    from jrwi.transcripts import Pace, left_text
    pace = Pace()
    assert pace.left(0.10, now=0) is None            # where it starts from (carried on from a saved piece)
    assert pace.left(0.12, now=30) is None           # too soon to tell
    assert pace.left(0.20, now=120) == 120 * 0.80 / 0.10   # 10% in 2 minutes: 80% more takes 16
    pace.reset()
    assert pace.left(0.5, now=500) is None
    assert [left_text(s) for s in (20, 95, 16 * 60, 3600, 3600 + 25 * 60)] == [
        "under a minute left", "about 2 min left", "about 16 min left", "about 1 h left", "about 1 h 25 min left"]


def test_hearings_with_hotwords_dont_count_as_heard():
    """Until 0.14.7 the speakers' names were given as hotwords, which the models wrote out in loops in place of what
    was said. Those hearings don't count, so the PC program's run --all hears those episodes once more."""
    from jrwi.transcripts import Transcripts
    t = Transcripts.__new__(Transcripts)
    runs = [{"model": "large-v3-turbo", "found": 0.33, "sound_size": 5},
            {"model": "medium.en", "found": 0.5, "sound_size": 5, "no_hotwords": True},
            {"model": "small.en", "found": 0.6, "sound_size": 4, "no_hotwords": True}]
    assert t.heard_with(1, {"size": 5}, runs) == ["medium.en"]


def test_tubearchivists_copy_is_the_same_sound_after_a_tag_rewrite():
    """TubeArchivist writes tags into a video's file again when it refreshes it ("Embed metadata"), which changes the
    file's size and not its sound (0.14.17): a try from the same YouTube video of the same length still counts."""
    from jrwi.transcripts import Transcripts
    t = Transcripts.__new__(Transcripts)
    sound = {"size": 1755200000, "tubearchivist": "Auw_wDtisck", "post_id": 147333, "duration": 11887.0,
             "timeline": "video", "handed_at": None}
    old = {"model": "large-v3-turbo", "found": 0.91, "no_hotwords": True, "sound_size": 1755115147,
           "timeline": "video", "sound_post": 147333, "duration": 11887.4, "at": "2026-11-23T17:47:10+00:00"}
    assert t.same_sound(old, sound) and t.heard_with(1, sound, [old]) == ["large-v3-turbo"]
    assert t.same_sound(dict(old, sound_youtube_id="Auw_wDtisck"), sound)
    # Another video, another length, another post, or a try from before the archived video was handed over: no
    assert not t.same_sound(dict(old, sound_youtube_id="other"), sound)
    assert not t.same_sound(dict(old, duration=11850.0), sound)
    assert not t.same_sound(dict(old, sound_post=147300), sound)
    assert not t.same_sound(old, dict(sound, handed_at="2026-11-24T10:00:00+00:00"))
    assert t.same_sound(old, dict(sound, handed_at="2026-11-20T10:00:00+00:00"))
    # A file in the archive is told by its size alone, as before
    archived = {"size": 9, "post_id": 147333, "duration": 11887.0, "timeline": "audio"}
    assert not t.same_sound(dict(old, timeline="audio"), archived)
    assert t.same_sound(dict(old, sound_size=9), archived)


def test_a_word_after_a_pause_starts_where_it_likely_begins():
    """The model stretches the first word after a pause back into the silence before it, so lines began early
    (0.14.11): such a word starts at its end less the usual length, in this episode's running speech, of words with
    as many letters, moved by half a second at most, and words not heard at a line's start take the episode's own
    pace rather than a fixed 0.3 s."""
    from jrwi.transcripts import settle
    vocab = ["the", "town", "is", "quiet", "and", "we", "walk", "home", "slowly", "tonight"]
    running = [vocab[k % len(vocab)] for k in range(400)]
    words, t = [], 0.0
    for w in running:   # running speech: a word every 0.2 s
        words.append([round(t, 2), round(t + 0.2, 2), w])
        t += 0.2
    b = t + 1.0          # after a 1 s pause "hello" begins, but is heard 0.45 s early
    words += [[b - 0.45, b + 0.2, "hello"], [b + 0.2, b + 0.4, "there"], [b + 0.4, b + 0.6, "friend"]]
    c = b + 3.0          # after another pause, "wait" is stretched 3 s: moved half a second at most
    words += [[c, c + 3.2, "wait"], [c + 3.2, c + 3.4, "for"], [c + 3.4, c + 3.6, "me"]]
    d = c + 3.6          # straight on: "okay see you", its two first words not heard at all
    words += [[d, d + 0.2, "okay"], [d + 0.2, d + 0.4, "see"], [d + 0.4, d + 0.6, "you"]]
    settled, pace = settle(words)
    assert abs(pace - 0.2) < 0.01
    assert abs(settled[400][0] - b) < 0.01 and settled[400][1] == words[400][1]   # ends stay
    assert abs(settled[403][0] - (c + 0.5)) < 0.01
    assert settled[:400] == [list(w) for w in words[:400]]   # running speech isn't touched
    lines = [{"speaker": "A", "text": " ".join(running)}, {"speaker": "B", "text": "Hello there friend."},
             {"speaker": "C", "text": "Wait for me!"}, {"speaker": "D", "text": "Really truly okay, see you."}]
    out = match(lines, words)["lines"]
    assert abs(out[1]["start"] - b) < 0.02, out[1]
    assert abs(out[2]["start"] - (c + 0.5)) < 0.02, out[2]
    assert abs(out[3]["start"] - (d - 2 * 0.2)) < 0.02, out[3]   # two words before it, at the episode's pace


def test_a_long_turn_is_cut_at_its_sentences():
    """Contract v0.42 (the Tubedroid chat's suggestion 16): parts of a long turn, at its sentences and paragraphs,
    with short sentences joined to the next and abbreviations, initials, notes and numbers left alone."""
    from jrwi.transcripts import cut, utf16
    text = ("Okay. Yeah. No, no. Mr. Anderson walks in with J. Smith at 3.5 past. [laughs] He sits. "
            "The room goes quiet (beat) and everyone looks over.\nThen the door opens again behind you all.")
    starts = cut(text)
    pieces = [text[a:b] for a, b in zip(starts, starts[1:] + [len(text)])]
    assert pieces == ["Okay. Yeah. No, no. ", "Mr. Anderson walks in with J. Smith at 3.5 past. ",
                      "[laughs] He sits. The room goes quiet (beat) and everyone looks over.\n",
                      "Then the door opens again behind you all."]
    assert cut("Okay. Yeah. No, no. Sure.") == []          # short turns aren't cut
    # A long run without a full stop is cut near its middle at a comma, or else before an "and"
    run = " ".join(f"w{k}," if k == 30 else f"w{k}" for k in range(60)) + "."
    assert [len(tokens(p)) for p in (run[:cut(run)[1]], run[cut(run)[1]:])] == [31, 29]
    run = " ".join("and" if k == 25 else f"w{k}" for k in range(50)) + "."
    assert len(tokens(run[:cut(run)[1]])) == 25
    # Indexes in UTF-16 units, as apps count: an emoji is two
    assert utf16("a😀b", 2) == 3


def test_a_long_turns_parts_get_times_from_the_words_heard():
    lines = [{"speaker": "A", "text": "one two three four five. six seven eight nine ten. eleven twelve thirteen "
                                      "fourteen fifteen."},
             {"speaker": "B", "text": "Short one here."}]
    names = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split()
    words = [[10.0 + k + (5 if k >= 5 else 0) + (5 if k >= 10 else 0)] * 2 for k in range(len(names))]
    words = [[s, s + 0.4, n] for (s, _), n in zip(words, names)]
    words += [[50.0, 50.3, "short"], [50.3, 50.6, "one"], [50.6, 50.9, "here"]]
    out = match(lines, words)["lines"]
    parts = out[0]["parts"]
    text = lines[0]["text"]
    assert [p["from"] for p in parts] == [0, text.index("six"), text.index("eleven")]
    assert [p["start"] for p in parts] == [10.0, 20.0, 30.0] and parts[-1]["end"] == out[0]["end"]
    assert parts[0]["end"] <= parts[1]["start"] and "parts" not in out[1]
    # A part none of whose words were heard joins the one before it
    words = [w for w in words if w[2] not in ("six", "seven", "eight", "nine", "ten")]
    parts = match(lines, words)["lines"][0]["parts"]
    assert [p["from"] for p in parts] == [0, text.index("eleven")]


def test_times_left_before_the_names_are_not_part_of_them():
    """0.26.1: some transcripts kept the transcribing tool's times before each name ("[00:01:09.300] - Bizly"),
    and a time alone heads a line nobody says ("(Laughter)")."""
    from jrwi.transcripts import read_paragraphs
    para = lambda text, bold: {"text": text, "bold": bold, "lines": [text]}
    lines = read_paragraphs([para("[00:00:00.000] - Bizly", True), para("On our last episode of Wonderlust.", False),
                             para("[00:00:42.450]", True), para("(Laughter)", False),
                             para("[00:01:38.930] - Professor Cross", True), para("Does he look familiar?", False),
                             para("[01:00:05.720] - Bizly", True), para("I found Runt!", False),
                             para("Zach", True), para("A name with no time.", False)])
    assert [(l["speaker"], l["text"]) for l in lines] == [
        ("Bizly", "On our last episode of Wonderlust."), (None, "(Laughter)"),
        ("Professor Cross", "Does he look familiar?"), ("Bizly", "I found Runt!"), ("Zach", "A name with no time.")]
    # The same in plain text, and in the "Name: what they said" layout
    lines = read_paragraphs([para("00:01:09 - Milo", False), para("Hi there.", False)])
    assert [(l["speaker"], l["text"]) for l in lines] == [("Milo", "Hi there.")]
    lines = read_paragraphs([para(f"[00:0{k}:00] Milo: Line {k}.", False) for k in range(5)])
    assert {l["speaker"] for l in lines} == {"Milo"} and lines[0]["text"] == "Line 0."
