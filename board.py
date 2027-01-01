import pygame
import chess
import chess.pgn
import io
import pyperclip
import ctypes
import chess.engine
import functools
import math
import threading

from engine_utils import get_engine_path, open_engine
from game_report import (DEFAULT_CSV, DEFAULT_PLAYER, DEFAULT_TIME, analyze_game, append_row,
                         clocks_at, format_clock, has_mate, mate_words, player_color, report_row)
from training import Panel, Training, visual
from update_games import Updater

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
IMAGES, ORIGINALS = {}, {}
LIVE_ARROW, REPORT_ARROW = (60, 160, 70, 190), (140, 70, 215, 200)
LABEL_COLORS = {"??": (235, 70, 70), "?": (255, 150, 40)}
MATE_LINE_COLOR = (200, 160, 245)
# כשהמקלדת בעברית: האות שעל אותו מקש -> המקש באנגלית
HEBREW_KEYS = {ord(hebrew): ord(english) for hebrew, english in zip("אכהנרמפדשיעו", "tfvbrnpsahgu")}


def load_images(sq_size):
    """מתאים את הכלים לגודל המשבצת הנוכחי, מתוך תמונות המקור שנטענות פעם אחת"""
    pieces = ['wp', 'wr', 'wn', 'wb', 'wq', 'wk', 'bp', 'br', 'bn', 'bb', 'bq', 'bk']
    for piece in pieces:
        if piece not in ORIGINALS:
            ORIGINALS[piece] = pygame.image.load(f"images/{piece}.png").convert_alpha()
        IMAGES[piece] = pygame.transform.smoothscale(ORIGINALS[piece], (sq_size, sq_size))


def draw_board(screen, sq_size, offset_x):
    for r in range(8):
        for c in range(8):
            color = COLORS[((r + c) % 2)]
            rect = pygame.Rect(offset_x + c * sq_size, r * sq_size, sq_size, sq_size)
            pygame.draw.rect(screen, color, rect)
            pygame.draw.rect(screen, (220, 220, 220), rect, 1)


def square_pos(square, sq_size, offset_x, flipped):
    """הפינה השמאלית-עליונה של משבצת על המסך"""
    col, row = chess.square_file(square), 7 - chess.square_rank(square)
    if flipped: col, row = 7 - col, 7 - row
    return offset_x + col * sq_size, row * sq_size


def square_at(pos, sq_size, offset_x, flipped):
    """המשבצת שמתחת לנקודה על המסך, או None"""
    col, row = (pos[0] - offset_x) // sq_size, pos[1] // sq_size
    if not (0 <= col < 8 and 0 <= row < 8): return None
    if flipped: col, row = 7 - col, 7 - row
    return chess.square(col, 7 - row)


def button_rect(ui_x, win_h, row):
    w = int(win_h * 0.115)
    return pygame.Rect(ui_x + int(win_h * SIDEBAR_WIDTH_RATIO) - w - 10, win_h - 122 + row * 35, w, 26)


def draw_coordinates(screen, sq_size, offset_x, flipped):
    font = pygame.font.SysFont("Arial", int(sq_size * 0.18), bold=True)
    color = (150, 150, 150)
    for r in range(8):
        txt = font.render(str(r + 1 if flipped else 8 - r), True, color)
        screen.blit(txt, (offset_x + 2, r * sq_size + 2))
    for c in range(8):
        txt = font.render(chess.FILE_NAMES[7 - c if flipped else c], True, color)
        screen.blit(txt, txt.get_rect(bottomright=(offset_x + (c + 1) * sq_size - 3, sq_size * 8 - 1)))


def draw_influence_and_threats(screen, board, sq_size, offset_x, flipped):
    C_WHITE, C_BLACK = (100, 149, 237), (240, 128, 128)
    for square in chess.SQUARES:
        x, y = square_pos(square, sq_size, offset_x, flipped)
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


@functools.lru_cache(maxsize=64)
def arrow_surface(dx, dy, sq_size, color):
    """חץ חלק כצורה אחת, ממרכז משבצת למרכז משבצת אחרת; מחזיר את המשטח ואת מיקום מרכז המוצא בו"""
    scale = 4  # מציירים בגדול ומקטינים, כדי שהקצוות יהיו חלקים
    pad = sq_size // 2
    w, h = abs(dx) + 2 * pad, abs(dy) + 2 * pad
    origin = (pad + max(0, -dx), pad + max(0, -dy))
    length = math.hypot(dx, dy)
    ux, uy = dx / length, dy / length

    def point(along, side):
        return ((origin[0] + ux * along - uy * side) * scale, (origin[1] + uy * along + ux * side) * scale)

    half, head_half, head_len = sq_size * 0.085, sq_size * 0.21, sq_size * 0.36
    start, tip = sq_size * 0.3, length + sq_size * 0.08
    neck = tip - head_len
    # רקע שקוף באותו צבע, כדי שלא תיווצר מסגרת כהה בהקטנה
    big = pygame.Surface((w * scale, h * scale), pygame.SRCALPHA)
    big.fill((*color[:3], 0))
    pygame.draw.circle(big, color, point(start, 0), half * scale)
    pygame.draw.polygon(big, color, [point(start, -half), point(neck, -half), point(neck, -head_half), point(tip, 0),
                                     point(neck, head_half), point(neck, half), point(start, half)])
    return pygame.transform.smoothscale(big, (w, h)), origin


def draw_best_move_arrow(screen, best_move, sq_size, offset_x, flipped, color=LIVE_ARROW):
    if not best_move: return
    x1, y1 = square_pos(best_move.from_square, sq_size, offset_x, flipped)
    x2, y2 = square_pos(best_move.to_square, sq_size, offset_x, flipped)
    if (x1, y1) == (x2, y2): return
    surf, origin = arrow_surface(x2 - x1, y2 - y1, sq_size, color)
    screen.blit(surf, (x1 + sq_size // 2 - origin[0], y1 + sq_size // 2 - origin[1]))


def draw_clock(screen, name, clock, active, rect):
    """שעון של שחקן אחד: שם, זמן המסע האחרון והזמן שנותר"""
    left, spent = clock
    bg, fg = ((235, 235, 235), (20, 20, 20)) if active else ((70, 70, 70), (210, 210, 210))
    pygame.draw.rect(screen, bg, rect, border_radius=6)
    big = pygame.font.SysFont("Arial", int(rect.height * 0.55), bold=True)
    small = pygame.font.SysFont("Arial", int(rect.height * 0.32))
    time_s = big.render(format_clock(left), True, fg)
    time_r = time_s.get_rect(midright=(rect.right - 8, rect.centery))
    screen.blit(time_s, time_r)
    room = time_r.left - rect.left - 14
    if small.size(name)[0] > room:
        while name and small.size(name + "...")[0] > room: name = name[:-1]
        name += "..."
    screen.blit(small.render(name, True, fg), (rect.left + 8, rect.top + int(rect.height * 0.12)))
    if spent is not None:
        screen.blit(small.render(f"move: {spent:.1f}s", True, fg), (rect.left + 8, rect.top + int(rect.height * 0.52)))


def draw_report_banner(screen, mistake, status, start_x, width, height, y):
    """מציג את הטעות הנוכחית ואת מצב הניתוח מעל רשימת המהלכים; מחזיר את ה-y שמתחתיהם"""
    font = pygame.font.SysFont("Arial", int(height * 0.024), bold=True)
    lines = []

    def add_wrapped(parts, color, gap):
        line = ""
        for part in parts:
            joined = f"{line}{gap}{part}" if line else part
            if line and font.size(joined)[0] > width - 30:
                lines.append((line, color))
                line = part
            else:
                line = joined
        lines.append((line, color))

    if mistake:
        color = LABEL_COLORS.get(mistake.label, LABEL_COLORS["?"])
        before, after = (visual(text) for text in mistake.eval_words.split(" → "))
        parts = [mistake.move_text, f"→ best {mistake.best_san}", f"({before}", f"→ {after})"]
        if mistake.missed_mate: parts.append("missed mate")
        add_wrapped(parts, color, "  ")
        if mistake.missed_mate:
            add_wrapped(mistake.mate_line_text.split(" "), MATE_LINE_COLOR, " ")
            if mistake.mate_line_note: lines.append((visual(mistake.mate_line_note), MATE_LINE_COLOR))
    lines += [(line, (120, 180, 255)) for line in status.splitlines()]
    for text, color in lines:
        screen.blit(font.render(text, True, color), (start_x + 15, y))
        y += font.get_linesize() + 2
    return y + 8 if lines else y


def draw_eval_text(screen, score_val, mate, x, width, win_h):
    """ההערכה בתחתית הסרגל; מט נכתב במילים, מילה בשורה אם אין מקום"""
    size = int(win_h * 0.018)
    font = pygame.font.SysFont("Arial", size, True)
    lines = [f"{score_val:+.1f}"]
    if mate:
        text, side = mate.rsplit(" ", 1)
        lines = [text, side]
        while size > 6 and max(font.size(visual(line))[0] for line in lines) > width - 2:
            size -= 1
            font = pygame.font.SysFont("Arial", size, True)
    y = win_h - 2 - len(lines) * font.get_linesize()
    for line in lines:
        image = font.render(visual(line), True, (120, 120, 120))
        screen.blit(image, (x + (width - image.get_width()) // 2 if mate else x + 2, y))
        y += font.get_linesize()


def draw_move_list(screen, board, start_x, width, height, mistake=None, status="", margin=0):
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
    # margin: מקום לשעון מעל הרשימה ולשעון מתחתיה
    top = draw_report_banner(screen, mistake, status, start_x, width, height, 15 + margin)
    # רק מה שנכנס מעל הצ'קבוקסים
    max_lines = max(1, (height - 130 - margin - top) // (height // 25))
    for idx, text in enumerate(lines[-max_lines:]):
        txt_s = font.render(text, True, (200, 200, 200))
        screen.blit(txt_s, (start_x + 15, top + idx * (height // 25)))


def draw_pieces(screen, board, sq_size, offset_x, flipped, lifted=None):
    """lifted: משבצת שהכלי שלה נגרר עכשיו, ולכן מצויר ליד העכבר ולא במקומו"""
    for square, piece in board.piece_map().items():
        if square == lifted: continue
        name = f"{'w' if piece.color == chess.WHITE else 'b'}{piece.symbol().lower()}"
        screen.blit(IMAGES[name], square_pos(square, sq_size, offset_x, flipped))


def draw_training(screen, training, sq_size, offset_x, lifted=None):
    """הלוח במצב אימון: בלי הערכה ובלי החץ של המנוע, שמגלים את התשובה"""
    board, flipped = training.board, training.flipped
    draw_board(screen, sq_size, offset_x)
    draw_coordinates(screen, sq_size, offset_x, flipped)
    marks = [(sq, (255, 255, 0), 80) for sq in ((board.peek().from_square, board.peek().to_square)
                                                if board.move_stack else ())]
    if training.selected is not None: marks.append((training.selected, (255, 255, 0), 130))
    if training.bad_square is not None: marks.append((training.bad_square, (235, 70, 70), 170))
    for square, color, alpha in marks:
        sf = pygame.Surface((sq_size, sq_size))
        sf.set_alpha(alpha)
        sf.fill(color)
        screen.blit(sf, square_pos(square, sq_size, offset_x, flipped))
    draw_pieces(screen, board, sq_size, offset_x, flipped, lifted)
    draw_best_move_arrow(screen, training.arrow, sq_size, offset_x, flipped)


def draw_lifted(screen, board, square, sq_size):
    """הכלי הנגרר, כשמרכזו מתחת לעכבר"""
    if square is None: return
    piece = board.piece_at(square)
    image = IMAGES[f"{'w' if piece.color == chess.WHITE else 'b'}{piece.symbol().lower()}"]
    screen.blit(image, image.get_rect(center=pygame.mouse.get_pos()))


def main():
    try:
        engine = open_engine()
    except Exception as e:
        return print(f"Engine Error: {get_engine_path()}: {e!r}")

    pygame.init()
    pygame.display.set_icon(pygame.image.load("images/wn.png"))  # גם אייקון ה-Dock במק
    is_fullscreen = False
    screen = pygame.display.set_mode((WINDOW_HEIGHT + int(WINDOW_HEIGHT * 0.4), WINDOW_HEIGHT), pygame.RESIZABLE)
    images_size = None

    game = chess.pgn.Game()
    node = game
    board = node.board()
    ui_settings = {"Eval Bar": True, "Best Move": True, "Heat Map": False}
    score_val, best_move = 0.0, None
    mate = ""  # "מט ב-4 ללבן" כשההערכה היא מט
    last_move_time, move_delay = 0, 180
    selected_square = None
    flipped = False  # True = השחור למטה
    eval_lock = threading.Lock()
    game_end = None  # סוף המשחק שהודבק; מהלכים שמנסים אחריו אינם חלק מהמשחק
    report, report_job, status = None, None, ""
    training = Training()  # אימון פתיחות באותו חלון; המשחק שעל הלוח נשאר כמו שהוא
    panel = Panel(training)
    updater = Updater()  # מוסיף לטבלה את המשחקים החסרים מ-Chess.com

    def trigger_eval(b):
        def bg():
            nonlocal score_val, best_move, mate
            try:
                res = engine.analyse(b, chess.engine.Limit(time=0.15))
                s = res["score"].white()
                with eval_lock:
                    best_move = res.get("pv")[0] if res.get("pv") else None
                    score_val = (15.0 if has_mate(s) else -15.0) if s.is_mate() else s.score() / 100.0
                    mate = mate_words(s, chess.WHITE)
            except:
                pass

        threading.Thread(target=bg, daemon=True).start()

    def start_report():
        nonlocal report, report_job, status
        if report_job:
            return
        try:
            player_color(game, DEFAULT_PLAYER)
        except ValueError:
            status = f"No {DEFAULT_PLAYER} in this game"
            return
        # התוצאה נשמרת ב-job ונאספת בלולאה הראשית, כך שתוצאה של משחק שהוחלף נזרקת
        job = {"cancel": threading.Event(), "done": threading.Event(), "report": None}
        report, report_job, status = None, job, "Analyzing..."
        g, end = game, game_end

        def progress(done, total):
            if job["cancel"].is_set(): raise InterruptedError
            job["progress"] = f"Analyzing... {done}/{total}"

        def bg():
            try:
                own_engine = open_engine()
                try:
                    job["report"] = analyze_game(g, DEFAULT_PLAYER, own_engine, DEFAULT_TIME, end, progress)
                finally:
                    own_engine.close()
            except InterruptedError:
                pass
            except Exception as e:
                print(f"Analysis failed: {e!r}")
            job["done"].set()

        job["thread"] = threading.Thread(target=bg, daemon=True)
        job["thread"].start()

    def collect_report():
        """מעדכן התקדמות; כשהניתוח מסתיים, מציג את הדוח ושומר אותו"""
        nonlocal report, report_job, status
        if not report_job["done"].is_set():
            status = report_job.get("progress", status)
            return
        report, report_job = report_job["report"], None
        if report:
            save_report()
        else:
            status = "Analysis failed"

    def jump_to_mistake(step):
        nonlocal node, board, selected_square, status
        found = report.key_mistakes if report else []
        if not found:
            if not report_job: status = "No mistakes found" if report else "Press R to analyze first"
            return
        ply = node.ply()
        if step > 0:
            target = next((m for m in found if m.node.ply() > ply), found[0])
        else:
            target = next((m for m in reversed(found) if m.node.ply() < ply), found[-1])
        node = target.node
        board = node.board()
        selected_square = None
        trigger_eval(board)

    def save_report():
        nonlocal status
        if not report:
            if not report_job: status = "Press R to analyze first"
            return
        try:
            saved = "Saved to games.csv" if append_row(DEFAULT_CSV, report_row(report)) else "Already in games.csv"
        except Exception as e:
            print(f"Save failed: {e!r}")
            saved = "Save failed (S to retry)"
        status = f"??: {report.blunders}  ?: {report.mistake_count}  ?!: {report.inaccuracies}"
        if report.missed_mates: status += f"  M: {report.missed_mates}"
        status += f"\n{saved}"

    def play(start, target_sq):
        """משחק מהלך על לוח הניתוח; מחזיר False אם הוא לא חוקי"""
        nonlocal node, board, selected_square
        m = chess.Move(start, target_sq)
        promo = chess.Move(start, target_sq, promotion=chess.QUEEN)
        target = m if m in board.legal_moves else (promo if promo in board.legal_moves else None)
        if not target: return False
        # וריאנט צדדי, כדי לא לשנות את המשחק שמנותח
        node = node.variation(target) if node.has_variation(target) else node.add_variation(target)
        board = node.board()
        selected_square = None
        trigger_eval(board)
        return True

    # גרירה: הלחיצה בוחרת את הכלי, והשחרור על משבצת אחרת משחק. שחרור באותה משבצת משאיר אותו נבחר
    drag = None

    def start_drag(sq, pos, was_selected=False):
        nonlocal drag
        b = training.board if training.active else board
        drag = {"square": sq, "pos": pos, "fen": b.fen(), "training": training.active,
                "was_selected": was_selected, "lifted": False}

    def drag_valid():
        """False אם העמדה או המסך התחלפו באמצע הגרירה"""
        if not drag or drag["training"] != training.active: return False
        if training.active: return not panel.show_progress and training.board.fen() == drag["fen"]
        return board.fen() == drag["fen"]

    def drop(sq):
        """sq: המשבצת שעליה שוחרר הכלי, או None מחוץ ללוח"""
        nonlocal drag, selected_square
        valid, dropped, drag = drag_valid(), drag, None
        if not valid: return
        start = dropped["square"]
        if training.active:
            if sq == start:
                if dropped["was_selected"] and not dropped["lifted"]: training.selected = None
                return
            piece = training.board.piece_at(sq) if sq is not None else None
            if sq is None or (piece and piece.color == training.board.turn):
                training.selected = None
            else:
                training.selected = start
                training.click(sq)
        elif sq != start and (sq is None or not play(start, sq)):
            selected_square = None

    trigger_eval(board)

    running = True
    clock, last_view = pygame.time.Clock(), None
    while running:
        clock.tick(60)
        win_w, win_h = screen.get_size()
        sq_size = max(1, win_h // 8)
        if sq_size != images_size:  # כל שינוי גודל: F, הכפתור הירוק של המק או גרירת החלון
            load_images(sq_size)
            images_size = sq_size
        board_w = sq_size * 8
        bar_w = int(win_h * BAR_WIDTH_RATIO) if ui_settings["Eval Bar"] else 0
        sidebar_w = int(win_h * SIDEBAR_WIDTH_RATIO)

        # חישוב מרכוז
        offset_x = (win_w - (bar_w + sidebar_w) - board_w) // 2
        offset_x = max(0, offset_x)

        events = pygame.event.get()
        for event in events:
            if event.type == pygame.QUIT: running = False
            if event.type == pygame.KEYDOWN:
                key = HEBREW_KEYS.get(event.key, event.key)
                if key == pygame.K_f:
                    is_fullscreen = not is_fullscreen
                    screen = pygame.display.set_mode((0, 0),
                                                     pygame.FULLSCREEN) if is_fullscreen else pygame.display.set_mode(
                        (WINDOW_HEIGHT + 250, WINDOW_HEIGHT), pygame.RESIZABLE)
                    pygame.display.flip()
                if key == pygame.K_t or (key == pygame.K_ESCAPE and training.active):
                    training.close() if training.active else training.open()
                    continue
                if training.active:
                    panel.key(key)
                    continue
                if key == pygame.K_v:
                    try:
                        g = chess.pgn.read_game(io.StringIO(pyperclip.paste().strip()))
                        if not g or not g.variations:
                            status = "No game in the clipboard"  # המשחק שעל הלוח נשאר
                        else:
                            game = g
                            node = game_end = g.end()
                            board = node.board()
                            selected_square = None
                            try:
                                flipped = player_color(g, DEFAULT_PLAYER) == chess.BLACK
                            except ValueError:
                                flipped = False
                            if report_job: report_job["cancel"].set()
                            report, report_job, status = None, None, ""
                            trigger_eval(board)
                            if g.errors:
                                # לא לשמור אוטומטית משחק שנקרא רק בחלקו
                                status = "PGN has errors, not analyzed"
                            else:
                                start_report()
                    except:
                        pass
                if key == pygame.K_b: flipped = not flipped
                if key in (pygame.K_UP, pygame.K_DOWN):
                    node = game if key == pygame.K_UP else (game_end or game.end())
                    board = node.board()
                    selected_square = None
                    trigger_eval(board)
                if key == pygame.K_r: start_report()
                if key == pygame.K_n: jump_to_mistake(1)
                if key == pygame.K_p: jump_to_mistake(-1)
                if key == pygame.K_s: save_report()
                if key == pygame.K_u: updater.start()

            if event.type == pygame.MOUSEBUTTONDOWN:
                pos = event.pos  # ולא המיקום הנוכחי: בגרירה מהירה העכבר כבר במקום אחר
                drag = None
                if training.active:
                    if event.button == 1 and not panel.click(pos):
                        sq = square_at(pos, sq_size, offset_x, training.flipped)
                        piece = training.board.piece_at(sq) if sq is not None else None
                        if training.waiting and piece and piece.color == training.board.turn:
                            start_drag(sq, pos, was_selected=training.selected == sq)
                            training.selected = sq
                        elif sq is not None:
                            training.click(sq)
                    continue
                # לוגיקה צ'קבוקסים
                ui_start_x = offset_x + board_w + bar_w
                cb_y = win_h - 120
                for i, k in enumerate(ui_settings):
                    if pygame.Rect(ui_start_x + 20, cb_y + i * 35, 20, 20).collidepoint(pos):
                        ui_settings[k] = not ui_settings[k]

                if button_rect(ui_start_x, win_h, 0).collidepoint(pos): flipped = not flipped
                if button_rect(ui_start_x, win_h, 1).collidepoint(pos):
                    training.open()
                    continue
                if button_rect(ui_start_x, win_h, 2).collidepoint(pos): updater.start()

                # לוגיקה לוח
                sq = square_at(pos, sq_size, offset_x, flipped)
                if sq is not None:
                    if selected_square is None:
                        if board.piece_at(sq): selected_square = sq
                    else:
                        if play(selected_square, sq):
                            pass
                        elif board.piece_at(sq) and board.piece_at(sq).color == board.turn:
                            selected_square = sq
                        else:
                            selected_square = None
                    if event.button == 1 and selected_square == sq and board.color_at(sq) == board.turn:
                        start_drag(sq, pos)

            if event.type == pygame.MOUSEMOTION and drag and math.dist(event.pos, drag["pos"]) > sq_size * 0.1:
                drag["lifted"] = True
            if event.type == pygame.MOUSEBUTTONUP and event.button == 1 and drag:
                drop(square_at(event.pos, sq_size, offset_x, training.flipped if training.active else flipped))

        # דפדוף
        keys = pygame.key.get_pressed()
        if not training.active and pygame.time.get_ticks() - last_move_time > move_delay:
            if keys[pygame.K_RIGHT] and node.next(): node = node.next(); board = node.board(); trigger_eval(
                board); last_move_time = pygame.time.get_ticks()
            if keys[pygame.K_LEFT] and node.parent: node = node.parent; board = node.board(); trigger_eval(
                board); last_move_time = pygame.time.get_ticks()

        if report_job: collect_report()
        updater.collect()
        messages = "\n".join(filter(None, (status, updater.status)))
        mistake = next((m for m in report.key_mistakes if m.node is node), None) if report else None

        if training.active: training.tick()
        # מציירים רק אחרי אירוע או כשמשהו השתנה בלי אירוע, אחרת הלוח תופס ליבת מעבד שלמה גם בהמתנה
        view = (win_w, win_h, bar_w, node, score_val, mate, best_move, messages,
                training.message, len(training.history), training.bad_square)
        lifted = drag["square"] if drag_valid() and drag["lifted"] else None
        if view == last_view and all(e.type == pygame.MOUSEMOTION and lifted is None for e in events): continue
        last_view = view

        # --- ציור ---
        screen.fill((30, 30, 30))
        if training.active:
            draw_training(screen, training, sq_size, offset_x, lifted)
            panel.draw(screen, offset_x + board_w, pygame.Rect(offset_x, 0, board_w, board_w))
            draw_lifted(screen, training.board, lifted, sq_size)
            pygame.display.flip()
            continue
        draw_board(screen, sq_size, offset_x)
        draw_coordinates(screen, sq_size, offset_x, flipped)

        if board.move_stack:
            for s in [board.peek().from_square, board.peek().to_square]:
                sf = pygame.Surface((sq_size, sq_size));
                sf.set_alpha(80);
                sf.fill((255, 255, 0));
                screen.blit(sf, square_pos(s, sq_size, offset_x, flipped))

        if ui_settings["Heat Map"]: draw_influence_and_threats(screen, board, sq_size, offset_x, flipped)
        if selected_square is not None:
            sf = pygame.Surface((sq_size, sq_size));
            sf.set_alpha(130);
            sf.fill((255, 255, 0));
            screen.blit(sf, square_pos(selected_square, sq_size, offset_x, flipped))

        draw_pieces(screen, board, sq_size, offset_x, flipped, lifted)

        # מעל הכלים, כדי שהחץ לא ייחתך
        if ui_settings["Best Move"]:
            if mistake:
                draw_best_move_arrow(screen, mistake.best_move, sq_size, offset_x, flipped, REPORT_ARROW)
            else:
                draw_best_move_arrow(screen, best_move, sq_size, offset_x, flipped)

        # UI Elements
        ui_x = offset_x + board_w
        if ui_settings["Eval Bar"]:
            pygame.draw.rect(screen, (20, 20, 20), (ui_x, 0, bar_w, win_h))
            chance = 1 / (1 + math.exp(-0.4 * score_val))
            pygame.draw.rect(screen, (240, 240, 240), (ui_x, 0 if flipped else win_h * (1 - chance), bar_w, win_h * chance))
            draw_eval_text(screen, score_val, mate, ui_x, bar_w, win_h)
            ui_x += bar_w

        # שעונים: היריב למעלה ומי שלמטה בלוח למטה, רק אם יש זמנים ב-PGN
        first = game.next()
        has_clocks = first is not None and first.clock() is not None
        clock_h = int(win_h * 0.065)
        draw_move_list(screen, board, ui_x, win_w - ui_x, win_h, mistake, messages, clock_h if has_clocks else 0)
        if has_clocks:
            clocks = clocks_at(node)
            for color, y in ((flipped, 10), (not flipped, win_h - 130 - clock_h)):
                name = game.headers.get("White" if color == chess.WHITE else "Black", "?")
                rect = pygame.Rect(ui_x + 10, y, sidebar_w - 20, clock_h)
                draw_clock(screen, name, clocks[color], board.turn == color, rect)

        # Checkboxes Draw
        cb_y = win_h - 120
        font_cb = pygame.font.SysFont("Arial", int(win_h * 0.02))
        for i, k in enumerate(ui_settings):
            r = pygame.Rect(ui_x + 20, cb_y + i * 35, 20, 20)
            pygame.draw.rect(screen, (100, 100, 100), r, 2)
            if ui_settings[k]: pygame.draw.rect(screen, (0, 200, 0), r.inflate(-10, -10))
            screen.blit(font_cb.render(k, True, (200, 200, 200)), (r.x + 30, r.y))

        for row, text in enumerate(("Flip (B)", "Train (T)", "Update (U)")):
            button = button_rect(ui_x, win_h, row)
            pygame.draw.rect(screen, (75, 75, 75), button, border_radius=5)
            label = font_cb.render(text, True, (220, 220, 220))
            screen.blit(label, label.get_rect(center=button.center))

        draw_lifted(screen, board, lifted, sq_size)
        pygame.display.flip()

    if report_job:
        report_job["cancel"].set()
        report_job["thread"].join(timeout=3)
    updater.close()
    training.judge.close()
    engine.quit();
    pygame.quit()


if __name__ == "__main__": main()