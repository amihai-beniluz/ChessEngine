"""My opening repertoire, read from a PGN with one chapter per opening.

The PGN is the only source: the trainer and the game report both read it. In a chapter, the first
move at each of my positions is the move to play, and the variations are the opponent's options.
"""
import hashlib
import os
import re

import chess
import chess.pgn

from engine_utils import BASE_DIR

DEFAULT_BOOK = os.path.join(BASE_DIR, "data", "repertoire.pgn")
NAGS = {chess.pgn.NAG_BLUNDER: "??", chess.pgn.NAG_MISTAKE: "?", chess.pgn.NAG_DUBIOUS_MOVE: "?!"}
ME, OPPONENT, LINE_END = "אני", "יריב", "סוף הקו"


def position_id(board):
    """The same position has the same id in every chapter and move order."""
    return hashlib.sha1(board.epd().encode()).hexdigest()[:8]


def _comment(node):
    """The node's comment. Newer versions of `chess` keep a list of comments instead of one text."""
    text = " ".join(node.comments) if hasattr(node, "comments") else node.comment
    return re.sub("[\u200e\u200f]", "", text)


def _my_move(node, color, trunk):
    """The answer at `node` (my turn) and everything after it, as JSON-ready data."""
    nxt = node.variations[0]
    item = {"h": position_id(node.board()), "m": nxt.san()}
    if nxt in trunk:
        item["f"] = 1
    note = _comment(nxt)
    score = re.search(r"(?:^|\. )([+-]?\d+\.\d|מט)$", note)
    if score:
        item["e"] = 999 if score[1] == "מט" else round(float(score[1]) * 100)
    if "הקו של Gotham" in note:
        item["g"] = 1
    mine = re.search(r"בתיעוד שלך: (.*?)(?:\. |$)", note)
    if mine:
        item["u"] = mine[1]
    follow = re.search(r"(ההמשך בפרק \d+|אותה עמדה כמו אחרי .*)$", note)
    if follow:
        item["t"] = follow[1]
    replies = _replies(nxt, color, trunk)
    if replies:
        item["k"] = replies
    return item


def _replies(node, color, trunk):
    """The opponent's options at `node` that have an answer of mine."""
    replies = []
    for child in node.variations:
        if not child.variations:
            continue
        percent = re.match(r"(\d+)%", _comment(child))
        reply = {"m": child.san(), "p": int(percent[1]) if percent else 100}
        nag = next((NAGS[n] for n in child.nags if n in NAGS), None)
        if nag:
            reply["n"] = nag
        reply["r"] = _my_move(child, color, trunk)
        replies.append(reply)
    return replies


def _chapter(game, number):
    color = chess.BLACK if game.headers.get("Orientation", "").lower() == "black" else chess.WHITE
    name = game.headers.get("Event", f"Chapter {number}")
    # The fixed opening moves end at the introduction, or at the first branch if there is none.
    end = next((n for n in game.mainline() if "בקובץ שלך" in _comment(n)), None)
    intro = _comment(end) if end else ""
    if end is None:
        end = game
        while len(end.variations) == 1:
            end = end.variations[0]
    trunk = set()
    while end.parent is not None:
        trunk.add(end)
        end = end.parent
    games = re.search(r"(\d+) משחקים", intro)
    root = _my_move(game, color, trunk) if color == chess.WHITE else _replies(game, color, trunk)
    return {"id": game.headers.get("ChapterId") or re.sub(r"\W+", "_", name),
            "n": number, "t": intro.split(". בקובץ")[0] if intro else name, "en": re.sub(r"^\d+ ", "", name),
            "w": color == chess.WHITE, "g": max(1, int(games[1])) if games else 1, "root": root}


def load_book(path=DEFAULT_BOOK):
    chapters = []
    with open(path, encoding="utf-8-sig") as f:
        while True:
            game = chess.pgn.read_game(f)
            if game is None:
                return chapters
            if game.errors:
                raise ValueError(f"{path}: chapter {len(chapters) + 1}: {game.errors[0]}")
            if game.variations:
                chapters.append(_chapter(game, len(chapters) + 1))


def position_index(chapters):
    """{(my color, position before the move): {moves in the book}}, for both sides' moves."""
    index = {}

    def add(board, white, san):
        index.setdefault((white, board.epd()), set()).add(board.parse_san(san))

    def mine(board, white, item):
        add(board, white, item["m"])
        board.push_san(item["m"])
        replies(board, white, item.get("k", []))
        board.pop()

    def replies(board, white, options):
        for option in options:
            add(board, white, option["m"])
            board.push_san(option["m"])
            mine(board, white, option["r"])
            board.pop()

    for chapter in chapters:
        walk = replies if isinstance(chapter["root"], list) else mine
        walk(chess.Board(), chapter["w"], chapter["root"])
    return index


def book_exit(index, moves, color):
    """(move, who, expected) for the first move after the game was last in the book.

    Positions are compared, so a game that comes back by another move order is still in the book.
    who is ME, OPPONENT, or LINE_END if the whole line was played.
    """
    board, last = chess.Board(), None
    for move in moves:
        known = index.get((color == chess.WHITE, board.epd()))
        if known:
            last = (board.copy(stack=False), move, known)
        board.push(move)
    if last is None:
        return "", "", ""
    board, move, known = last
    dots = "." if board.turn else "..."
    text = f"{board.fullmove_number}{dots}{board.san(move)}"
    if move in known:
        return text, LINE_END, ""
    return text, ME if board.turn == color else OPPONENT, " / ".join(sorted(board.san(m) for m in known))
