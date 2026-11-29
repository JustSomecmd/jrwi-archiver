"""Dates on the feed's cards (0.14.13): a post the site shows only by its time of day ("4:00 AM") gets the day it was
downloaded, marked as guessed, and the site's own date takes its place once the site shows one."""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone

import pytest
from bs4 import BeautifulSoup

# Imported in each test: jrwi.config reads JRWI_SITE when it's first imported, which test_e2e sets for its mock site
def parser():
    from jrwi.site import parse
    return parse


@pytest.fixture(autouse=True)
def amsterdam():
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Amsterdam"
    time.tzset()
    yield
    if old is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old
    time.tzset()


# 09:10 in Amsterdam on Sunday 29 November 2026, when the user saw "4:00 AM"
NOW = datetime(2026, 11, 29, 8, 10, tzinfo=timezone.utc)


def card(date: str) -> BeautifulSoup:
    return BeautifulSoup(f'<turbo-frame id="post_5"><a class="post__meta" href="/x">{date}</a>'
                         '<div class="post__body">Live on Dec 3, 2026 at 7:00 PM, 2:15 long</div></turbo-frame>',
                         "html.parser").find("turbo-frame")


@pytest.mark.parametrize("shown, day", [
    ("4:00 AM", "2026-11-29"), ("4:00 am", "2026-11-29"), ("12:15 AM", "2026-11-29"),
    ("9:50 AM", "2026-11-29"),    # 40 minutes ahead of the clock: still today
    ("11:30 PM", "2026-11-28"),   # hasn't come yet today, so yesterday's
    ("16:00", "2026-11-28"), ("08:30", "2026-11-29"),
])
def test_a_time_of_day_is_that_days(shown, day):
    P = parser()
    assert P.day_of_clock(shown, NOW) == day
    assert P.parse_date(card(shown), NOW) == (day, shown, True)


def test_what_isnt_a_time_of_day():
    P = parser()
    for shown in ("13:75", "2:15:30", "0:30 AM", "Riptide #136"):
        assert P.day_of_clock(shown, NOW) is None


def test_the_sites_date_is_read_not_guessed_and_the_text_isnt_used_for_the_date_line():
    P = parser()
    assert P.parse_date(card("Nov 28, 2026"), NOW) == ("2026-11-28", "Nov 28, 2026", False)
    assert P.parse_date(card("5 hours ago"), NOW) == ("2026-11-29", "5 hours ago", True)
    assert P.parse_date(card("Yesterday"), NOW) == ("2026-11-28", "Yesterday", True)
    # A date line it can't read falls back to the card's text, as a guess
    assert P.parse_date(card("whenever"), NOW) == ("2026-12-03", "Dec 3, 2026", True)
    c = P.parse_card(card("4:00 AM"), "https://example.com/supporters", NOW)
    assert (c["published"], c["date_text"], c["date_guessed"]) == ("2026-11-29", "4:00 AM", True)
