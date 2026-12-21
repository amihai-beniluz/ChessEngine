"""Locating and starting the local Stockfish engine."""
import os
import sys

import chess.engine

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def get_engine_path():
    if sys.platform == "win32":
        return os.path.join(BASE_DIR, "stockfish-windows-x86-64-avx2", "stockfish",
                            "stockfish-windows-x86-64-avx2.exe")
    return os.path.join(BASE_DIR, "engine", "stockfish")


def open_engine():
    """Start a new engine process. The caller must quit() or close() it."""
    return chess.engine.SimpleEngine.popen_uci(get_engine_path())
