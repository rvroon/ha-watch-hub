"""Test when titles were last watched."""

from datetime import timedelta
from xml.etree.ElementTree import Element

import pytest

from custom_components.watch_hub.diagnostics import async_get_config_entry_diagnostics
from custom_components.watch_hub.providers.base import WatchItem
from custom_components.watch_hub.providers.web import time_fields, timestamp
from custom_components.watch_hub.watched import FORGET_AFTER, WatchTimes

from .conftest import episode, movie

NOW = 1_781_524_800  # 2026-06-15 12:00 UTC


@pytest.fixture(autouse=True)
def _now(freezer):
    freezer.move_to("2026-06-15T12:00:00+00:00")


def item(key, progress=10, **kwargs):
    return WatchItem(
        id=key, title=key, type="show", url="https://x", progress=progress, **kwargs
    )


def times(watched, *items, entry_id="e"):
    return [i.last_watched for i in watched.async_update(entry_id, list(items))]


async def test_what_changes_was_watched(hass, freezer):
    watched = WatchTimes(hass)
    # What is there the first time can be from any day
    assert times(watched, item("a"), item("b")) == [None, None]
    freezer.tick(60)
    assert times(watched, item("a", 20), item("b")) == [NOW + 60, None]
    freezer.tick(60)
    assert times(watched, item("a", 20), item("b", episode="S1:E2")) == [
        NOW + 60,
        NOW + 120,
    ]
    freezer.tick(60)
    # Something new was started just now
    assert times(watched, item("c"), item("a", 20)) == [NOW + 180, NOW + 60]


async def test_time_of_the_service_goes_first(hass, freezer):
    watched = WatchTimes(hass)
    assert times(watched, item("a", last_watched=5.0)) == [5]
    freezer.tick(60)
    assert times(watched, item("a", 50, last_watched=7.0)) == [7]


async def test_neighbour_when_nothing_is_known(hass, freezer):
    watched = WatchTimes(hass)
    titles = [item("a"), item("b"), item("c", last_watched=500), item("d")]
    assert times(watched, *titles) == [502, 501, 500, 499]
    freezer.tick(60)
    # The estimates stay when the neighbour is watched again
    titles[2] = item("c", last_watched=900)
    assert times(watched, *titles) == [502, 501, 900, 499]
    # And make way for what is known
    titles[3] = item("d", 50)
    assert times(watched, *titles) == [502, 501, 900, NOW + 60]


async def test_no_estimate_from_a_change(hass, freezer):
    watched = WatchTimes(hass)
    times(watched, item("a"), item("b"))
    freezer.tick(60)
    # That "a" was watched now says nothing about "b"
    assert times(watched, item("a", 20), item("b")) == [NOW + 60, None]


async def test_return_after_a_hiccup_is_not_watching(hass, freezer):
    watched = WatchTimes(hass)
    times(watched, item("a"), item("b"))
    freezer.tick(60)
    times(watched, item("b"))
    assert times(watched) == []
    freezer.tick(60)
    assert times(watched, item("a"), item("b")) == [None, None]
    # But not forever
    times(watched, item("b"))
    freezer.tick(FORGET_AFTER)
    times(watched, item("b"))
    assert times(watched, item("a"), item("b")) == [NOW + 120 + FORGET_AFTER, None]


async def test_empty_first_list_says_nothing(hass, freezer):
    watched = WatchTimes(hass)
    assert times(watched) == []
    assert times(watched, item("a")) == [None]


async def test_remembered_after_a_restart(hass, freezer, hass_storage):
    watched = WatchTimes(hass)
    times(watched, item("a"))
    freezer.tick(60)
    times(watched, item("a", 20))
    await watched._store.async_save(watched._entries)
    again = WatchTimes(hass)
    await again.async_load()
    freezer.tick(60)
    assert times(again, item("a", 20)) == [NOW + 60]
    again.forget_entry("e")
    assert times(again, item("a", 20)) == [None]


async def test_plex_tells(hass, entry, server, freezer):
    server.plex_server.continueWatching.return_value = [
        episode(1, "A Show"),
        movie(2, "A Film", _data=Element("Video", lastViewedAt=str(NOW - 500))),
    ]
    freezer.tick(timedelta(minutes=1))
    await entry.runtime_data.async_refresh()
    watching = entry.runtime_data.as_dict()["continue_watching"]
    assert [i["last_watched"] for i in watching] == [NOW - 499, NOW - 500]
    details = await async_get_config_entry_diagnostics(hass, entry)
    assert details["last_watched"] == {"known": 2, "fields_with_a_time": {}}


async def test_removed_service_is_forgotten(hass, entry):
    watched = entry.runtime_data.watched
    assert entry.entry_id in watched._entries
    await hass.config_entries.async_remove(entry.entry_id)
    assert entry.entry_id not in watched._entries


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (NOW, NOW),
        (NOW * 1000, NOW),
        (str(NOW), NOW),
        ("2026-06-15T12:00:00Z", NOW),
        ("2026-06-15T14:00:00+02:00", NOW),
        ("2026-06-15T12:00:00", NOW),
        ("2026-06-15", None),
        ("2026-99-99T12:00:00Z", None),
        ("", None),
        (True, None),
        (None, None),
        (3600, None),
        (NOW + 10 * 86_400, None),
        (float("nan"), None),
    ],
)
def test_timestamp(value, expected):
    assert timestamp(value) == expected


def test_time_fields_have_no_values():
    entries = [
        {
            "title": "Secret",
            "history": {"at": (NOW - age) * 1000, "position": 5},
            "by_id": {"tt123": {"added": "2020-01-01T00:00:00Z"}},
            "tags": [{"since": NOW}],
        }
        for age in (10, 20)
    ]
    found = time_fields([*entries, None])
    assert found == {
        "by_id.*.added": {
            "titles": 2,
            "of": 3,
            "different": 1,
            "last_30_days": 0,
            "newest_first": True,
        },
        "history.at": {
            "titles": 2,
            "of": 3,
            "different": 2,
            "last_30_days": 2,
            "newest_first": True,
        },
        "tags[].since": {
            "titles": 2,
            "of": 3,
            "different": 1,
            "last_30_days": 2,
            "newest_first": True,
        },
    }
    assert "Secret" not in str(found)
    assert time_fields(list(reversed(entries)))["history.at"]["newest_first"] is False
