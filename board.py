import pygame
import chess
import chess.pgn
import io
import os
import sys
import pyperclip
import ctypes
import chess.engine
import math
import threading

# תיקון רזולוציה למסכי DPI גבוה (Windows)
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

# הגדרות עיצוב ויחסים
WINDOW_HEIGHT = 700
SIDEBAR_WIDTH_RATIO = 0.3
BAR_WIDTH_RATIO = 0.05
COLORS = [pygame.Color("#FFFFFF"), pygame.Color("#E0E0E0")]
IMAGES = {}


def load_images(sq_size):
    """טוען ומתאים את גודל הכלים לרזולוציה הנוכחית"""
    pieces = ['wp', 'wr', 'wn', 'wb', 'wq', 'wk', 'bp', 'br', 'bn', 'bb', 'bq', 'bk']
    size = int(sq_size)
    for piece in pieces:
        img = pygame.image.load(f"images/{piece}.png")
        IMAGES[piece] = pygame.transform.smoothscale(img, (size, size))


def draw_board(screen, sq_size, offset_x):
    for r in range(8):
        for c in range(8):
            color = COLORS[((r + c) % 2)]
            rect = pygame.Rect(offset_x + c * sq_size, r * sq_size, sq_size, sq_size)
            pygame.draw.rect(screen, color, rect)
            pygame.draw.rect(screen, (220, 220, 220), rect, 1)


def draw_coordinates(screen, sq_size, offset_x):
    font = pygame.font.SysFont("Arial", int(sq_size * 0.18), bold=True)
    color = (150, 150, 150)
    for r in range(8):
        txt = font.render(str(8 - r), True, color)
        screen.blit(txt, (offset_x + 2, r * sq_size + 2))
    for c in range(8):
        txt = font.render(chess.FILE_NAMES[c], True, color)
        screen.blit(txt, (offset_x + c * sq_size + sq_size - 12, sq_size * 8 - 18))


def draw_influence_and_threats(screen, board, sq_size, offset_x):
    C_WHITE, C_BLACK = (100, 149, 237), (240, 128, 128)
    for square in chess.SQUARES:
        rank, file = chess.square_rank(square), chess.square_file(square)
        x, y = offset_x + file * sq_size, (7 - rank) * sq_size
        num_w = len(board.attackers(chess.WHITE, square))
        num_b = len(board.attackers(chess.BLACK, square))

        if num_w > 0:
            size = min(12 + (num_w * 6), sq_size // 2)
            s = pygame.Surface((sq_size, sq_size), pygame.SRCALPHA)
            pygame.draw.polygon(s, (*C_WHITE, 160), [(sq_size, 0), (sq_size - size, 0), (sq_size, size)])
            screen.blit(s, (x, y))
            if num_w > 1:
                f = pygame.font.SysFont("Arial", int(sq_size * 0.15), True)
                screen.blit(f.render(str(num_w), True, (50, 50, 50)), (x + sq_size - 12, y + 1))

        if num_b > 0:
            size = min(12 + (num_b * 6), sq_size // 2)
            s = pygame.Surface((sq_size, sq_size), pygame.SRCALPHA)
            pygame.draw.polygon(s, (*C_BLACK, 160), [(0, sq_size), (size, sq_size), (0, sq_size - size)])
            screen.blit(s, (x, y))
            if num_b > 1:
                f = pygame.font.SysFont("Arial", int(sq_size * 0.15), True)
                screen.blit(f.render(str(num_b), True, (50, 50, 50)), (x + 3, y + sq_size - 14))

        piece = board.piece_at(square)
        if piece and board.is_attacked_by(not piece.color, square):
            is_prot = board.is_attacked_by(piece.color, square)
            t_color = (220, 20, 60) if not is_prot else (255, 140, 0)
            pygame.draw.rect(screen, t_color, (x, y, sq_size, sq_size), 3 if not is_prot else 2)


def draw_best_move_arrow(screen, board, best_move, sq_size, offset_x):
    if not best_move: return

    def get_c(sq): return (offset_x + chess.square_file(sq) * sq_size + sq_size // 2,
                           (7 - chess.square_rank(sq)) * sq_size + sq_size // 2)

    p1, p2 = get_c(best_move.from_square), get_c(best_move.to_square)
    color = (0, 180, 0, 150)
    surf = pygame.Surface(screen.get_size(), pygame.SRCALPHA)
    pygame.draw.line(surf, color, p1, p2, 8)
    angle = math.atan2(p1[1] - p2[1], p2[0] - p1[0])
    a_size = 20
    head = [p2, (p2[0] + a_size * math.cos(angle + 2.6), p2[1] - a_size * math.sin(angle + 2.6)),
            (p2[0] + a_size * math.cos(angle - 2.6), p2[1] - a_size * math.sin(angle - 2.6))]
    pygame.draw.polygon(surf, color, head)
    screen.blit(surf, (0, 0))


def draw_move_list(screen, board, start_x, width, height):
    pygame.draw.rect(screen, (45, 45, 45), (start_x, 0, width, height))
    font = pygame.font.SysFont("Segoe UI", int(height * 0.025))
    temp_b = chess.Board()
    lines = []
    curr = ""
    for i, m in enumerate(board.move_stack):
        san = temp_b.san(m)
        temp_b.push(m)
        if i % 2 == 0:
            curr = f"{i // 2 + 1}. {san}"
        else:
            lines.append(curr + f" {san}"); curr = ""
    if curr: lines.append(curr)
    for idx, text in enumerate(lines[-22:]):
        txt_s = font.render(text, True, (200, 200, 200))
        screen.blit(txt_s, (start_x + 15, 15 + idx * (height // 25)))


def main():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    if sys.platform == "win32":
        engine_path = os.path.join(base_dir, "stockfish-windows-x86-64-avx2", "stockfish",
                                   "stockfish-windows-x86-64-avx2.exe")
    else:
        engine_path = os.path.join(base_dir, "engine", "stockfish")
    try:
        engine = chess.engine.SimpleEngine.popen_uci(engine_path)
    except Exception as e:
        return print(f"Engine Error: {engine_path}: {e!r}")

    pygame.init()
    is_fullscreen = False
    screen = pygame.display.set_mode((WINDOW_HEIGHT + int(WINDOW_HEIGHT * 0.4), WINDOW_HEIGHT), pygame.RESIZABLE)
    load_images(WINDOW_HEIGHT // 8)

    game = chess.pgn.Game()
    node = game
    board = node.board()
    ui_settings = {"Eval Bar": True, "Best Move": True, "Heat Map": True}
    score_val, best_move = 0.0, None
    last_move_time, move_delay = 0, 180
    selected_square = None
    eval_lock = threading.Lock()

    def trigger_eval(b):
        def bg():
            nonlocal score_val, best_move
            try:
                res = engine.analyse(b, chess.engine.Limit(time=0.15))
                s = res["score"].white()
                with eval_lock:
                    best_move = res.get("pv")[0] if res.get("pv") else None
                    score_val = (15.0 if s.mate() > 0 else -15.0) if s.is_mate() else s.score() / 100.0
            except:
                pass

        threading.Thread(target=bg, daemon=True).start()

    trigger_eval(board)

    running = True
    while running:
        win_w, win_h = screen.get_size()
        sq_size = win_h // 8
        board_w = sq_size * 8
        bar_w = int(win_h * BAR_WIDTH_RATIO) if ui_settings["Eval Bar"] else 0
        sidebar_w = int(win_h * SIDEBAR_WIDTH_RATIO)

        # חישוב מרכוז
        offset_x = (win_w - (bar_w + sidebar_w) - board_w) // 2
        offset_x = max(0, offset_x)

        for event in pygame.event.get():
            if event.type == pygame.QUIT: running = False
            if event.type == pygame.KEYDOWN:
                if event.key == pygame.K_f:
                    is_fullscreen = not is_fullscreen
                    screen = pygame.display.set_mode((0, 0),
                                                     pygame.FULLSCREEN) if is_fullscreen else pygame.display.set_mode(
                        (WINDOW_HEIGHT + 250, WINDOW_HEIGHT), pygame.RESIZABLE)
                    pygame.display.flip()
                    load_images(screen.get_height() // 8)
                if event.key == pygame.K_v:
                    try:
                        g = chess.pgn.read_game(io.StringIO(pyperclip.paste().strip()))
                        if g: node = g.end(); board = node.board(); trigger_eval(board)
                    except:
                        pass

            if event.type == pygame.MOUSEBUTTONDOWN:
                pos = pygame.mouse.get_pos()
                # לוגיקה צ'קבוקסים
                ui_start_x = offset_x + board_w + bar_w
                cb_y = win_h - 120
                for i, k in enumerate(ui_settings):
                    if pygame.Rect(ui_start_x + 20, cb_y + i * 35, 20, 20).collidepoint(pos):
                        ui_settings[k] = not ui_settings[k]

                # לוגיקה לוח
                if offset_x <= pos[0] < offset_x + board_w:
                    col, row = (pos[0] - offset_x) // sq_size, 7 - (pos[1] // sq_size)
                    sq = chess.square(col, row)
                    if selected_square is None:
                        if board.piece_at(sq): selected_square = sq
                    else:
                        m = chess.Move(selected_square, sq)
                        promo = chess.Move(selected_square, sq, promotion=chess.QUEEN)
                        target = m if m in board.legal_moves else (promo if promo in board.legal_moves else None)
                        if target:
                            node = node.add_main_variation(target)
                            board = node.board();
                            selected_square = None;
                            trigger_eval(board)
                        elif board.piece_at(sq) and board.piece_at(sq).color == board.turn:
                            selected_square = sq
                        else:
                            selected_square = None

        # דפדוף
        keys = pygame.key.get_pressed()
        if pygame.time.get_ticks() - last_move_time > move_delay:
            if keys[pygame.K_RIGHT] and node.next(): node = node.next(); board = node.board(); trigger_eval(
                board); last_move_time = pygame.time.get_ticks()
            if keys[pygame.K_LEFT] and node.parent: node = node.parent; board = node.board(); trigger_eval(
                board); last_move_time = pygame.time.get_ticks()

        # --- ציור ---
        screen.fill((30, 30, 30))
        draw_board(screen, sq_size, offset_x)
        draw_coordinates(screen, sq_size, offset_x)

        if board.move_stack:
            for s in [board.peek().from_square, board.peek().to_square]:
                r, c = 7 - chess.square_rank(s), chess.square_file(s)
                sf = pygame.Surface((sq_size, sq_size));
                sf.set_alpha(80);
                sf.fill((255, 255, 0));
                screen.blit(sf, (offset_x + c * sq_size, r * sq_size))

        if ui_settings["Heat Map"]: draw_influence_and_threats(screen, board, sq_size, offset_x)
        if ui_settings["Best Move"]: draw_best_move_arrow(screen, board, best_move, sq_size, offset_x)

        if selected_square is not None:
            r, c = 7 - chess.square_rank(selected_square), chess.square_file(selected_square)
            sf = pygame.Surface((sq_size, sq_size));
            sf.set_alpha(130);
            sf.fill((255, 255, 0));
            screen.blit(sf, (offset_x + c * sq_size, r * sq_size))

        for square in chess.SQUARES:
            piece = board.piece_at(square)
            if piece:
                name = f"{'w' if piece.color == chess.WHITE else 'b'}{piece.symbol().lower()}"
                r, c = 7 - chess.square_rank(square), chess.square_file(square)
                screen.blit(IMAGES[name], (offset_x + c * sq_size, r * sq_size))

        # UI Elements
        ui_x = offset_x + board_w
        if ui_settings["Eval Bar"]:
            pygame.draw.rect(screen, (20, 20, 20), (ui_x, 0, bar_w, win_h))
            chance = 1 / (1 + math.exp(-0.4 * score_val))
            pygame.draw.rect(screen, (240, 240, 240), (ui_x, win_h * (1 - chance), bar_w, win_h * chance))
            st = f"{score_val:+.1f}" if abs(score_val) < 10 else f"M{int(abs(score_val))}"
            txt = pygame.font.SysFont("Arial", int(win_h * 0.018), True).render(st, True, (120, 120, 120))
            screen.blit(txt, (ui_x + 2, win_h - 20))
            ui_x += bar_w

        draw_move_list(screen, board, ui_x, win_w - ui_x, win_h)

        # Checkboxes Draw
        cb_y = win_h - 120
        font_cb = pygame.font.SysFont("Arial", int(win_h * 0.02))
        for i, k in enumerate(ui_settings):
            r = pygame.Rect(ui_x + 20, cb_y + i * 35, 20, 20)
            pygame.draw.rect(screen, (100, 100, 100), r, 2)
            if ui_settings[k]: pygame.draw.rect(screen, (0, 200, 0), r.inflate(-10, -10))
            screen.blit(font_cb.render(k, True, (200, 200, 200)), (r.x + 30, r.y))

        pygame.display.flip()

    engine.quit();
    pygame.quit()


if __name__ == "__main__": main()