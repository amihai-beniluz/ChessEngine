"""Run with: python -m unittest discover -s tests -v"""
import csv
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from contextlib import redirect_stdout
from io import StringIO

import chess
from chess.engine import Cp, PovScore

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import game_report as gr
from update_games import Updater

FIRST = 1_797_000_000     # 2026-12-11


def item(number, days, **changes):
    number = int(number * 10) if number % 1 else number
    end = FIRST + int(days * 86_400)
    pgn = (f'[White "Amihai26"]\n[Black "x{number}"]\n[Result "1-0"]\n[UTCDate "2026.12.11"]\n'
           f'[EndDate "{time.strftime("%Y.%m.%d", time.gmtime(end))}"]\n'
           f'[EndTime "{time.strftime("%H:%M:%S", time.gmtime(end))}"]\n'
           f'[Link "https://www.chess.com/game/live/8ccec27a-04a2-11f2-{number}"]\n\n1. e4 e5 1-0')
    return {"url": f"https://www.chess.com/game/live/{number}", "pgn": pgn, "end_time": end,
            "time_class": "rapid", "rules": "chess", **changes}


class FakeEngine:
    delay = 0

    def analyse(self, board, limit):
        time.sleep(self.delay)
        return {"score": PovScore(Cp(0), chess.WHITE), "pv": [next(iter(board.legal_moves))]}

    def close(self):
        pass


class UpdateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.csv, self.state = os.path.join(folder.name, "g.csv"), os.path.join(folder.name, "data", "u.json")
        self.games, self.requests = [], []

    def fetch(self, url):
        self.requests.append(url)
        if url.endswith("/archives"):
            return {"archives": [f"https://x/games/{m}" for m in ("2026/10", "2026/12", "2027/01")]}
        return {"games": [g for g in self.games if time.strftime("%Y/%m", time.gmtime(g["end_time"])) == url[-7:]]}

    def add(self, number, days):
        date = time.strftime("%Y-%m-%d", time.gmtime(FIRST + days * 86_400))
        gr.append_row(self.csv, {"date": date, "link": f"https://www.chess.com/game/{number}", "lesson": "a, \"b\""})

    def updater(self, **kwargs):
        return Updater(self.csv, self.state, **{"fetch": self.fetch, "engine": FakeEngine, **kwargs})

    def update(self, **kwargs):
        updater = self.updater(**kwargs)
        with redirect_stdout(StringIO()):
            updater.start()
            while updater.active:
                updater.collect()
                time.sleep(0.005)
        return updater.status

    def numbers(self):
        with open(self.csv, newline="", encoding="utf-8-sig") as f:
            return [int(r["link"].rsplit("/", 1)[-1]) for r in csv.DictReader(f)]

    def test_missing_games_are_added_in_order(self):
        self.add(3, 3)
        self.add(5, 5)
        self.games = [item(n, n) for n in (1, 2.5, 3, 4, 5, 6, 25)] + [
            item(7, 7, time_class="blitz"), item(8, 8, rules="chess960")]
        self.assertEqual(self.update(), "Added 3 games")        # 1 and 2.5 are older than the table
        self.assertEqual(self.numbers(), [3, 4, 5, 6, 25])
        self.assertNotIn("https://x/games/2026/10", self.requests)
        with open(self.csv, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual((rows[0]["lesson"], rows[2]["lesson"]), ('a, "b"',) * 2)
        self.assertEqual((rows[1]["opponent"], rows[1]["time_source"]), ("x4", "end"))
        self.assertEqual(self.update(), "No new games")

    def test_only_games_since_the_last_update(self):
        self.add(3, 3)
        self.games = [item(3, 3), item(10, 10)]
        self.assertEqual(self.update(), "Added 1 game")
        self.games += [item(5, 5), item(12, 12), item(11, 11)]      # 5 is older than the last update
        self.add(12, 12)
        self.assertEqual(self.update(), "Added 1 game")
        self.assertEqual(self.numbers(), [3, 10, 11, 12])

    def test_failures_are_tried_again(self):
        self.add(3, 3)
        self.games = [item(3, 3), item(4, 4, pgn="1. e4 Kd4"), item(5, 5)]

        def offline(url):
            raise urllib.error.URLError("offline")
        self.assertEqual(self.update(fetch=offline), "Chess.com not available")
        self.assertEqual(self.update(), "Added 1, failed 1")
        self.assertFalse(os.path.exists(self.state))
        self.games[1] = item(4, 4)
        self.assertEqual(self.update(), "Added 1 game")
        self.assertEqual(self.numbers(), [3, 4, 5])
        with open(self.state) as f:
            self.assertEqual(json.load(f), {"checked_until": self.games[2]["end_time"]})

    def test_close_in_the_middle(self):
        self.add(3, 3)
        self.games = [item(n, n) for n in range(3, 20)]
        slow = type("Slow", (FakeEngine,), {"delay": 0.05})
        updater = self.updater(engine=slow)
        updater.start()
        time.sleep(0.1)
        updater.close()
        self.assertFalse(updater.thread.is_alive())
        self.assertEqual(self.numbers(), [3])
        self.assertFalse(os.path.exists(self.state))


if __name__ == "__main__":
    unittest.main()
