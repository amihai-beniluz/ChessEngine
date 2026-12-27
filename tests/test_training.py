import csv
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from unittest import mock

import chess

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_trainer import BOOK
import training
from training import DAY_MS, Training, eval_text, visual


class FakeJudge:
    scores = {"played": -100, "best": 30}

    def compare(self, fen, played, best):
        if self.scores is None:
            raise OSError("no engine")
        return self.scores


class TrainingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.book = os.path.join(self.folder, "book.pgn")
        with open(self.book, "w", encoding="utf-8") as f:
            f.write(BOOK)
        self.t = self.open()

    def open(self):
        t = Training(self.folder, self.book, FakeJudge(), os.path.join(self.folder, "games.csv"))
        t.open()
        self.until(t, lambda: t.chapters)
        return t

    def until(self, t, ready):
        end = time.time() + 5
        while not ready():
            self.assertLess(time.time(), end, t.message)
            t.tick()
            time.sleep(0.005)

    def move(self, san):
        self.until(self.t, lambda: self.t.waiting)
        move = self.t.board.parse_san(san)
        self.t.click(move.from_square)
        self.t.click(move.to_square)
        self.until(self.t, lambda: not self.t.judging)

    def play_book(self):
        while not self.t.done:
            self.until(self.t, lambda: self.t.waiting)
            self.move(self.t.line[self.t.index]["r"]["m"])

    def cards(self):
        with open(os.path.join(self.folder, "progress.json"), encoding="utf-8") as f:
            return json.load(f)["cards"]

    def test_perfect_line_is_saved(self):
        self.t.change(ch="ponz")
        self.assertFalse(self.t.flipped)
        self.play_book()
        self.assertEqual((self.t.message[0], self.t.message[1]), ("ok", "קו מושלם"))
        cards = self.cards()["ponz"]
        self.assertEqual(len(cards), len(self.t.line))
        self.assertTrue(all(c["s"] == 1 and c["due"] - c["t"] == DAY_MS for c in cards.values()))
        self.assertEqual(self.t.stats()["accuracy"], 100)

    def test_mistake(self):
        self.t.change(ch="ponz")
        self.move("d4")
        self.assertEqual((self.t.message[0], self.t.tries), ("bad", 1))
        self.assertEqual(self.t.arrow, chess.Move.from_uci("e2e4"))
        self.move("c4")     # a second mistake in the same position is not counted again
        self.play_book()
        first = next(c for c in self.cards()["ponz"].values() if c["bad"])
        self.assertEqual((first["n"], first["ok"], first["s"], first["bad"]), (1, 0, 0, "d4"))
        with open(os.path.join(self.folder, "training_log.csv"), encoding="utf-8-sig") as f:
            row = next(csv.DictReader(f))
        self.assertEqual((row["position"], row["best"], row["played"], row["correct"]), ("", "e4", "d4", "0"))
        self.t = self.open()
        self.t.change(mode="err")
        self.assertEqual((self.t.chapter["id"], len(self.t.line)), ("ponz", 1))
        self.play_book()
        self.t.new_line()
        self.assertEqual(self.t.message[1], "אין טעויות פתוחות")

    def test_move_as_good_as_the_book(self):
        self.t.judge.scores = {"played": 20, "best": 30}
        self.t.change(ch="ponz")
        self.move("d4")
        self.assertEqual((self.t.message[0], self.t.log, self.t.waiting), ("ok", [], True))

    def test_without_engine_another_move_is_a_mistake(self):
        self.t.judge.scores = None
        self.t.change(ch="ponz")
        self.move("d4")
        self.assertEqual((self.t.message[0], len(self.t.log)), ("bad", 1))

    def test_hint_is_not_known(self):
        self.t.change(ch="ponz")
        self.until(self.t, lambda: self.t.waiting)
        self.t.hint()
        self.assertEqual(self.t.selected, chess.E2)
        self.t.click(chess.E4)
        self.assertEqual((self.t.log[0]["ok"], self.t.log[0]["played"]), (0, "רמז"))

    def test_black_and_skip(self):
        self.t.change(ch="b", skip=True)
        self.assertTrue(self.t.flipped)
        self.until(self.t, lambda: self.t.waiting)
        self.assertEqual(len(self.t.history), 3)    # 1. d4 e5 2. x: the fixed first move was played for me
        self.assertEqual(self.open().settings, {"ch": "b", "mode": "smart", "skip": True})

    def write_games(self, *games):
        columns = ["date", "time", "color", "opening", "errors", "book_exit_move", "book_exit_by", "book_expected_move"]
        with open(os.path.join(self.folder, "games.csv"), "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, columns, restval="")
            writer.writeheader()
            writer.writerows({"color": "לבן", "date": date.today().isoformat(), **game} for game in games)

    LEFT_BOOK = {"opening": "1.e4 e5 2.Nf3 Nc6 3.c3 Nf6", "book_exit_move": "4.d3", "book_exit_by": "אני",
                 "book_expected_move": "d4"}

    def test_mistakes_from_games(self):
        board = chess.Board()
        for san in ("e4", "e5"):
            board.push_san(san)
        error = f"FEN: {board.fen()}; played: 2.Qh5?; best: Nf3; reply: Nc6; eval: +0.3 → -0.9; time: -; clock: -"
        old = (date.today() - timedelta(days=training.RECENT_DAYS + 1)).isoformat()
        self.write_games(self.LEFT_BOOK, {"errors": error}, {"errors": error, "date": old},
                         {**self.LEFT_BOOK, "book_exit_by": "יריב"}, {"errors": error, "color": "שחור"},
                         {"errors": "FEN: broken; played: 2.a3?;", "date": "?"})
        t = self.open()
        self.assertEqual(sorted(g[2] for games in t.game_mistakes.values() for g in games), ["Qh5", "d3"])

    def test_smart_mode_goes_to_a_game_mistake_until_it_is_known(self):
        self.write_games({**self.LEFT_BOOK, "time": "00:00"})
        self.t = self.open()
        with mock.patch.object(training.random, "random", return_value=0):
            self.t.change(skip=True)
            target = self.t.target
            self.assertEqual(self.t.positions["ponz"][target][1], "d4")
            self.assertIn(target, [o["r"]["h"] for o in self.t.line])
            self.play_book()
            self.assertIn("שיחקת כאן d3", self.t.message[2])
            self.t.again()
            self.assertEqual(self.t.target, target)
            self.t.new_line()
            self.assertIsNone(self.t.target)    # answered correctly after the game
            self.t.game_mistakes = {(True, target): [(training.now_ms() + 1, "2026-12-27", "d3")]}
            self.t.new_line()                   # a newer game with the same mistake
            self.assertEqual(self.t.target, target)
            self.t.change(mode="rand")
            self.assertIsNone(self.t.target)

    def test_missing_book(self):
        os.remove(self.book)
        t = Training(self.folder, self.book, FakeJudge(), os.path.join(self.folder, "games.csv"))
        t.open()
        self.until(t, lambda: not t.loading)
        self.assertEqual(t.message[0], "bad")

    def test_text(self):
        self.assertEqual(visual("Nf3 Nc6"), "Nf3 Nc6")
        self.assertEqual(visual("לא Nxf7+. אבג"), "גבא .Nxf7+ אל")
        self.assertEqual(visual("אב (3.Bc4 f5)"), "(3.Bc4 f5) בא")
        self.assertEqual(visual("שווה -1.2, ב-4"), "4-ב ,-1.2 הווש")
        self.assertEqual([eval_text(x) for x in (999, -999, 3, -120)], ["ניצחון", "הפסד", "0.0", "-1.2"])


if __name__ == "__main__":
    unittest.main()
