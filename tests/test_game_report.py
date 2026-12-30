"""Run with: python -m unittest discover -s tests -v"""
import csv
import io
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from unittest import mock

import chess
import chess.pgn
from chess.engine import Cp, Mate, MateGiven, PovScore

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import game_report as gr
from engine_utils import get_engine_path, open_engine


def load(text):
    return chess.pgn.read_game(io.StringIO(text))


def sample():
    with open(os.path.join(HERE, "sample.pgn")) as f:
        return chess.pgn.read_game(f)


class FakeEngine:
    """Returns scripted White-point-of-view scores and best moves, one per position."""
    def __init__(self, script):
        self.script, self.calls = iter(script), 0

    def analyse(self, board, limit):
        self.calls += 1
        score, best = next(self.script)
        line, pv = board.copy(), []
        for san in (best or "").split():
            pv.append(line.push_san(san))
        return {"score": PovScore(score, chess.WHITE), "pv": pv}

    def close(self):
        pass


class JudgeTest(unittest.TestCase):
    def judge(self, before, after):
        return gr.judge_move(chess.pgn.Game(), chess.Move.from_uci("a2a3"), chess.Move.from_uci("e2e4"),
                             before, after)

    def test_thresholds(self):
        for loss, label in ((60, "?!"), (119, "?!"), (120, "?"), (249, "?"), (250, "??")):
            self.assertEqual(self.judge(Cp(200), Cp(200 - loss)).label, label)
        self.assertIsNone(self.judge(Cp(100), Cp(41)))

    def test_blunder_needs_state_change(self):
        self.assertEqual(self.judge(Cp(900), Cp(300)).label, "?")
        self.assertEqual(self.judge(Cp(-300), Cp(-900)).label, "?")
        self.assertEqual(self.judge(Cp(450), Cp(199)).label, "??")
        self.assertEqual(self.judge(Cp(60), Cp(-200)).label, "??")

    def test_missed_mate(self):
        m = self.judge(Mate(3), Cp(900))
        self.assertTrue(m.missed_mate and m.is_key)
        self.assertFalse(m.counted)
        m = self.judge(Mate(3), Cp(0))
        self.assertTrue(m.missed_mate and m.counted)
        self.assertEqual(m.label, "??")
        self.assertIsNone(self.judge(Mate(3), Mate(5)))
        self.assertIsNone(self.judge(Mate(1), MateGiven))

    def test_best_move_is_never_a_mistake(self):
        e4 = chess.Move.from_uci("e2e4")
        self.assertIsNone(gr.judge_move(chess.pgn.Game(), e4, e4, Cp(300), Cp(0)))


class AnalyzeTest(unittest.TestCase):
    def test_black_point_of_view_and_one_call_per_position(self):
        game = load('[White "x"]\n[Black "amihai26"]\n\n1. e4 e5 2. Nf3 a6 *')
        engine = FakeEngine([(Cp(20), "d4"), (Cp(20), "c5"), (Cp(30), "d4"), (Cp(30), "Nc6"), (Cp(330), "Nxe5")])
        report = gr.analyze_game(game, "Amihai26", engine)
        self.assertEqual(engine.calls, 5)
        self.assertEqual(report.key_move, "2...a6?? (best: Nc6, -0.3 → -3.3)")
        self.assertEqual((report.max_eval, report.min_eval), (-20, -330))
        self.assertIs(report.mistakes[0].node, game.next().next().next())
        self.assertEqual(gr.report_row(report)["errors"],
                         "FEN: rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2; played: 2...a6??; "
                         "best: Nc6; reply: Nxe5; eval: -0.3 → -3.3; time: -; clock: -")

    def test_errors_column_entries(self):
        # an inaccuracy (left out), a counted ?, and a missed mate that ends the game
        game = load('[White "Amihai26"]\n[Black "x"]\n\n1. a3 e5 2. h3 d5 3. a4 *')
        engine = FakeEngine([(Cp(80), "e4"), (Cp(0), "e5"), (Cp(0), "e4"), (Cp(-150), "d5"),
                             (Mate(3), "e4"), (Cp(900), None)])
        report = gr.analyze_game(game, "Amihai26", engine)
        entries = gr.report_row(report)["errors"].split(" | ")
        self.assertEqual((report.inaccuracies, report.mistake_count, report.missed_mates), (1, 1, 1))
        self.assertEqual(len(entries), 2)
        self.assertIn("played: 2.h3?; best: e4; reply: d5; eval: +0.0 → -1.5", entries[0])
        self.assertIn("played: 3.a4? (missed mate); best: e4; reply: -; eval: +M3 → +9.0", entries[1])

    def missed_mate(self, line):
        """A report where Black (me) had a mate in 2 and played something else."""
        game = load('[White "x"]\n[Black "Amihai26"]\n[FEN "6k1/5ppp/8/8/1r6/r7/7K/8 b - - 0 30"]\n\n30... h6 *')
        report = gr.analyze_game(game, "Amihai26", FakeEngine([(Mate(-2), line), (Cp(-900), "Kg1")]))
        out = io.StringIO()
        with redirect_stdout(out):
            gr.print_report(report, gr.report_row(report))
        return report, out.getvalue()

    def test_missed_mate_shows_the_whole_line(self):
        report, out = self.missed_mate("Rb2+ Kg1 Ra1#")
        m = report.mistakes[0]
        self.assertEqual((m.mate_line_text, m.mate_line_note), ("30...Rb2+ 31.Kg1 Ra1#", ""))
        self.assertEqual(m.eval_words, "מט ב-2 לשחור → +9.0")
        self.assertIn("30...h6? (מט ב-2 לשחור → +9.0)\n      30...Rb2+ 31.Kg1 Ra1#\n", out)
        self.assertIn("eval: +M2 → +9.0", gr.report_row(report)["errors"])     # the CSV format is the same

    def test_missed_mate_with_a_partial_line(self):
        report, out = self.missed_mate("Rb2+")
        self.assertEqual(report.mistakes[0].mate_line_note, "רצף חלקי: 1 מתוך 2 מסעים")
        self.assertIn("30...Rb2+ (רצף חלקי: 1 מתוך 2 מסעים)\n", out)

    def test_mate_words(self):
        white, black = chess.WHITE, chess.BLACK
        for score, color, expected in ((Mate(4), white, "מט ב-4 ללבן"), (Mate(-4), white, "מט ב-4 לשחור"),
                                       (Mate(4), black, "מט ב-4 לשחור"), (Mate(-1), black, "מט ב-1 ללבן"),
                                       (MateGiven, white, "מט ללבן"), (Mate(0), white, "מט לשחור"),
                                       (Cp(1200), white, "")):
            self.assertEqual(gr.mate_words(score, color), expected)

    def test_key_move_ignores_huge_losses_in_lost_positions(self):
        node, move = chess.pgn.Game(), chess.Move.from_uci("a2a3")
        def mistake(before, after):
            return gr.judge_move(node, move, chess.Move.from_uci("e2e4"), before, after)
        thrown, lost, lost_worse = (mistake(Cp(200), Cp(-30)), mistake(Cp(-1490), Mate(-9)),
                                    mistake(Cp(-1200), Mate(-2)))
        report = gr.GameReport(node, "x", chess.WHITE, mistakes=[lost, thrown])
        self.assertIn("+2.0 → -0.3", report.key_move)
        report.mistakes = [lost, lost_worse]    # nothing better: fall back to the real loss
        self.assertIn("-12.0 → -M2", report.key_move)

    def test_move_times(self):
        with open(os.path.join(HERE, "sample_clock.pgn")) as f:
            nodes = list(chess.pgn.read_game(f).mainline())
        for node in nodes:      # Chess.com also gives the time itself, in tenths of a second
            tenths = int(re.search(r"timestamp\s+(\d+)", node.comment)[1])
            self.assertAlmostEqual(gr.move_time(node, "600"), tenths / 10, places=1)
        nodes = list(load("1. e4 {[%clk 0:03:01]} e5 {[%clk 0:02:59]} 2. Nf3 {[%clk 0:02:53]} a6 *").mainline())
        self.assertEqual([gr.move_time(n, "180+2") for n in nodes], [1, 3, 10, None])
        self.assertIsNone(gr.move_time(nodes[0], "1/86400"))
        self.assertEqual([gr.format_clock(s) for s in (592.5, 8.4, 3725, None)], ["9:52", "0:08", "1:02:05", "-"])

    def test_clocks_at_position(self):
        with open(os.path.join(HERE, "sample_clock.pgn")) as f:
            game = chess.pgn.read_game(f)
        white, black = chess.WHITE, chess.BLACK
        self.assertEqual(gr.clocks_at(game), {white: (600, None), black: (600, None)})
        self.assertEqual(gr.clocks_at(game.next()), {white: (599.5, 0.5), black: (600, None)})
        end = {white: (414.1, 0.2), black: (456, 4.3)}
        self.assertEqual(gr.clocks_at(game.end()), end)
        before_last = game.end().parent
        tried = before_last.add_variation(next(iter(before_last.board().legal_moves)))
        self.assertEqual(gr.clocks_at(tried), gr.clocks_at(before_last))
        self.assertEqual(gr.clocks_at(sample()), {white: (None, None), black: (None, None)})

    def test_no_errors(self):
        game = load('[White "Amihai26"]\n[Black "x"]\n\n1. e4 *')
        report = gr.analyze_game(game, "Amihai26", FakeEngine([(Cp(0), "e4"), (Cp(0), "e5")]))
        self.assertEqual(gr.report_row(report)["errors"], "")

    def test_checkmate_on_board(self):
        game = load('[White "x"]\n[Black "Amihai26"]\n[Result "0-1"]\n\n1. f3 e5 2. g4 Qh4# 0-1')
        engine = FakeEngine([(Cp(0), "e4"), (Cp(-50), "e5"), (Cp(-50), "e4"), (Mate(-1), "Qh4#")])
        report = gr.analyze_game(game, "Amihai26", engine)
        self.assertEqual((report.mistakes, report.max_eval, report.result), ([], 10000, gr.WIN))

    def test_moves_after_end_are_ignored(self):
        game = load('[White "Amihai26"]\n[Black "x"]\n\n1. e4 e5 *')
        end = game.end()
        end.add_variation(chess.Move.from_uci("a2a3"))
        engine = FakeEngine([(Cp(0), "e4"), (Cp(0), "e5"), (Cp(0), "Nf3")])
        self.assertEqual(len(gr.analyze_game(game, "Amihai26", engine, end=end).moves), 2)

    def test_unknown_player(self):
        with self.assertRaises(ValueError):
            gr.analyze_game(sample(), "someone", None)


class HeaderTest(unittest.TestCase):
    def test_sample_columns(self):
        info = gr.game_info(sample(), "Amihai26")
        self.assertEqual((info["result"], info["color"], info["termination"]), ("ניצחון", "שחור", "ניצחון על הזמן"))
        self.assertEqual((info["my_rating"], info["opponent_rating"]), ("1524", "1491"))
        self.assertEqual(info["opening"], "1.d4 d5 2.c3 c5 3.e3 Nc6")
        now = datetime(2026, 12, 29, 8, 5, tzinfo=gr.LOCAL_TZ)
        info = gr.game_info(sample(), "Amihai26", now=now)
        self.assertEqual((info["date"], info["time"], info["time_source"]), ("", "08:05", "run"))

    def test_chess_com_export_with_clock_comments(self):
        with open(os.path.join(HERE, "sample_clock.pgn")) as f:
            game = chess.pgn.read_game(f)
        self.assertEqual((game.errors, game.end().ply()), ([], 97))
        self.assertTrue(game.end().board().is_checkmate())
        info = gr.game_info(game, "Amihai26")
        self.assertEqual((info["date"], info["time"], info["time_source"]), ("2026-12-21", "19:20", "end"))
        self.assertEqual((info["result"], info["termination"], info["my_rating"]), ("הפסד", "מט", "1419"))
        self.assertEqual(info["opening"], "1.c4 e5 2.e3 Nc6 3.Nc3 d5")
        self.assertEqual(info["link"], "https://www.chess.com/game/live/190361458836")

    def test_terminations(self):
        for text, result, expected in (
                ("x won by checkmate", gr.LOSS, "מט"), ("x won by resignation", gr.WIN, "כניעה"),
                ("x won on time", gr.LOSS, "הפסד על הזמן"), ("x won - game abandoned", gr.WIN, "נטישה"),
                ("Game drawn by timeout vs insufficient material", gr.DRAW, "תיקו"),
                ("Game drawn by repetition", gr.DRAW, "תיקו")):
            self.assertEqual(gr.termination_text(text, result), expected)

    def test_local_time(self):
        def info(headers):
            return gr.game_info(load(f'[White "Amihai26"]\n[Black "x"]\n{headers}\n\n1. e4 *'), "Amihai26")
        winter = info('[Date "2026.12.19"]\n[EndDate "2026.12.19"]\n[EndTime "22:39:10 GMT+0000"]')
        self.assertEqual((winter["date"], winter["time"]), ("2026-12-20", "00:39"))
        self.assertEqual(info('[Date "2026.07.01"]\n[EndTime "12:00:00"]')["time"], "15:00")

        def when(headers):
            row = info(headers)
            return row["date"], row["time"], row["time_source"]
        start = '[Date "2026.12.19"]\n[UTCDate "2026.12.19"]\n[UTCTime "22:10:00"]'
        self.assertEqual(when(start), ("2026-12-20", "00:10", "start"))
        self.assertEqual(when(start.replace(".12.", ".07.")), ("2026-07-20", "01:10", "start"))
        self.assertEqual(when(start + '\n[EndDate "2026.12.19"]\n[EndTime "22:39:10"]'),
                         ("2026-12-20", "00:39", "end"))
        for incomplete in ('[UTCTime "22:10:00"]', '[UTCDate "2026.12.19"]', '[UTCDate "2026.12.19"]\n[UTCTime "?"]'):
            self.assertEqual(when('[Date "2026.12.19"]\n' + incomplete)[::2], ("2026-12-19", "run"))

    def test_games_of_one_run_get_the_same_time(self):
        games = "".join(f'[White "Amihai26"]\n[Black "x{i}"]\n\n1. e4 *\n\n' for i in range(3))
        ticks = iter(datetime(2026, 12, 29, 8, minute, tzinfo=gr.LOCAL_TZ) for minute in range(60))
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()), \
                mock.patch.object(gr, "open_engine", lambda: FakeEngine([(Cp(0), "e4"), (Cp(0), "e5")] * 3)), \
                mock.patch.object(gr, "datetime", mock.Mock(wraps=datetime, now=lambda tz=None: next(ticks))):
            path = os.path.join(d, "g.csv")
            gr.run(io.StringIO(games), "Amihai26", 0.1, path)
            with open(path, newline="", encoding="utf-8-sig") as f:
                self.assertEqual([(r["time"], r["time_source"]) for r in csv.DictReader(f)], [("08:00", "run")] * 3)


class CsvTest(unittest.TestCase):
    def test_append_and_deduplicate(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "g.csv")
            row = {"link": "https://www.chess.com/game/123", "opponent": "a", "result": gr.WIN}
            self.assertTrue(gr.append_row(path, row))
            self.assertFalse(gr.append_row(path, {**row, "link": "https://www.chess.com/game/live/123?move=4"}))
            with open(path, "rb+") as f:    # as if an editor dropped the last newline
                f.seek(-2, os.SEEK_END)
                f.truncate()
            nolink = {"date": "2026-12-21", "opponent": "b", "result": gr.LOSS}
            self.assertTrue(gr.append_row(path, nolink))
            self.assertFalse(gr.append_row(path, nolink))
            with open(path, "rb") as f:
                raw = f.read()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(raw.count(b"\xef\xbb\xbf"), 1)
            with open(path, newline="", encoding="utf-8-sig") as f:
                self.assertEqual([r["opponent"] for r in csv.DictReader(f)], ["a", "b"])

    def test_foreign_file_is_not_touched(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "g.csv")
            with open(path, "w") as f:
                f.write("a,b\n1,2\n")
            with self.assertRaises(gr.CsvFormatError):
                gr.append_row(path, {"link": "x"})


@unittest.skipUnless(os.path.exists(get_engine_path()), "Stockfish is not installed")
class SampleGameTest(unittest.TestCase):
    def test_sample(self):
        engine = open_engine()
        try:
            report = gr.analyze_game(sample(), "Amihai26", engine)
        finally:
            engine.close()
        print("\n", gr.report_row(report))
        for m in report.mistakes:
            print("  ", m.move_text, "best", m.best_san, m.eval_text, "counted", m.counted)
        self.assertEqual(report.blunders, 1)
        self.assertTrue(report.key_move.startswith("26...a5?? (best: Ng5,"), report.key_move)
        entries = gr.report_row(report)["errors"].split(" | ")
        self.assertEqual(len(entries), len(report.key_mistakes))
        self.assertIn("played: 26...a5??; best: Ng5; reply: ", entries[-1])


if __name__ == "__main__":
    unittest.main()
