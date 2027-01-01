# ChessEngine

A pygame analysis board with a local Stockfish, plus a report that finds the mistakes in my
Chess.com games and logs every game to `games.csv`. The analysis runs locally.

## Setup

Python 3.9 or newer:

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

(The `chess` package is the current name of `python-chess`.)

### Stockfish

Stockfish is not in the repository. Put it here:

| System | Path |
| --- | --- |
| macOS / Linux | `engine/stockfish` |
| Windows | `stockfish-windows-x86-64-avx2\stockfish\stockfish-windows-x86-64-avx2.exe` |

Download it from <https://stockfishchess.org/download/>, or build Stockfish 18 from source
(this also downloads its neural networks):

```
git clone --depth 1 --branch sf_18 https://github.com/official-stockfish/Stockfish.git
cd Stockfish/src
make -j build ARCH=x86-64-bmi2      # Apple Silicon: ARCH=apple-silicon
mkdir -p /path/to/ChessEngine/engine
cp stockfish /path/to/ChessEngine/engine/
```

## Board

```
.venv/bin/python board.py
```

| Key | Action |
| --- | --- |
| click, click, or drag | Move a piece (kept as a side variation, so the game itself is not changed) |
| ← / → | Previous / next move |
| ↑ / ↓ | Start / end of the game |
| `V` | Load a PGN from the clipboard, replacing the current game, then analyze it and save it to `games.csv` |
| `B` or the Flip button | Flip the board |
| `R` | Analyze the loaded game again |
| `N` / `P` | Next / previous mistake of mine (`??`, `?`, missed mates) |
| `S` | Save again, if the automatic save failed |
| `U` or the Update button | Add the games missing from `games.csv`, see below |
| `F` | Fullscreen |
| `T` or the Train button | Opening training in the same window; `T` or `Esc` goes back to the game |

The letter keys also work when the keyboard is in Hebrew (`א` is `T`, and so on).

The board is shown from the side I played. Pasting another game, or closing the board, before the
analysis ends cancels it, and that game is not saved.

If the PGN has clock times, both clocks are shown next to the board for the current position, with the
time each player spent on their last move. The side to move is highlighted.

The Update button downloads my rapid games from the public Chess.com API, and analyzes and saves every one
played since the last update that is not in `games.csv`, in its place by time. The first update starts from the
first game in the table. This is the only part that uses the internet. It runs in the background, and if the
board is closed in the middle, the next update continues. The time of the last update is in `data/last_update.json`.

On a mistake, the purple arrow is the best move from the report. The green arrow is the live engine.

## Game report

```
.venv/bin/python game_report.py games.pgn [--player Amihai26] [--time 0.5] [--csv games.csv]
.venv/bin/python game_report.py --clipboard
```

A file may contain many games. Games already in the CSV are skipped.

- Evaluations are in pawns from my point of view, for both colors. In `max_eval` and `min_eval` a
  forced mate is close to ±100.
- `??` loses at least 2.5, `?` 1.2 and `?!` 0.6. A `??` that did not change the state of the game
  (winning from +2, losing from -2, otherwise equal) counts as `?`.
- A missed forced mate is counted in `missed_mates`, and as a blunder only if it changed the state. The
  text output and the board show it as `מט ב-4 ללבן` with the engine's whole line to the mate, or
  `רצף חלקי` if the engine gave only a part of it. The CSV keeps the short form, `+M4`.
- `time` is when the game ended, in Israel time. `time_source` says where it came from: `end` (`EndTime`),
  `start` (`UTCDate` and `UTCTime`, if there is no end time) or `run` (the time of the analysis, if the PGN
  has neither). It is empty in games from before this column.
- `errors` lists every counted `??` and `?` and every missed mate, separated by ` | `:
  `FEN: <position before my move>; played: 26...a5??; best: Ng5; reply: <opponent's best reply>; eval: +4.3 → +0.2; time: 2.0s; clock: 9:52`
  (`time` is how long I thought, `clock` is what I had left; `-` if the PGN has no clock times)
- `key_move` is the worst `??`, or the worst `?` if there is none. Evaluations are limited to ±10 when
  comparing, so a mistake in a lost position does not hide the one that mattered.
- `mistake_type` and `lesson` are left empty, to fill in by hand.

- `book_exit_move`, `book_exit_by` and `book_expected_move` say where the game left the opening book:
  the move, who played it (`אני` / `יריב`, or `סוף הקו` if the whole line was played), and the book's
  moves there. Positions are compared, not move orders.
- A CSV from before the book columns or `time_source` is upgraded before the next game is added, with a copy
  in `games.csv.bak` (or `.bak2` and so on, if there is one already); the old games stay empty there.

## Opening trainer

Press `T` on the board. It plays a random line from the book against me and corrects mistakes. A move that
is not in the book is checked with Stockfish; one that is at most 0.2 worse is not a mistake.

| Key | Action |
| --- | --- |
| `Space` / `A` | New line / the same line again |
| `H` | Hint: marks the piece, and the move counts as not known |
| `G` | Progress; a click on a chapter there practises only it |

In the smart mode, about half of the lines go to a book position where I went wrong in a game from the last
14 days (a `?` or `??`, or the move with which I left the book), until I answer it correctly in training.
The games come from `games.csv`.

The same trainer is also a local web page, without the mistakes from my games. Use one of them at a time, since both write the same files:

```
.venv/bin/python trainer.py [--book data/repertoire.pgn] [--port 8017]
```

- `data/repertoire.pgn` is the only source of lines. One game per chapter; `Orientation` is my color, the
  first move at each of my positions is the answer, and variations are the opponent's options. After an
  edit, leave the training and open it again, or refresh the page. Keep `ChapterId`, since progress is stored under it.
- `data/progress.json` is what I know in each position. `data/training_log.csv` has every answer.
- `data/` is not in git, since it holds personal results.

## Tests

```
.venv/bin/python -m unittest discover -s tests -v
```

The sample game runs on the real engine and takes about 30 seconds.
