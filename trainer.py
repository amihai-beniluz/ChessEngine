"""Opening trainer: a local page that plays my repertoire against me and corrects mistakes."""
import argparse
import csv
import json
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import chess
import chess.engine

from book import DEFAULT_BOOK, load_book
from engine_utils import BASE_DIR, open_engine

DATA_DIR = os.path.join(BASE_DIR, "data")
PAGE_DIR = os.path.join(BASE_DIR, "trainer")
JUDGE_TIME = 0.2        # seconds for each of the two moves that are compared
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".png": "image/png"}
LOG_COLUMNS = ["time", "day", "chapter", "position", "best", "played", "correct", "ms"]


class Store:
    """data/progress.json holds what I know now, data/training_log.csv every answer."""
    def __init__(self, folder=DATA_DIR):
        self.path = os.path.join(folder, "progress.json")
        self.log_path = os.path.join(folder, "training_log.csv")
        self.lock = threading.Lock()
        self.state = {"cards": {}, "days": {}}
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                self.state = json.load(f)

    def add_line(self, line):
        with self.lock:
            cards = self.state["cards"].setdefault(line["ch"], {})
            for key, card in line["cards"].items():
                if key not in cards or card["t"] >= cards[key]["t"]:
                    cards[key] = card
            day = self.state["days"].setdefault(line["day"], {})
            for key, value in line["add"].items():
                day[key] = day.get(key, 0) + value
            # Write to a second file first, so that a crash cannot leave half a file.
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.state, f, ensure_ascii=False)
            os.replace(self.path + ".tmp", self.path)
            new = not os.path.exists(self.log_path)
            with open(self.log_path, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
                writer = csv.writer(f)
                if new:
                    writer.writerow(LOG_COLUMNS)
                for m in line["moves"]:
                    writer.writerow([line["t"], line["day"], line["ch"], m["path"], m["best"], m["played"],
                                     m["ok"], m["ms"]])
            return self.state


class Judge:
    """Compares a move that is not in the book with the book's move."""
    def __init__(self):
        self.engine, self.lock = None, threading.Lock()

    def compare(self, fen, played, best):
        board = chess.Board(fen)
        moves = [board.parse_san(played), board.parse_san(best)]
        with self.lock:
            if self.engine is None:
                self.engine = open_engine()
            limit = chess.engine.Limit(time=JUDGE_TIME)
            try:
                scores = [self.engine.analyse(board, limit, root_moves=[m])["score"].pov(board.turn)
                          for m in moves]
            except chess.engine.EngineTerminatedError:
                self.engine = None
                raise
        return dict(zip(("played", "best"), (max(-999, min(999, s.score(mate_score=10000))) for s in scores)))

    def close(self):
        if self.engine:
            self.engine.close()


def make_handler(book_path, store, judge):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, body, kind="application/json; charset=utf-8"):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def allowed(self):
            """Only this page: other sites open in the browser must not reach the server."""
            host = self.headers.get("Host", "").rsplit(":", 1)[0]
            return host in ("127.0.0.1", "localhost")

        def do_GET(self):
            path = self.path.split("?")[0]
            if not self.allowed():
                return self.send(403, {})
            if path == "/api/book":
                try:
                    return self.send(200, load_book(book_path))     # read again, so edits show on refresh
                except (OSError, ValueError) as e:
                    return self.send(500, {"error": str(e)})
            if path == "/api/state":
                return self.send(200, store.state)
            folder, name = (os.path.join(BASE_DIR, "images"), path[8:]) if path.startswith("/images/") \
                else (PAGE_DIR, path[1:] or "index.html")
            kind = TYPES.get(os.path.splitext(name)[1])
            if not kind or name not in os.listdir(folder):
                return self.send(404, {})
            with open(os.path.join(folder, name), "rb") as f:
                self.send(200, f.read(), kind)

        def do_POST(self):
            if not self.allowed() or self.headers.get("Content-Type") != "application/json":
                return self.send(403, {})
            try:
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/line":
                    return self.send(200, store.add_line(data))
                if self.path == "/api/judge":
                    return self.send(200, judge.compare(data["fen"], data["played"], data["best"]))
                self.send(404, {})
            except (KeyError, TypeError, ValueError) as e:
                self.send(400, {"error": repr(e)})
            except (OSError, chess.engine.EngineError) as e:
                self.send(503, {"error": repr(e)})
    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--book", default=DEFAULT_BOOK, help="repertoire PGN")
    parser.add_argument("--port", type=int, default=8017)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    load_book(args.book)    # fail here, with a clear message, and not in the page
    judge = Judge()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args.book, Store(), judge))
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Opening trainer: {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        judge.close()


if __name__ == "__main__":
    main()
