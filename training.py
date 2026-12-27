"""Opening training inside the board window: choosing a line, checking my moves and drawing the side panel.

The same rules and the same files as trainer.py: the book is data/repertoire.pgn, and progress is in
data/progress.json. `Training` has no drawing code, and `Panel` draws it with pygame.
"""
import csv
import functools
import json
import os
import random
import re
import threading
import time
from datetime import date, datetime, timedelta

import chess
import pygame

from book import DEFAULT_BOOK, ME, load_book, position_id
from game_report import DEFAULT_CSV
from trainer import DATA_DIR, Judge, Store

DAY_MS = 86_400_000
GAPS = [0, 1, 3, 7, 16, 35]     # days until the next review, by the number of correct answers in a row
GOOD_ENOUGH = 20                # centipawns: a move this close to the book's move is not a mistake
MODES = {"smart": "חכם: יותר ממה שקשה לך", "rand": "אקראי: לפי היריבים", "err": "רק עמדות שטעית בהן"}
GROUPS = {"all": "הכול", "w": "כל הפתיחות בלבן", "b": "כל ההגנות בשחור"}
HINT = "רמז"
RECENT_DAYS = 14                # how far back mistakes from my games are used
GAME_SHARE = 0.5                # how many of the lines in the smart mode go to such a mistake


def now_ms():
    return int(time.time() * 1000)


def plain(san):
    return san.rstrip("+#")


def eval_text(cp):
    if abs(cp) >= 900:
        return "ניצחון" if cp > 0 else "הפסד"
    return "0.0" if abs(cp) < 5 else f"{cp / 100:+.1f}"


def options(chapter):
    """The chapter's first choices, also when it starts with my own move."""
    root = chapter["root"]
    return root if isinstance(root, list) else [{"r": root}]


def walk(item, path=()):
    """(item, moves before it) for each of my positions from `item` on."""
    yield item, path
    for option in item.get("k", []):
        yield from walk(option["r"], path + (item["m"], option["m"]))


def numbered(moves):
    return " ".join(f"{i // 2 + 1}.{m}" if i % 2 == 0 else m for i, m in enumerate(moves))


def game_mistakes(path, positions, book_moves):
    """{(white, position id): [(time, date, my move), ...]}: where I went wrong inside the book in recent games.

    A mistake is a `?` or `??` in a book position, or the move with which I left the book. `positions` is
    {(white, position id): [the moves before it, ...]}. The log does not keep the position where I left the
    book, so it is found by the first moves, the move number and the book's answer, if only one position fits.
    """
    found = {}
    first_day = (date.today() - timedelta(days=RECENT_DAYS)).isoformat()
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [row for row in csv.DictReader(f) if (row.get("date") or "") >= first_day]
    for row in rows:
        try:    # without a time, the game counts as the last thing that happened on that day
            when = datetime.strptime(f"{row['date']} {row.get('time') or '23:59'}", "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        white, mine = row.get("color") == "לבן", {}
        for fen, move in re.findall(r"FEN: ([^;]+); played: \d+\.+([^;\s]+)", row.get("errors") or ""):
            try:
                mine[position_id(chess.Board(fen))] = move.rstrip("?!")
            except ValueError:
                pass    # edited by hand
        left = re.match(r"(\d+)(\.+)(\S+)$", row.get("book_exit_move") or "")
        opening = [plain(m) for m in re.sub(r"\d+\.", "", row.get("opening") or "").split()]
        if left and row.get("book_exit_by") == ME and (row.get("opening") or "").startswith("1."):
            ply = 2 * int(left[1]) - (2 if left[2] == "." else 1)
            expected = {plain(m) for m in (row.get("book_expected_move") or "").split(" / ")}
            fits = {h for (side, h), paths in positions.items()
                    if side == white and book_moves[side, h] == expected
                    and any(len(p) == ply and [plain(m) for m in p[:len(opening)]] == opening[:ply] for p in paths)}
            if len(fits) == 1:
                mine.setdefault(fits.pop(), left[3])
        for h, move in mine.items():
            if (white, h) in positions and plain(move) not in book_moves[white, h]:
                found.setdefault((white, h), []).append((int(when.timestamp() * 1000), row["date"], move))
    return {key: sorted(games) for key, games in found.items()}


class Training:
    def __init__(self, folder=DATA_DIR, book_path=DEFAULT_BOOK, judge=None, games_path=DEFAULT_CSV):
        self.folder, self.book_path, self.games_path = folder, book_path, games_path
        self.game_mistakes, self.games_time = {}, None
        self.judge = judge or Judge()
        self.active = False
        self.chapters, self.book_time = [], None
        self.loading = None
        self.settings = {"ch": "all", "mode": "smart", "skip": False}
        self.settings_path = os.path.join(folder, "trainer_settings.json")
        try:
            with open(self.settings_path, encoding="utf-8") as f:
                saved = json.load(f)
            self.settings.update({k: v for k, v in saved.items() if k in self.settings})
        except (OSError, ValueError, AttributeError):
            pass    # the first time, or a damaged file: use the defaults
        if self.settings["mode"] not in MODES:
            self.settings["mode"] = "smart"
        self.store = None
        self.error = ""
        self._clear()

    def _clear(self):
        self.chapter, self.line, self.index = None, [], 0
        self.target = None      # the position from my games that this line was chosen for
        self.board = chess.Board()
        self.history = []       # (san, mine, wrong)
        self.log = []
        self.waiting = self.done = self.hinted = False
        self.tries = 0
        self.asked_at = 0
        self.step_at = None     # when the opponent's next move is played
        self.judging = None
        self.arrow = self.bad_square = self.selected = None
        self.bad_until = 0
        self.message = ("", "", "")     # kind ("", "ok" or "bad"), title, details

    @property
    def flipped(self):
        return self.chapter is not None and not self.chapter["w"]

    # --- opening and closing ---

    def open(self):
        self.active = True
        if self.loading:
            return
        try:
            changed = os.path.getmtime(self.book_path) != self.book_time
        except OSError:
            changed = True
        if self.chapters and not changed:
            self.asked_at = now_ms()    # time spent on the analysis board is not thinking time
            if not self.error:
                self.store = Store(self.folder)     # trainer.py may have saved something since
            self._load_games()      # a game may have been analyzed since
            return
        self._clear()
        self.message = ("", "טוען את הקווים...", "")
        job = {"done": threading.Event()}

        def load():
            try:
                job["time"] = os.path.getmtime(self.book_path)
                job["store"], job["chapters"] = Store(self.folder), load_book(self.book_path)
            except Exception as e:
                print(f"Opening book not loaded: {e!r}", flush=True)
                job["error"] = str(e)
            job["done"].set()

        self.loading = job
        threading.Thread(target=load, daemon=True).start()

    def close(self):
        self.active = False

    def _loaded(self):
        job, self.loading = self.loading, None
        if "error" in job or not job["chapters"]:
            self.chapters = []
            self.message = ("bad", "הקווים לא נטענו", job.get("error", "הקובץ ריק"))
            return
        self.chapters, self.store, self.book_time = job["chapters"], job["store"], job["time"]
        self.book_moves, self.positions, self.paths = {}, {}, {}
        for c in self.chapters:
            found = self.positions[c["id"]] = {}
            for option in options(c):
                for item, path in walk(option["r"], (option["m"],) if "m" in option else ()):
                    self.book_moves.setdefault((c["w"], item["h"]), set()).add(plain(item["m"]))
                    found.setdefault(item["h"], (path, item["m"]))
                    self.paths.setdefault((c["w"], item["h"]), []).append(path)
        self._load_games()
        if self.settings["ch"] not in GROUPS and self.settings["ch"] not in self.positions:
            self.settings["ch"] = "all"
        self.new_line()

    def _load_games(self):
        try:
            changed = os.path.getmtime(self.games_path), date.today(), self.book_time
            if changed == self.games_time:
                return
            self.games_time = changed
            self.game_mistakes = game_mistakes(self.games_path, self.paths, self.book_moves)
        except FileNotFoundError:
            self.game_mistakes = {}
        except (OSError, ValueError, csv.Error) as e:
            print(f"Games not used in training: {e!r}", flush=True)
            self.game_mistakes = {}

    def change(self, **settings):
        self.settings.update(settings)
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(self.settings, f)
        except OSError as e:
            print(f"Settings not saved: {e!r}", flush=True)
        self.new_line()

    # --- choosing a line ---

    def card(self, chapter, item):
        return self.store.state["cards"].get(chapter["id"], {}).get(item["h"])

    def is_error(self, chapter, item):
        card = self.card(chapter, item)
        return bool(card) and not card["s"]

    def need(self, chapter, item):
        card = self.card(chapter, item)
        if not card:
            return 1
        if not card["s"]:
            return 3
        return 1.6 if card["due"] <= now_ms() else 0.15

    def value(self, chapter, item):
        """How much there is to practise from `item` on: open mistakes, or the average need."""
        items = [i for i, _ in walk(item)]
        if self.settings["mode"] == "err":
            return sum(self.is_error(chapter, i) for i in items)
        return sum(self.need(chapter, i) for i in items) / len(items)

    def weight(self, chapter):
        if self.settings["mode"] == "rand":
            return chapter["g"]
        total = sum(self.value(chapter, o["r"]) for o in options(chapter))
        return total if self.settings["mode"] == "err" else chapter["g"] ** 0.7 * total

    def open_games(self, white, h):
        """My mistakes in this position in recent games, since the last time I answered it correctly here."""
        cards = [self.store.state["cards"].get(c["id"], {}).get(h) for c in self.chapters if c["w"] == white]
        known = max((card["t"] for card in cards if card and card["s"]), default=0)
        return [game for game in self.game_mistakes.get((white, h), []) if game[0] > known]

    def pool(self):
        choice = self.settings["ch"]
        if choice in GROUPS:
            return [c for c in self.chapters if choice == "all" or c["w"] == (choice == "w")]
        return [c for c in self.chapters if c["id"] == choice]

    @staticmethod
    def pick(choices, weight):
        weights = [weight(c) for c in choices]
        return random.choices(choices, weights)[0] if sum(weights) > 0 else random.choice(choices)

    def plan(self, chapter, target=None):
        """A random line, through the position `target` if given: [{"m": the opponent's move, "r": my answer}, ...]"""
        mode = self.settings["mode"]

        def weight(option):
            if mode == "rand":
                return option["p"]
            value = self.value(chapter, option["r"])
            return value if mode == "err" else option["p"] ** 0.6 * value

        line, choices = [], options(chapter)
        while choices:
            if target:
                choices = [o for o in choices if any(i["h"] == target for i, _ in walk(o["r"]))]
            option = choices[0] if "m" not in choices[0] else self.pick(choices, weight)
            line.append(option)
            if option["r"]["h"] == target:
                target = None
            choices = option["r"].get("k")
        if mode == "err":       # stop at the last open mistake
            while len(line) > 1 and not self.is_error(chapter, line[-1]["r"]):
                line.pop()
        return line

    def new_line(self):
        if not self.chapters:
            return
        pool = self.pool()
        if self.settings["mode"] == "err":
            pool = [c for c in pool if self.weight(c) > 0]
            if not pool:
                self._clear()
                self.done = True
                self.message = ("ok", "אין טעויות פתוחות", "תרגל קצת במצב חכם, והעמדות שתטעה בהן יופיעו כאן.")
                return
        if self.settings["mode"] == "smart" and random.random() < GAME_SHARE:
            targets = [(c, h, len(games)) for c in pool for h in self.positions[c["id"]]
                       for games in [self.open_games(c["w"], h)] if games]
            if targets:
                chapter, h, _ = self.pick(targets, lambda t: t[2])
                return self.start(chapter, self.plan(chapter, h), h)
        chapter = self.pick(pool, self.weight)
        self.start(chapter, self.plan(chapter))

    def again(self):
        if self.line:
            self.start(self.chapter, self.line, self.target)

    def start(self, chapter, line, target=None):
        self._clear()
        self.chapter, self.line, self.target = chapter, line, target
        self._step()

    # --- playing ---

    def _push(self, san, mine=False, wrong=False):
        move = self.board.parse_san(san)
        self.history.append((self.board.san(move), mine, wrong))
        self.board.push(move)

    def _step(self):
        if self.index >= len(self.line):
            return self._end()
        option = self.line[self.index]
        if "m" not in option:
            return self._ask()
        quick = self.settings["skip"] and option["r"].get("f")
        self.step_at = now_ms() + (120 if quick else 450 if self.index else 300)

    def _ask(self):
        option = self.line[self.index]
        item = option["r"]
        self.tries, self.hinted = 0, False
        if self.settings["skip"] and item.get("f") and item["h"] != self.target:
            self._push(item["m"], mine=True)
            self.index += 1
            return self._step()
        self.asked_at, self.waiting = now_ms(), True
        title = f"{self.history[-1][0]}. תורך" if self.history else "אתה לבן. תורך"
        self.message = ("", title, "היריב טעה. נצל את זה." if option.get("n") and self.index else "")

    def tick(self):
        """Called on every frame: everything that happens without a click."""
        if self.loading:
            if self.loading["done"].is_set():
                self._loaded()
            return
        if self.bad_square is not None and now_ms() >= self.bad_until:
            self.bad_square = None
        if self.step_at and now_ms() >= self.step_at:
            self.step_at = None
            self._push(self.line[self.index]["m"])
            self._ask()
        if self.judging and self.judging["done"].is_set():
            job, self.judging = self.judging, None
            self.waiting = True
            self._judged(job["move"], job["ms"], job.get("scores"))

    def click(self, square):
        """The same two clicks as on the analysis board."""
        if not self.waiting:
            return
        piece = self.board.piece_at(square)
        if piece and piece.color == self.board.turn:
            self.selected = None if square == self.selected else square
            return
        if self.selected is None:
            return
        book = self.board.parse_san(self.line[self.index]["r"]["m"])
        start, self.selected = self.selected, None
        candidates = [chess.Move(start, square), chess.Move(start, square, promotion=chess.QUEEN)]
        if (book.from_square, book.to_square) == (start, square):
            candidates.insert(0, book)      # also a promotion to another piece
        move = next((m for m in candidates if m in self.board.legal_moves), None)
        if move:
            self.answer(move)

    def answer(self, move):
        item = self.line[self.index]["r"]
        san = self.board.san(move)
        if plain(san) == plain(item["m"]):
            return self._correct(item)
        if plain(san) in self.book_moves[self.chapter["w"], item["h"]]:
            self.message = ("", f"{san} גם בפתיחות שלך",
                            f"אבל עכשיו מתרגלים קו אחר: {self.chapter['t']}. נסה שוב.")
            return
        ms = self._elapsed()
        if self.tries:
            return self._wrong(move, None)
        job = self.judging = {"done": threading.Event(), "move": move, "ms": ms}
        self.waiting = False
        self.message = ("", "בודק...", "")
        fen = self.board.fen()

        def judge():
            try:
                job["scores"] = self.judge.compare(fen, san, item["m"])
            except Exception as e:      # without the engine, any other move is a mistake
                print(f"Move not judged: {e!r}", flush=True)
            job["done"].set()

        threading.Thread(target=judge, daemon=True).start()

    def _elapsed(self):
        return min(now_ms() - self.asked_at, 600_000)

    def _record(self, ok, ms, played):
        item = self.line[self.index]["r"]
        self.log.append({"h": item["h"], "ok": ok, "ms": ms, "played": played, "best": item["m"],
                         "path": " ".join(san for san, _, _ in self.history)})

    def _judged(self, move, ms, scores):
        san = self.board.san(move)
        if scores and scores["best"] - scores["played"] <= GOOD_ENOUGH:
            self.asked_at = now_ms()
            self.message = ("ok", f"{san} מהלך טוב", "לפי Stockfish הוא טוב כמעט כמו המהלך בקובץ, או יותר. "
                                                     "נסה למצוא את המהלך מהקובץ.")
            return
        self._record(0, ms, san)
        self._wrong(move, scores)

    def _wrong(self, move, scores):
        item = self.line[self.index]["r"]
        san = self.board.san(move)
        self.tries += 1
        self.bad_square, self.bad_until = move.to_square, now_ms() + 900
        self.arrow = self.board.parse_san(item["m"])
        details = []
        if scores:
            details.append(f"{san} שווה {eval_text(scores['played'])}, והמהלך הנכון {eval_text(scores['best'])}.")
        games = self.game_mistakes.get((self.chapter["w"], item["h"]))
        if games:
            details.append(self.game_text(games))
        elif item.get("u"):
            details.append(f"במשחקים שלך: {item['u']}.")
        details.append("שחק אותו כדי להמשיך.")
        self.message = ("bad", f"לא {san}. המהלך הוא {item['m']}", " ".join(details))

    @staticmethod
    def game_text(games):
        _, day, move = games[-1]
        return f"במשחק מ-{int(day[8:])}.{int(day[5:7])} שיחקת כאן {move}."

    def _correct(self, item):
        if not self.tries:
            self._record(0 if self.hinted else 1, self._elapsed(), HINT if self.hinted else "")
            self.message = ("ok", f"{item['m']} נכון",
                            "קו של Gotham. המנוע מעדיף כאן מהלך אחר בהפרש קטן." if item.get("g") else "")
        self.waiting = False
        self.arrow = self.bad_square = None
        self._push(item["m"], mine=True, wrong=bool(self.tries or self.hinted))
        self.index += 1
        self._step()

    def hint(self):
        if self.waiting:
            self.hinted = True
            self.selected = self.board.parse_san(self.line[self.index]["r"]["m"]).from_square
            self.message = ("", "רמז: זה הכלי", "המהלך ייספר כלא ידוע, כדי שיחזור בקרוב.")

    def _end(self):
        self.done, self.waiting = True, False
        now, count, correct = now_ms(), len(self.log), sum(entry["ok"] for entry in self.log)
        known = self.store.state["cards"].get(self.chapter["id"], {})
        cards, new, new_ok = {}, 0, 0
        for entry in self.log:
            old = cards.get(entry["h"]) or known.get(entry["h"])
            if not old:
                new, new_ok = new + 1, new_ok + entry["ok"]
                old = {"n": 0, "ok": 0, "s": 0, "due": 0, "bad": ""}
            streak = 0
            if entry["ok"]:     # a review before its time does not count, except at the beginning
                streak = min(old["s"] + (1 if old["due"] <= now or old["s"] < 2 else 0), 5)
            cards[entry["h"]] = {"n": old["n"] + 1, "ok": old["ok"] + entry["ok"], "s": streak,
                                 "due": now + GAPS[streak] * DAY_MS, "t": now,
                                 "bad": old["bad"] if entry["ok"] else entry["played"]}
        self.error = ""
        try:
            self.store.add_line({"ch": self.chapter["id"], "t": now, "day": date.today().isoformat(),
                                 "add": {"n": count, "ok": correct, "lines": 1, "nw": new, "nwok": new_ok},
                                 "cards": cards, "moves": self.log})
        except OSError as e:
            print(f"Progress not saved: {e!r}", flush=True)
            self.error = "השמירה נכשלה"
        last = self.line[-1]["r"]
        details = [f"{self.chapter['t']}."]
        if "e" in last:
            details.append(f"הערכה בסוף: {eval_text(last['e'])} לך.")
        if last.get("t"):
            details.append(f"{last['t']}.")
        games = self.target and self.game_mistakes.get((self.chapter["w"], self.target))
        if games:
            before = next(numbered(self.positions[self.chapter["id"]][o["r"]["h"]][0]) for o in self.line
                          if o["r"]["h"] == self.target)
            details.append(f"הקו נבחר בגלל טעות במשחק. אחרי {before}:" if before else "הקו נבחר בגלל טעות במשחק.")
            details.append(self.game_text(games))
        self.message = ("ok" if correct == count else "",
                        "קו מושלם" if correct == count else f"{correct} מתוך {count} נכון", " ".join(details))

    # --- statistics ---

    def stats(self):
        cards, days, now = self.store.state["cards"], self.store.state["days"], now_ms()
        rows, weak = [], []
        seen = due = 0
        for c in self.chapters:
            mine = cards.get(c["id"], {})
            found = [(h, mine[h]) for h in self.positions[c["id"]] if h in mine]
            seen += len(found)
            due += sum(card["due"] <= now for _, card in found)
            rows.append({"chapter": c, "known": sum(card["s"] >= 2 for _, card in found),
                         "bad": sum(not card["s"] for _, card in found), "total": len(self.positions[c["id"]])})
            weak += [(card, *self.positions[c["id"]][h]) for h, card in found if card["n"] > card["ok"]]
        weak.sort(key=lambda w: (w[0]["s"] > 0, w[0]["ok"] - w[0]["n"]))
        answers = sum(d.get("n", 0) for d in days.values())
        correct = sum(d.get("ok", 0) for d in days.values())
        return {"rows": rows, "weak": weak, "seen": seen, "due": due,
                "known": sum(r["known"] for r in rows), "total": sum(r["total"] for r in rows),
                "accuracy": round(100 * correct / answers) if answers else None,
                "lines": sum(d.get("lines", 0) for d in days.values()),
                "days": [(day, round(100 * d["ok"] / d["n"]) if d.get("n") else 0)
                         for day, d in sorted(days.items())[-10:]]}


# --- drawing ---

LTR_RUN = re.compile(r"((?:(?<![א-ת])[+-])?[A-Za-z0-9](?:[^א-ת]*[A-Za-z0-9])?[+#%]*)")
MIRROR = str.maketrans("()[]", ")(][")


def visual(text):
    """pygame draws letters from left to right, so Hebrew is reversed here, but not the moves and numbers in it."""
    if not re.search("[א-ת]", text):
        return text
    parts = LTR_RUN.split(text)     # the odd parts are the runs that stay as they are
    return "".join(p if i % 2 else p[::-1].translate(MIRROR) for i, p in reversed(list(enumerate(parts))))


@functools.lru_cache(maxsize=32)
def get_font(size, bold=False):
    return pygame.font.SysFont("Arial", size, bold)


INK, MUTED = (225, 225, 225), (150, 150, 150)
OK, BAD, ACCENT = (95, 200, 120), (255, 130, 85), (150, 95, 170)
PANEL, BUTTON = (45, 45, 45), (75, 75, 75)


class Panel:
    """Draws the side panel and the progress page, and remembers where the buttons are."""
    def __init__(self, training):
        self.training = training
        self.show_progress = False
        self.stats = None
        self.buttons = []

    def click(self, pos):
        """True if the click was on a button or on the progress page, so it is not a move."""
        for rect, action in reversed(self.buttons):
            if rect.collidepoint(pos):
                action()
                return True
        return self.show_progress

    def toggle_progress(self):
        if self.training.chapters:
            self.show_progress = not self.show_progress
            self.stats = self.training.stats()

    def choose(self, choice):
        self.show_progress = False
        self.training.change(ch=choice)

    def key(self, key):
        if key in (pygame.K_SPACE, pygame.K_RETURN): self.new_line()
        if key == pygame.K_a: self.again()
        if key == pygame.K_h and not self.show_progress: self.training.hint()
        if key == pygame.K_g: self.toggle_progress()

    def new_line(self):
        self.show_progress = False
        self.training.new_line()

    def again(self):
        self.show_progress = False
        self.training.again()

    def text(self, screen, text, size, color, right, y, bold=False, left=None):
        """One line, aligned to `right`, or to `left` if it is given. Cut if there is no room."""
        font = get_font(size, bold)
        if left is not None and right is not None and font.size(text)[0] > right - left:
            while text and font.size(text + "...")[0] > right - left:
                text = text[:-1]
            text += "..."
        image = font.render(visual(text), True, color)
        hebrew = re.search("[א-ת]", text) or left is None
        screen.blit(image, (right - image.get_width() if hebrew else left, y))

    def paragraph(self, screen, text, size, color, left, right, y, bold=False):
        font, line = get_font(size, bold), ""
        for word in text.split() + [None]:
            joined = f"{line} {word}" if line else word
            if word is None or (line and font.size(joined)[0] > right - left):
                if line:
                    self.text(screen, line, size, color, right, y, bold)
                    y += font.get_linesize()
                line = word
            else:
                line = joined
        return y

    def button(self, screen, rect, text, action, size, color=BUTTON):
        pygame.draw.rect(screen, color, rect, border_radius=5)
        font = get_font(size)
        while text and font.size(text)[0] > rect.width - 8:
            text = text[:-1]
        image = font.render(visual(text), True, INK)
        screen.blit(image, image.get_rect(center=rect.center))
        self.buttons.append((rect, action))

    def draw(self, screen, x, board_rect):
        self.buttons = []
        width, height = screen.get_width() - x, screen.get_height()
        t, u = self.training, height / 700
        pygame.draw.rect(screen, PANEL, (x, 0, width, height))
        left, right = x + int(14 * u), x + min(width, int(280 * u)) - int(14 * u)
        small, normal, big = max(8, int(14 * u)), max(9, int(16 * u)), max(10, int(21 * u))

        kind, title, details = t.message
        y = self.paragraph(screen, title, big, {"ok": OK, "bad": BAD}.get(kind, INK), left, right, int(14 * u), True)
        y = self.paragraph(screen, details, normal, INK, left, right, y + int(4 * u))
        if t.error:
            y = self.paragraph(screen, t.error, normal, BAD, left, right, y)
        row = int(34 * u)
        controls = height - 6 * row - int(8 * u)
        self.draw_moves(screen, left, right, y + int(12 * u), controls - int(10 * u), normal)

        def line(i, *items):
            gap = int(6 * u)
            w = (right - left - gap * (len(items) - 1)) // len(items)
            for j, (text, action, color) in enumerate(items):      # the first one is on the right
                rect = pygame.Rect(right - w - j * (w + gap), controls + i * row, w, row - gap)
                self.button(screen, rect, text, action, small, color)

        line(0, ("קו חדש", self.new_line, ACCENT), ("שוב", self.again, BUTTON), (HINT, t.hint, BUTTON))
        choice = t.settings["ch"]
        name = GROUPS.get(choice) or next((c["t"] for c in t.chapters if c["id"] == choice), "")
        line(1, (f"מה לתרגל: {name}", self.toggle_progress, BUTTON))
        modes = list(MODES)
        following = modes[(modes.index(t.settings["mode"]) + 1) % len(modes)]
        line(2, (MODES[t.settings["mode"]], lambda: t.change(mode=following), BUTTON))
        box = pygame.Rect(right - int(18 * u), controls + 3 * row + int(5 * u), int(18 * u), int(18 * u))
        pygame.draw.rect(screen, MUTED, box, 2)
        if t.settings["skip"]:
            pygame.draw.rect(screen, (0, 200, 0), box.inflate(-box.width // 2, -box.width // 2))
        self.text(screen, "לדלג על מהלכי הפתיחה הקבועים", small, INK, box.left - int(8 * u), box.top)
        self.buttons.append((pygame.Rect(left, box.top, right - left, box.height),
                             lambda: t.change(skip=not t.settings["skip"])))
        line(4, ("ההתקדמות שלך (G)", self.toggle_progress, BUTTON))
        line(5, ("חזרה ללוח (T)", t.close, BUTTON))
        if self.show_progress:
            self.draw_progress(screen, board_rect, u)

    def draw_moves(self, screen, left, right, top, bottom, size):
        font = get_font(size)
        bold = get_font(size, True)
        lines, x = [[]], left
        for i, (san, mine, wrong) in enumerate(self.training.history):
            text = f"{i // 2 + 1}.{san} " if i % 2 == 0 else f"{san} "
            w = (bold if mine else font).size(text)[0]
            if x + w > right and lines[-1]:
                lines.append([])
                x = left
            lines[-1].append((x, text, mine, wrong))
            x += w
        height = font.get_linesize() + 3
        for n, parts in enumerate(lines[-max(1, (bottom - top) // height):]):
            for x, text, mine, wrong in parts:
                image = (bold if mine else font).render(text, True, BAD if wrong else INK if mine else MUTED)
                screen.blit(image, (x, top + n * height))

    def draw_progress(self, screen, area, u):
        """Replaces the board: totals, all the chapters (a click chooses one), days and the hardest positions."""
        t, s = self.training, self.stats
        pygame.draw.rect(screen, (36, 36, 36), area)
        pad, small, normal = int(14 * u), max(8, int(13 * u)), max(9, int(16 * u))
        left, right = area.left + pad, area.right - pad
        totals = [(f"{s['known']}/{s['total']}", "עמדות שאתה יודע"), (str(s["seen"]), "עמדות שראית"),
                  (str(s["due"]), "לחזרה עכשיו"), ("-" if s["accuracy"] is None else f"{s['accuracy']}%", "דיוק"),
                  (str(s["lines"]), "קווים ששיחקת")]
        cell = (right - left) // len(totals)
        for i, (number, label) in enumerate(totals):
            edge = right - i * cell
            self.text(screen, number, int(24 * u), (200, 165, 215), edge, area.top + int(8 * u), True)
            self.text(screen, label, small, MUTED, edge, area.top + int(36 * u))

        top, row = area.top + int(62 * u), int(25 * u)
        column = (right - left - pad) // 2
        for i, white in enumerate((True, False)):
            edge = right - i * (column + pad)
            entries = [("w" if white else "b", GROUPS["w" if white else "b"], None)]
            entries += [(r["chapter"]["id"], r["chapter"]["t"], r) for r in s["rows"] if r["chapter"]["w"] == white]
            if white:
                entries.insert(0, ("all", GROUPS["all"], None))
            for n, (choice, name, r) in enumerate(entries):
                rect = pygame.Rect(edge - column, top + n * row, column, row - 2)
                if choice == t.settings["ch"]:
                    pygame.draw.rect(screen, (85, 60, 95), rect, border_radius=4)
                self.buttons.append((rect, functools.partial(self.choose, choice)))
                self.text(screen, name, small, INK, rect.right - 4, rect.top + 1, r is None)
                if r:
                    count = get_font(small).render(f"{r['known']}/{r['total']}", True, MUTED)
                    screen.blit(count, (rect.left + 4, rect.top + 1))
                    bar = pygame.Rect(rect.left + 4, rect.bottom - int(5 * u), rect.width - 8, max(2, int(3 * u)))
                    pygame.draw.rect(screen, (65, 65, 65), bar)
                    known, bad = (bar.width * r[k] // r["total"] for k in ("known", "bad"))
                    pygame.draw.rect(screen, OK, (bar.right - known, bar.top, known, bar.height))
                    pygame.draw.rect(screen, BAD, (bar.right - known - bad, bar.top, bad, bar.height))

        top += int(19.5 * row)
        self.text(screen, "העמדות הקשות ביותר", normal, INK, right, top, True)
        y = top + int(23 * u)
        for card, path, best in s["weak"][:4]:
            wrong = f", שיחקת {card['bad']}" if card["bad"] and card["bad"] != HINT else ""
            self.text(screen, f"הנכון: {best}{wrong}. טעויות: {card['n'] - card['ok']} מתוך {card['n']}", small, BAD,
                      right, y, left=right - column)
            y += int(14 * u)
            self.text(screen, numbered(path) or "עמדת הפתיחה", small, MUTED, right, y, left=right - column)
            y += int(17 * u)
        if not s["weak"]:
            self.text(screen, "עדיין אין טעויות.", small, MUTED, right, y)

        edge = left + column
        self.text(screen, "דיוק בניסיון ראשון, לפי יום", normal, INK, edge, top, True)
        base, w = area.bottom - int(20 * u), column // 10
        room = base - top - int(42 * u)
        for i, (day, percent) in enumerate(s["days"]):
            tall = max(1, room * percent // 100)
            pygame.draw.rect(screen, ACCENT, (left + i * w + 3, base - tall, w - 6, tall))
            label = get_font(max(8, int(10 * u)))
            image = label.render(f"{percent}%", True, INK)
            screen.blit(image, image.get_rect(midbottom=(left + i * w + w // 2, base - tall - 1)))
            image = label.render(f"{int(day[8:])}.{int(day[5:7])}", True, MUTED)
            screen.blit(image, image.get_rect(midtop=(left + i * w + w // 2, base + 3)))
