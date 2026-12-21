# Task: add a game-report feature to ChessEngine

Context: `board.py` is a pygame analysis board (python-chess + local Stockfish, PGN paste with `V`).
Goal: analyze my own Chess.com games locally (no LLM), log each game to a CSV, and let me jump
between my mistakes on the board. My Chess.com username: `Amihai26`.

## 1. Refactor
- Create `engine_utils.py` with `get_engine_path()` (move the path logic out of `board.py`) and
  `open_engine()`. Use it in both `board.py` and the new module.

## 2. New module `game_report.py`

### Analysis (per game)
- For every ply: `engine.analyse(board, Limit(time=T))`, default `T=0.5` (CLI flag).
  Reuse the eval of position N+1 as the "before" eval of ply N+1, so there is one engine call per ply.
- Score from the mover's point of view, `score.pov(mover).score(mate_score=10000)`.
- `loss = eval_before - eval_after` (both from the mover's point of view).
- Labels: `??` if loss >= 250, `?` if loss >= 120, `?!` if loss >= 60.
- **Only count a `??` as a blunder if it changed the state of the game.** State from my point of view:
  `win` if eval >= +200, `lose` if eval <= -200, otherwise `equal`. If the state before and after is the
  same (already winning, or already lost), count the move as `?` and not as a blunder.
- `missed_mate`: the best move had a forced mate for me (`score.is_mate()` and mate > 0) and the move
  I played did not keep a mate. Count these separately.
- Only my moves are counted. Use the player name to decide my color.
- Key move = my move with the largest counted loss (blunders before mistakes). Format it like
  `17.c5?? (best: Kd1, +0.6 → -2.4)`; for Black use `17...`.
- Also save: `max_eval` (my best eval in the game) and `min_eval` (my worst).

### Headers → columns
Write to `games.csv` (encoding `utf-8-sig`, so Excel shows Hebrew), appending a row, in this order:
`date, result, my_rating, color, opening, blunders, mistakes, inaccuracies, key_move, lesson,
opponent, opponent_rating, termination, link, time, missed_mates, max_eval, min_eval`
- `result`: ניצחון / הפסד / תיקו (from Result + my color).
- `my_rating`: my Elo header. Note: on Chess.com this is the rating **after** the game.
- `color`: לבן / שחור.
- `opening`: `ECO` + `Opening` headers if present, otherwise the first 3 moves in SAN.
- `lesson`: leave empty (I fill it by hand).
- `termination`, from the Termination header: checkmate→מט, resignation→כניעה,
  "on time" (won/lost)→ניצחון על הזמן / הפסד על הזמן, abandoned→נטישה, drawn/repetition/
  agreement/insufficient/50-move→תיקו.
- `link`: Link header without `?move=...`.
- `time`: `EndTime` (GMT) converted to Asia/Jerusalem as HH:MM, blank if missing.
- Skip a game whose link is already in the CSV (no duplicates).

### CLI
```
python game_report.py games.pgn [--player Amihai26] [--time 0.5] [--csv games.csv]
python game_report.py --clipboard          # one PGN from the clipboard (pyperclip)
```
- The PGN file may hold many games (Chess.com export); loop over all of them.
- After each game print 3 lines: result + counts; key move; missed mates (if any).
- At the end print totals: games, W/L/D, avg blunders per game, missed mates.

### Public API (for board.py)
`analyze_game(game, player, engine, time_limit) -> GameReport` with a list of
`Mistake(ply, node, san, label, best_san, eval_before, eval_after, counted)`, where `node` is the
`chess.pgn` node **before** my move (so the board can show that position and the best-move arrow).

## 3. Changes in `board.py`
- Bug: in the `V` handler `game` is never updated. Set `game = g` there too.
- `R`: run `analyze_game` on the current game in a **background thread**, with its **own engine
  instance** (do not share the live-eval engine). Show "Analyzing..." in the sidebar while it runs.
- `N` / `P`: jump to the next / previous counted mistake of mine (`??`, `?` and missed mates).
  Set `node` to the position before the mistake and call `trigger_eval`.
- When standing on a mistake, show above the move list:
  `17.c5??  → best Kd1  (+0.6 → -2.4)`, in red for `??` and orange for `?`. Draw the best-move
  arrow from the report (not from the live eval) in a different color.
- Optional: `S` appends the game to `games.csv` (same writer as the CLI).

## 4. Repo housekeeping
- Add `stockfish-windows-x86-64-avx2/` and `engine/` to `.gitignore` and remove them from git
  (`git rm -r --cached`).
- Add a `README.md`: dependencies (`pygame python-chess pyperclip`), where to put Stockfish,
  keys (V, arrows, F, R, N, P, S) and the CLI.
- Add `requirements.txt`.

## 5. Test
Create `tests/sample.pgn` with this game (I'm Black). Expected: 1 counted blunder, key move
`26...a5??` with best `Ng5` (it forks the rook on f3 and the pawn on h3), result ניצחון,
termination ניצחון על הזמן.

```
[White "captainspiros28"]
[Black "Amihai26"]
[Result "0-1"]
[WhiteElo "1491"]
[BlackElo "1524"]
[Termination "Amihai26 won on time"]
[Link "https://www.chess.com/game/190182579634"]

1. d4 d5 2. c3 c5 3. e3 Nc6 4. Nf3 Bg4 5. Nbd2 Nf6 6. Qa4 Bd7 7. Qc2 e6 8. g3
Bd6 9. Bg2 O-O 10. O-O c4 11. Re1 Ng4 12. e4 f5 13. exf5 exf5 14. h3 Nh6 15. Ne5
Nxe5 16. Bxd5+ Nef7 17. Nxc4 Bc6 18. Bxc6 bxc6 19. Nxd6 Nxd6 20. Bxh6 gxh6 21.
Qb3+ Kh8 22. Qe6 Rg8 23. Qxh6 Qf8 24. Qf4 Ne4 25. Re3 Re8 26. Rf3 a5 27. Re1 Ng5
28. Rxe8 Qxe8 0-1
```
Exact counts of `?` and `?!` can vary with hardware and time; the blunder and the key move should not.
