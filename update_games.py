"""Add to games.csv the Chess.com games that were played since the last update and are not in it yet."""
import csv
import io
import json
import os
import queue
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import chess.pgn

from engine_utils import open_engine
from game_report import (COLUMNS, DEFAULT_CSV, DEFAULT_PLAYER, DEFAULT_TIME, analyze_game, append_row, read_keys,
                         report_row, row_key)
from trainer import DATA_DIR

ARCHIVES = "https://api.chess.com/pub/player/{}/games/archives"
STATE_FILE = os.path.join(DATA_DIR, "last_update.json")
TIME_CLASS = "rapid"            # the table follows one rating, so blitz and bullet games are left out
DAY = 86_400
WORKERS = max(1, min(4, (os.cpu_count() or 1) // 4))    # games analyzed at the same time


def fetch_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "chess-board/1.0"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def game_key(item):
    return row_key({"link": item["url"]})


def read_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def update_start(csv_path, state_path):
    """The time (in seconds) from which games are checked: the last update, or the first game in the table."""
    try:
        with open(state_path, encoding="utf-8") as f:
            return json.load(f)["checked_until"] - DAY      # some overlap, if the site was late to list a game
    except (OSError, ValueError, KeyError, TypeError):
        pass
    dates = [row["date"] for row in read_rows(csv_path) if row["date"]] if read_keys(csv_path) else []
    if not dates:
        return time.time() - 7 * DAY
    return datetime.strptime(min(dates), "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() - DAY


def fetch_games(player, start, fetch):
    """The player's games that ended since `start`, oldest first."""
    month = time.strftime("%Y/%m", time.gmtime(start - DAY))    # the site may split the months in another time zone
    games = []
    for url in fetch(ARCHIVES.format(player.lower()))["archives"]:
        if url[-7:] >= month:
            games += fetch(url)["games"]
    games = [g for g in games if g["time_class"] == TIME_CLASS and g["rules"] == "chess" and g["end_time"] >= start]
    return sorted(games, key=lambda g: g["end_time"])


def parse_game(item):
    game = chess.pgn.read_game(io.StringIO(item["pgn"]))
    if game is None or game.errors:
        raise ValueError(f"bad PGN: {item['url']}")
    # The link inside the PGN of the API has another id than the one in the PGN copied from the site.
    game.headers["Link"] = "https://www.chess.com/game/" + item["url"].rsplit("/", 1)[-1]
    return game


def insert_row(path, row, order):
    """Add a row in its place by time. order: the keys of the games, oldest first. False if it is already there."""
    key = row_key(row)
    if key in read_keys(path):
        return False
    rows = read_rows(path) if os.path.exists(path) else []
    places, i = {row_key(r): n for n, r in enumerate(rows)}, order.index(key)
    place = next((places[k] + 1 for k in reversed(order[:i]) if k in places), None)
    if place is None:
        place = next((places[k] for k in order[i + 1:] if k in places), len(rows))
    if place == len(rows):
        return append_row(path, row)
    rows.insert(place, row)
    with open(path + ".tmp", "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(path + ".tmp", path)
    return True


class Updater:
    """Downloads and analyzes in the background. The table is written only by collect(), on the caller's thread."""
    def __init__(self, csv_path=DEFAULT_CSV, state_path=STATE_FILE, fetch=fetch_json, engine=open_engine):
        self.csv_path, self.state_path, self.fetch, self.engine = csv_path, state_path, fetch, engine
        self.thread, self.status = None, ""

    @property
    def active(self):
        return self.thread is not None

    def start(self):
        if self.active:
            return
        self.cancel, self.ready, self.error = threading.Event(), queue.Queue(), None
        self.order, self.missing, self.until = [], None, None
        self.positions, self.total, self.added, self.failed = {}, 1, 0, 0
        self.status = "Checking Chess.com..."
        self.thread = threading.Thread(target=self._work, daemon=True)
        self.thread.start()

    def _work(self):
        try:
            keys = read_keys(self.csv_path)
            items = fetch_games(DEFAULT_PLAYER, update_start(self.csv_path, self.state_path), self.fetch)
            if not os.path.exists(self.state_path):     # the first update: not before the first game in the table
                first = next((n for n, item in enumerate(items) if game_key(item) in keys), 0)
                items = items[first:]
            self.order = [game_key(item) for item in items]
            self.until = items[-1]["end_time"] if items else None
            missing = [item for item in items if game_key(item) not in keys]
            self.total = sum(item["pgn"].count("%clk") + 1 for item in missing) or 1    # only for the percentage
            self.missing = missing
            with ThreadPoolExecutor(WORKERS) as pool:
                list(pool.map(self._analyze, missing))
        except Exception as e:
            self.error = e

    def _analyze(self, item):
        def progress(done, total):
            if self.cancel.is_set():
                raise InterruptedError
            self.positions[item["url"]] = done

        row = None
        try:
            if self.cancel.is_set():
                return
            engine = self.engine()
            try:
                row = report_row(analyze_game(parse_game(item), DEFAULT_PLAYER, engine, DEFAULT_TIME,
                                              on_progress=progress))
            finally:
                engine.close()
        except InterruptedError:
            return
        except Exception as e:
            print(f"Game not added: {item['url']}: {e!r}", flush=True)
        self.ready.put(row)

    def collect(self):
        """Save the games that are ready and update `status`. Called on every frame."""
        if not self.active:
            return
        finished = not self.thread.is_alive()       # checked first, so nothing is left in the queue
        while not self.ready.empty():
            row = self.ready.get()
            try:
                if row is None:
                    self.failed += 1
                else:
                    self.added += insert_row(self.csv_path, row, self.order)
            except Exception as e:
                print(f"Save failed: {row['link']}: {e!r}", flush=True)
                self.failed += 1
        if finished:
            self.thread = None
            self._finish()
        elif self.missing:
            percent = min(99, 100 * sum(list(self.positions.values())) // self.total)
            self.status = f"Updating {self.added}/{len(self.missing)} ({percent}%)"

    def _finish(self):
        if self.error:
            print(f"Update failed: {self.error!r}", flush=True)
            offline = isinstance(self.error, OSError)
            self.status = "Chess.com not available" if offline else "Update failed"
            return
        self.status = f"Added {self.added} game{'' if self.added == 1 else 's'}" if self.added else "No new games"
        if self.failed:     # the next update tries them again
            self.status = f"Added {self.added}, failed {self.failed}"
        elif self.until:
            try:
                os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
                with open(self.state_path, "w", encoding="utf-8") as f:
                    json.dump({"checked_until": self.until}, f)
            except OSError as e:
                print(f"Last update not saved: {e!r}", flush=True)

    def close(self):
        """Stop. Games that were already added stay, and the next update continues from there."""
        if self.active:
            self.cancel.set()
            self.thread.join(timeout=3)
