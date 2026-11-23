import json
import time

import httpx

from polybtc.api import IndexPrint
from polybtc.feed import FINAL_AFTER, IndexFeed, fetch_index
from polybtc.recorder import Files, Recorder

START = 1_794_978_000  # 2026-11-18 05:00:00 UTC


class FakeIndex:
    """The index endpoint: a price for every second up to `now`, in pages of at most 3,580."""

    def __init__(self, now=START):
        self.now = now
        self.calls = []
        self.closed = False

    def index(self, start, end=0):
        self.calls.append((start, end))
        last = end or self.now
        assert last - start + 1 <= 3600
        return [IndexPrint(t, 60_000.0 + (t - START), 60) for t in range(start, last + 1)]

    def close(self):
        self.closed = True


def test_fetch_pages_a_long_catch_up():
    client = FakeIndex()
    prints = fetch_index(client, START - 10_000, START)
    assert [p.ts for p in prints] == list(range(START - 10_000, START + 1))
    assert len(client.calls) == 3


def test_reads_from_where_its_needed_and_moves_on():
    client = FakeIndex()
    feed = IndexFeed(client, clock=lambda: client.now)
    assert feed.read_once() and feed.drain() == ([], None)  # nothing asked for yet
    feed.want(START - 5)
    assert feed.read_once()
    batches, error = feed.drain()
    assert error is None and [p.ts for p in batches[0]] == list(range(START - 5, START + 1))
    assert feed.start_at == START - FINAL_AFTER  # the newest seconds are read again
    feed.want(START - 100)  # an older start doesn't send it back
    assert feed.start_at == START - FINAL_AFTER
    client.now = START + 3
    feed.read_once()
    assert client.calls[-1] == (START - FINAL_AFTER, 0)
    assert feed.drain()[0][0][-1].ts == START + 3


def test_a_failed_read_is_reported_and_the_feed_carries_on():
    client = FakeIndex()

    def fails(c, start, now):
        raise httpx.ConnectError("offline")

    feed = IndexFeed(client, clock=lambda: client.now, fetch=fails)
    feed.want(START)
    assert not feed.read_once()
    batches, error = feed.drain()
    assert batches == [] and isinstance(error, httpx.ConnectError)
    assert feed.drain() == ([], None)  # reported once


def test_it_reads_in_its_own_thread():
    client = FakeIndex()
    feed = IndexFeed(client, clock=lambda: client.now)
    feed.start()
    try:
        feed.want(START - 2)
        deadline = time.monotonic() + 5
        batches = []
        while not batches and time.monotonic() < deadline:
            batches, _ = feed.drain()
            time.sleep(0.01)
        assert batches and batches[0][-1].ts == START
    finally:
        feed.stop()
    assert client.closed


def test_the_recorder_takes_what_arrived_without_waiting(tmp_path):
    """With a feed, a step never reads the index itself: it asks the feed for what it needs and
    takes what has arrived (here, read in between the steps)."""
    from test_recorder import FakeClient

    client = FakeClient()
    index = FakeIndex(now=START + 30)
    feed = IndexFeed(index, clock=lambda: index.now)
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        index_feed=feed)
    client.now = START + 30
    recorder.step(START + 30)
    assert not [c for c in client.calls if c[0] == "index"]  # the step didn't read it
    assert recorder.last_print == 0  # nothing has arrived yet
    assert feed.read_once()  # the feed's thread would do this
    recorder.step(START + 31)
    assert recorder.last_print == START + 31 - 2  # the newest two seconds can still change
    saved = [json.loads(line) for line in (tmp_path / "2026-11-18" / "index.jsonl")
             .read_text().splitlines()]
    assert saved[-1]["t"] == START + 29
