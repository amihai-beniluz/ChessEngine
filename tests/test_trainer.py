import csv
import io
import os
import sys
import tempfile
import unittest

import chess
import chess.pgn

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import game_report as gr
from book import LINE_END, ME, OPPONENT, book_exit, load_book, position_index
from trainer import Store

BOOK = """[Event "01 Ponziani"]
[ChapterId "ponz"]
[Orientation "white"]

1. e4 e5 2. Nf3 Nc6 3. c3 Nf6 { פונזיאני. בקובץ שלך: 5 משחקים } 4. d4 exd4 { 64% } ( 4... Nxe4 $6 { 15% }
5. d5 { +0.3 } ) 5. e5 { +0.1 } *

[Event "02 Black"]
[Orientation "black"]

1. d4 e5 2. dxe5 { 70% } ( 2. d5 { 7% } 2... Nf6 ) 2... d6 *
"""


def moves(text):
    return list(chess.pgn.read_game(io.StringIO(text)).mainline_moves())


class BookTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        path = os.path.join(self.dir.name, "book.pgn")
        with open(path, "w", encoding="utf-8") as f:
            f.write(BOOK)
        self.chapters = load_book(path)
        self.index = position_index(self.chapters)

    def exit(self, text, color=chess.WHITE):
        return book_exit(self.index, moves(text), color)

    def test_chapters(self):
        white, black = self.chapters
        self.assertEqual((white["id"], white["t"], white["g"], white["w"]), ("ponz", "פונזיאני", 5, True))
        answer = white["root"]["k"][0]["r"]["k"][0]["r"]["k"][0]["r"]
        self.assertNotIn("f", answer)
        self.assertEqual([(o["m"], o["p"], o.get("n")) for o in answer["k"]],
                         [("exd4", 64, None), ("Nxe4", 15, "?!")])
        self.assertEqual(answer["k"][1]["r"]["e"], 30)
        self.assertIsInstance(black["root"], list)

    def test_exit(self):
        self.assertEqual(self.exit("1. e4 e5 2. Nf3 Nc6 3. c3 Nf6 4. d3"), ("4.d3", ME, "d4"))
        self.assertEqual(self.exit("1. e4 c5"), ("1...c5", OPPONENT, "e5"))
        self.assertEqual(self.exit("1. e4 e5 2. Nf3 Nc6 3. c3 Nf6 4. d4 Nxe4 5. d5 Ne7"), ("5.d5", LINE_END, ""))
        self.assertEqual(self.exit("1. d4 e5 2. d5 c6", chess.BLACK), ("2...c6", ME, "Nf6"))

    def test_exit_after_transposition(self):
        self.assertEqual(self.exit("1. Nf3 Nc6 2. e4 e5 3. c3 Nf6 4. d3"), ("4.d3", ME, "d4"))


class StoreTest(unittest.TestCase):
    def test_line_is_saved_and_loaded(self):
        with tempfile.TemporaryDirectory() as folder:
            line = {"ch": "ponz", "t": 5, "day": "2026-12-26", "add": {"n": 1, "ok": 0},
                    "cards": {"abc": {"n": 1, "ok": 0, "s": 0, "due": 5, "t": 5, "bad": "Nc3"}},
                    "moves": [{"path": "1.e4", "best": "d4", "played": "Nc3", "ok": 0, "ms": 900}]}
            Store(folder).add_line(line)
            state = Store(folder).add_line(line)
            self.assertEqual(state["days"]["2026-12-26"]["n"], 2)
            self.assertEqual(state["cards"]["ponz"]["abc"]["bad"], "Nc3")
            with open(os.path.join(folder, "training_log.csv"), encoding="utf-8-sig") as f:
                self.assertEqual([r["played"] for r in csv.DictReader(f)], ["Nc3", "Nc3"])


class UpgradeTest(unittest.TestCase):
    def test_old_csv_gets_the_new_columns(self):
        for columns in gr.OLD_COLUMNS:
            with self.subTest(columns=len(columns)), tempfile.TemporaryDirectory() as folder:
                path = os.path.join(folder, "games.csv")
                old = dict.fromkeys(columns, "x, \"y\"") | {"link": "https://www.chess.com/game/1"}
                with open(path, "w", newline="", encoding="utf-8-sig") as f:
                    writer = csv.DictWriter(f, columns)
                    writer.writeheader()
                    writer.writerow(old)
                with open(path, "rb") as f:
                    original = f.read()
                with open(path + ".bak", "w") as f:
                    f.write("an earlier backup")
                new = {"link": "https://www.chess.com/game/2", "time_source": "run"}
                self.assertTrue(gr.append_row(path, new))       # the first append upgrades the file
                self.assertFalse(gr.append_row(path, old))
                empty = dict.fromkeys(gr.COLUMNS, "")
                with open(path, newline="", encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    self.assertEqual((reader.fieldnames, list(reader)), (gr.COLUMNS, [empty | old, empty | new]))
                with open(path + ".bak2", "rb") as f:
                    self.assertEqual(f.read(), original)
                with open(path + ".bak") as f:
                    self.assertEqual(f.read(), "an earlier backup")


if __name__ == "__main__":
    unittest.main()
