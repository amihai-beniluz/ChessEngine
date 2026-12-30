"""Analyze my Chess.com games with the local Stockfish and log them to a CSV."""
import argparse
import csv
import functools
import io
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from zoneinfo import ZoneInfo

import chess
import chess.engine
import chess.pgn

from book import DEFAULT_BOOK, book_exit, load_book, position_index
from engine_utils import BASE_DIR, open_engine

DEFAULT_PLAYER = "Amihai26"
DEFAULT_TIME = 0.5
DEFAULT_CSV = os.path.join(BASE_DIR, "games.csv")
LOCAL_TZ = ZoneInfo("Asia/Jerusalem")

MATE_SCORE = 10000
BLUNDER, MISTAKE, INACCURACY = 250, 120, 60
WINNING = 200
KEY_MOVE_CAP = 1000     # evals are limited to ±10 when choosing the key move

COLUMNS = ["date", "result", "my_rating", "color", "opening", "blunders", "mistakes", "inaccuracies",
           "mistake_type", "key_move", "lesson", "opponent", "opponent_rating", "termination", "link",
           "time", "missed_mates", "max_eval", "min_eval", "errors"]
BOOK_COLUMNS = ["book_exit_move", "book_exit_by", "book_expected_move"]
OLD_COLUMNS = [COLUMNS, COLUMNS + BOOK_COLUMNS]     # earlier versions of the file, see upgrade_csv
COLUMNS = COLUMNS + BOOK_COLUMNS + ["time_source"]

WIN, LOSS, DRAW = "ניצחון", "הפסד", "תיקו"


class CsvFormatError(Exception):
    """The existing CSV does not have the expected columns."""


@dataclass
class Mistake:
    ply: int                        # ply of the move itself (1 = White's first move)
    node: chess.pgn.GameNode        # the position before the move
    san: str
    label: str                      # "??", "?", "?!" (after the state-of-game rule)
    best_san: str
    eval_before: chess.engine.Score  # from my point of view
    eval_after: chess.engine.Score
    counted: bool                   # included in the blunder/mistake/inaccuracy totals
    best_move: Optional[chess.Move] = None
    missed_mate: bool = False
    loss: int = 0
    reply_san: str = ""             # the opponent's best reply, empty if the game ended
    time_spent: Optional[float] = None  # seconds, None if the PGN has no clock times
    clock_left: Optional[float] = None
    mate_line: List[chess.Move] = field(default_factory=list)   # the engine's line of a missed mate

    @property
    def is_key(self):
        """Worth jumping to on the board: a counted ?? or ?, or a missed mate."""
        return self.missed_mate or (self.counted and self.label in ("??", "?"))

    @property
    def key_loss(self):
        """Sort key for the key move: a lost position turning into a mate is not a big loss."""
        before, after = (max(-KEY_MOVE_CAP, min(KEY_MOVE_CAP, centipawns(s)))
                         for s in (self.eval_before, self.eval_after))
        return before - after, self.loss

    @property
    def move_text(self):
        dots = "." if self.ply % 2 else "..."
        return f"{(self.ply + 1) // 2}{dots}{self.san}{self.label}"

    @property
    def eval_text(self):
        return f"{format_eval(self.eval_before)} → {format_eval(self.eval_after)}"

    @property
    def eval_words(self):
        """Like eval_text, with mates in words. The CSV keeps the short +M4 form."""
        color = self.node.turn()
        return f"{score_words(self.eval_before, color)} → {score_words(self.eval_after, color)}"

    @property
    def mate_line_text(self):
        return self.node.board().variation_san(self.mate_line).replace(". ", ".")

    @property
    def mate_line_note(self):
        """Says that the engine's line stops before the mate; empty if it is complete."""
        mate_in = self.eval_before.mate()
        if len(self.mate_line) >= 2 * mate_in - 1:
            return ""
        return f"רצף חלקי: {(len(self.mate_line) + 1) // 2} מתוך {mate_in} מסעים"

    @property
    def error_text(self):
        """One entry of the `errors` column. "|" is reserved for separating entries."""
        missed = " (missed mate)" if self.missed_mate else ""
        spent = "-" if self.time_spent is None else f"{self.time_spent:.1f}s"
        return (f"FEN: {self.node.board().fen()}; played: {self.move_text}{missed}; best: {self.best_san}; "
                f"reply: {self.reply_san or '-'}; eval: {self.eval_text}; "
                f"time: {spent}; clock: {format_clock(self.clock_left)}")


@dataclass
class GameReport:
    game: chess.pgn.Game
    player: str
    color: chess.Color
    moves: List[chess.Move] = field(default_factory=list)
    mistakes: List[Mistake] = field(default_factory=list)
    max_eval: int = 0               # centipawns, my point of view
    min_eval: int = 0

    def _count(self, label):
        return sum(m.counted and m.label == label for m in self.mistakes)

    @property
    def blunders(self): return self._count("??")

    @property
    def mistake_count(self): return self._count("?")

    @property
    def inaccuracies(self): return self._count("?!")

    @property
    def missed_mates(self): return sum(m.missed_mate for m in self.mistakes)

    @property
    def key_mistakes(self): return [m for m in self.mistakes if m.is_key]

    @property
    def key_mistake(self):
        for label in ("??", "?"):
            found = [m for m in self.mistakes if m.counted and m.label == label]
            if found:
                return max(found, key=lambda x: x.key_loss)
        return None

    @property
    def key_move(self):
        m = self.key_mistake
        return f"{m.move_text} (best: {m.best_san}, {m.eval_text})" if m else ""

    @property
    def result(self): return result_text(self.game.headers.get("Result", "*"), self.color)


# --- Analysis ---

def centipawns(score):
    return score.score(mate_score=MATE_SCORE)


def format_eval(score):
    if score.is_mate():
        winning = centipawns(score) > 0
        return f"{'+' if winning else '-'}M{abs(score.mate())}"
    return f"{score.score() / 100:+.1f}"


def mate_words(score, color):
    """"מט ב-4 ללבן" for a mate score from `color`'s point of view, or "" if it is not a mate."""
    if not score.is_mate():
        return ""
    winner = color if has_mate(score) else not color
    moves = f" ב-{abs(score.mate())}" if score.mate() else ""    # 0: the mate is already on the board
    return f"מט{moves} {'ללבן' if winner == chess.WHITE else 'לשחור'}"


def score_words(score, color):
    return mate_words(score, color) or format_eval(score)


def format_clock(seconds):
    if seconds is None:
        return "-"
    minutes, sec = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{sec:02}" if hours else f"{minutes}:{sec:02}"


def parse_time_control(text):
    """(base, increment) in seconds, or None for daily games ("1/86400") and unknown controls."""
    m = re.fullmatch(r"(\d+)(?:\+(\d+))?", text)
    return (int(m[1]), int(m[2] or 0)) if m else None


def move_time(node, time_control):
    """Seconds spent on the move leading to `node`, or None if it cannot be known."""
    control, clock = parse_time_control(time_control), node.clock()
    if not control or clock is None:
        return None
    previous = node.parent.parent       # the same player's previous move
    before = previous.clock() if previous and previous.parent else control[0]
    if before is None:
        return None
    spent = before + control[1] - clock
    return round(spent, 1) if spent > -0.05 else None


def clocks_at(node):
    """{color: (clock left, time spent on the last move)} at a position; None where unknown.

    Moves without a clock (such as ones tried on the board) keep the last known times.
    """
    time_control = node.game().headers.get("TimeControl", "")
    control = parse_time_control(time_control)
    clocks = {}
    while node.parent is not None and len(clocks) < 2:
        mover = not node.turn()
        if mover not in clocks and node.clock() is not None:
            clocks[mover] = (node.clock(), move_time(node, time_control))
        node = node.parent
    for color in chess.COLORS:
        clocks.setdefault(color, (control[0] if control else None, None))
    return clocks


def has_mate(score):
    # MateGiven (mate already on the board) reports mate() == 0, so check the sign of the score.
    return score.is_mate() and centipawns(score) > 0


def game_state(cp):
    return "win" if cp >= WINNING else "lose" if cp <= -WINNING else "equal"


def player_color(game, player):
    for color, header in ((chess.WHITE, "White"), (chess.BLACK, "Black")):
        if game.headers.get(header, "").strip().lower() == player.strip().lower():
            return color
    raise ValueError(f"{player} is not a player in this game")


def judge_move(node, played, best, before, after):
    """Return a Mistake for one of my moves, or None. Scores are from my point of view."""
    if best is None or played == best:
        return None     # playing the engine's own choice is never a mistake, only search noise
    cp_before, cp_after = centipawns(before), centipawns(after)
    loss = cp_before - cp_after
    missed = has_mate(before) and not has_mate(after)
    label = "??" if loss >= BLUNDER else "?" if loss >= MISTAKE else "?!" if loss >= INACCURACY else ""
    if label == "??" and game_state(cp_before) == game_state(cp_after):
        label = "?"
    if not label and not missed:
        return None
    board = node.board()
    # A missed mate has its own counter; it only counts here too if it changed the state of the game.
    counted = label == "??" or (bool(label) and not missed)
    return Mistake(node.ply() + 1, node, board.san(played), label, board.san(best), before, after,
                   counted, best, missed, loss)


def analyze_game(game, player, engine, time_limit=DEFAULT_TIME, end=None, on_progress=None):
    """Analyze `player`'s moves and return a GameReport.

    end: last node of the real game, if moves may have been added after it (default: the main line).
    on_progress(done, total): called before every position; it may raise to cancel the analysis.
    """
    color = player_color(game, player)
    path = [end if end is not None else game.end()]
    while path[-1].parent is not None:
        path.append(path[-1].parent)
    path.reverse()

    report = GameReport(game, player, color, moves=[n.move for n in path[1:]])
    limit = chess.engine.Limit(time=time_limit)
    evals, prev_score, prev_pv = [], None, []
    for i, node in enumerate(path):
        if on_progress:
            on_progress(i, len(path))
        board = node.board()
        if board.is_checkmate():
            score = chess.engine.PovScore(chess.engine.Mate(0), board.turn).pov(color)
            pv = []
        elif board.is_stalemate() or board.is_insufficient_material():
            score, pv = chess.engine.Cp(0), []
        else:
            info = engine.analyse(board, limit)
            score = info["score"].pov(color)
            pv = info.get("pv") or []
        best = pv[0] if pv else None
        if i and path[i - 1].turn() == color:
            mistake = judge_move(path[i - 1], node.move, prev_pv[0] if prev_pv else None, prev_score, score)
            if mistake:
                mistake.reply_san = board.san(best) if best else ""
                mistake.clock_left = node.clock()
                mistake.time_spent = move_time(node, game.headers.get("TimeControl", ""))
                if mistake.missed_mate:
                    mistake.mate_line = prev_pv[:2 * prev_score.mate() - 1]
                report.mistakes.append(mistake)
        evals.append(centipawns(score))
        prev_score, prev_pv = score, pv
    report.max_eval, report.min_eval = max(evals), min(evals)
    return report


# --- Headers -> CSV columns ---

def header(game, name):
    value = game.headers.get(name, "").strip()
    return "" if set(value) <= set("?.-") else value


def result_text(result, color):
    if result == "1/2-1/2":
        return DRAW
    if result not in ("1-0", "0-1"):
        return ""
    return WIN if (result == "1-0") == (color == chess.WHITE) else LOSS


def termination_text(termination, result):
    text = termination.lower()
    if result == DRAW or re.search(r"drawn|repetition|agreement|insufficient|50.move|stalemate", text):
        return DRAW
    if "checkmate" in text:
        return "מט"
    if "resign" in text:
        return "כניעה"
    if "on time" in text:
        return f"{result} על הזמן" if result else termination
    if "abandon" in text:
        return "נטישה"
    return termination


def end_datetime(game):
    """EndTime (GMT) in local time, or None if missing."""
    m = re.match(r"(\d{1,2}):(\d{2})(?::\d{2})?(?:.*?([+-])(\d{2}):?(\d{2}))?", header(game, "EndTime"))
    if not m:
        return None
    day = header(game, "EndDate") or header(game, "UTCDate") or header(game, "Date")
    try:
        # The day only matters for daylight saving time and for crossing midnight.
        date = datetime.strptime(day.replace("-", "."), "%Y.%m.%d") if day else datetime.now()
        utc = date.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0, tzinfo=timezone.utc)
    except ValueError:
        return None
    if m[3]:
        offset = timedelta(hours=int(m[4]), minutes=int(m[5]))
        utc += -offset if m[3] == "+" else offset
    return utc.astimezone(LOCAL_TZ)


def start_datetime(game):
    """UTCDate + UTCTime in local time, or None if one of them is missing."""
    try:
        utc = datetime.strptime(f"{header(game, 'UTCDate').replace('-', '.')} {header(game, 'UTCTime')[:8]}",
                                "%Y.%m.%d %H:%M:%S")
    except ValueError:
        return None
    return utc.replace(tzinfo=timezone.utc).astimezone(LOCAL_TZ)


def game_datetime(game, now=None):
    """(local time, time_source): when the game ended, else when it started, else the time of this run."""
    for source, found in (("end", end_datetime(game)), ("start", start_datetime(game))):
        if found:
            return found, source
    return now or datetime.now(LOCAL_TZ), "run"


def opening_text(game, moves):
    if header(game, "Opening"):
        return " ".join(filter(None, [header(game, "ECO"), header(game, "Opening")]))
    first = moves[:6]
    return game.board().variation_san(first).replace(". ", ".") if first else ""


def clean_link(link):
    return link.strip().split("?")[0].rstrip("/")


def game_info(game, player, moves=None, now=None):
    """The columns that come from the PGN itself, without any analysis.

    now: the time of the run, for games without a time of their own.
    """
    color = player_color(game, player)
    me, opp = ("White", "Black") if color == chess.WHITE else ("Black", "White")
    result = result_text(game.headers.get("Result", "*"), color)
    when, source = game_datetime(game, now)
    date = header(game, "Date").replace(".", "-")
    if source == "start" or (source == "end" and header(game, "EndDate")):
        date = when.strftime("%Y-%m-%d")     # keep the date consistent with the local time
    return {
        "date": date,
        "result": result,
        "my_rating": header(game, f"{me}Elo"),
        "color": "לבן" if color == chess.WHITE else "שחור",
        "opening": opening_text(game, list(game.mainline_moves()) if moves is None else moves),
        "opponent": header(game, opp),
        "opponent_rating": header(game, f"{opp}Elo"),
        "termination": termination_text(header(game, "Termination"), result),
        "link": clean_link(header(game, "Link")),
        "time": when.strftime("%H:%M"),
        "time_source": source,
    }


@functools.lru_cache(maxsize=1)
def book_index():
    """The opening book, or an empty one if there is no usable data/repertoire.pgn."""
    if not os.path.exists(DEFAULT_BOOK):
        return {}
    try:
        return position_index(load_book())
    except (OSError, ValueError) as e:
        print(f"Opening book not used: {e}", file=sys.stderr)
        return {}


def report_row(report, now=None):
    row = game_info(report.game, report.player, report.moves, now)
    row.update(blunders=report.blunders, mistakes=report.mistake_count, inaccuracies=report.inaccuracies,
               mistake_type="", key_move=report.key_move, lesson="", missed_mates=report.missed_mates,
               max_eval=f"{report.max_eval / 100:.2f}", min_eval=f"{report.min_eval / 100:.2f}",
               errors=" | ".join(m.error_text for m in report.key_mistakes))
    row.update(zip(BOOK_COLUMNS, book_exit(book_index(), report.moves, report.color)))
    return row


# --- CSV ---

def row_key(row):
    """Identity of a game: its link, or date + opponent + result if it has none."""
    link = clean_link(row.get("link") or "")
    if link:
        # /game/123, /game/live/123 and /live/game/123 are the same Chess.com game
        m = re.search(r"chess\.com/.*?(\d+)$", link)
        return ("link", m[1] if m else link)
    return ("game", row.get("date"), (row.get("opponent") or "").lower(), row.get("result"))


def upgrade_csv(path):
    """Add the columns missing from a CSV of an earlier version, empty in the old rows. Keeps a copy in *.bak."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames not in OLD_COLUMNS:
            return
        rows = list(reader)
    backup, number = path + ".bak", 2
    while os.path.exists(backup):       # never replace the copy of an earlier upgrade
        backup, number = f"{path}.bak{number}", number + 1
    shutil.copy2(path, backup)
    with open(path + ".tmp", "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, COLUMNS, restval="")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(path + ".tmp", path)


def read_keys(path):
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return set()
    upgrade_csv(path)
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != COLUMNS:
            raise CsvFormatError(f"{path}: unexpected columns {reader.fieldnames}")
        return {row_key(row) for row in reader}


def append_row(path, row):
    """Append a row. Returns False if the game is already in the file."""
    if row_key(row) in read_keys(path):
        return False
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    needs_newline = False
    if not new:
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            needs_newline = f.read(1) not in b"\r\n"
    # The BOM (for Excel) belongs only at the start of the file.
    with open(path, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
        if needs_newline:
            f.write("\r\n")
        writer = csv.DictWriter(f, COLUMNS)
        if new:
            writer.writeheader()
        writer.writerow(row)
    return True


# --- CLI ---

def read_games(stream):
    while True:
        game = chess.pgn.read_game(stream)
        if game is None:
            return
        yield game


def print_report(report, row):
    print(f"{row['date']} vs {row['opponent']}: {row['result']} | ??: {report.blunders}  "
          f"?: {report.mistake_count}  ?!: {report.inaccuracies}")
    key = report.key_mistake
    print(f"  Key move: {key.move_text} (best: {key.best_san}, {key.eval_words})" if key else "  Key move: -")
    if report.missed_mates:
        print(f"  Missed mates: {report.missed_mates}")
        for m in report.mistakes:
            if m.missed_mate:
                note = f" ({m.mate_line_note})" if m.mate_line_note else ""
                print(f"    {m.move_text} ({m.eval_words})")
                print(f"      {m.mate_line_text}{note}")


def run(stream, player, time_limit, csv_path):
    reports, skipped = [], 0
    now = datetime.now(LOCAL_TZ)        # one time for all the games of this run
    keys = read_keys(csv_path)
    engine = open_engine()
    try:
        for number, game in enumerate(read_games(stream), 1):
            try:
                if game.errors:
                    raise ValueError(f"bad PGN: {game.errors[0]}")
                if row_key(game_info(game, player, now=now)) in keys:
                    print(f"Game {number}: already in {os.path.basename(csv_path)}, skipped")
                    skipped += 1
                    continue
                report = analyze_game(game, player, engine, time_limit)
            except chess.engine.EngineTerminatedError:
                raise
            except (ValueError, chess.engine.EngineError) as e:
                print(f"Game {number}: skipped, {e}")
                skipped += 1
                continue
            row = report_row(report, now)
            append_row(csv_path, row)
            keys.add(row_key(row))
            reports.append(report)
            print_report(report, row)
            sys.stdout.flush()
    finally:
        engine.close()

    results = [r.result for r in reports]
    average = sum(r.blunders for r in reports) / len(reports) if reports else 0
    print(f"\nGames: {len(reports)} (skipped {skipped}) | "
          f"W/L/D: {results.count(WIN)}/{results.count(LOSS)}/{results.count(DRAW)} | "
          f"Blunders per game: {average:.2f} | Missed mates: {sum(r.missed_mates for r in reports)}")
    return reports


def positive(value):
    number = float(value)
    if not number > 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("pgn", nargs="?", help="PGN file, may contain many games")
    source.add_argument("--clipboard", action="store_true", help="read the PGN from the clipboard")
    parser.add_argument("--player", default=DEFAULT_PLAYER)
    parser.add_argument("--time", type=positive, default=DEFAULT_TIME, help="seconds per position")
    parser.add_argument("--csv", default=DEFAULT_CSV)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")    # Hebrew output on a Windows console
    try:
        if args.clipboard:
            import pyperclip
            stream = io.StringIO(pyperclip.paste().strip())
        else:
            stream = open(args.pgn, encoding="utf-8-sig", errors="replace")
        with stream:
            run(stream, args.player, args.time, args.csv)
    except (OSError, CsvFormatError, chess.engine.EngineTerminatedError) as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
