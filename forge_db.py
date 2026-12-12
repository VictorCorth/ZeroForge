# -*- coding: utf-8 -*-
"""
forge_db.py — монолитный архив состояний в SQLite (.forge/forge_state.db).

Таблицы:
  mutations    — канонические AST-хеши уже проверенных топологий кода
                 (дедупликация за ~0.5 мс без запуска стенда).
  symbol_stats — Soft-Freeze: счётчик подряд чистых циклов; авто-заморозка
                 при clean_streak >= 3, временная разморозка на 1 итерацию
                 при стагнации или по запросу (Manual Override).
"""

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS mutations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ast_hash TEXT UNIQUE NOT NULL,
    rationale TEXT,
    diff_text TEXT,
    score REAL,
    invariants_ok INTEGER,
    passed INTEGER,
    summary TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS symbol_stats (
    symbol_name TEXT PRIMARY KEY,
    clean_streak INTEGER DEFAULT 0,
    is_frozen INTEGER DEFAULT 0
);
"""


class ForgeDB:
    def __init__(self, target_dir):
        forge_dir = Path(target_dir) / ".forge"
        forge_dir.mkdir(exist_ok=True)
        self.path = forge_dir / "forge_state.db"
        self.conn = sqlite3.connect(str(self.path))
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self):
        self.conn.close()

    # ------------------------------------------------------- дедупликация
    def is_duplicate(self, ast_hash):
        """True, если такая топология уже проверялась."""
        row = self.conn.execute(
            "SELECT 1 FROM mutations WHERE ast_hash = ?", (ast_hash,)).fetchone()
        return row is not None

    def record_mutation(self, ast_hash, rationale, diff_text, score,
                        invariants_ok, passed, summary):
        self.conn.execute(
            "INSERT OR IGNORE INTO mutations (ast_hash, rationale, diff_text, "
            "score, invariants_ok, passed, summary) VALUES (?,?,?,?,?,?,?)",
            (ast_hash, rationale, diff_text, score,
             int(bool(invariants_ok)), int(bool(passed)), summary))
        self.conn.commit()

    def failed_approaches(self, limit=10):
        """Список rationale проваленных подходов (для Manual Override)."""
        rows = self.conn.execute(
            "SELECT rationale, summary FROM mutations "
            "WHERE invariants_ok = 0 OR score <= 0 "
            "ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return ["%s — %s" % (r[0] or "?", r[1] or "") for r in rows]

    # ------------------------------------------------------- Soft-Freeze
    def get_symbol_state(self, symbol_name):
        row = self.conn.execute(
            "SELECT clean_streak, is_frozen FROM symbol_stats "
            "WHERE symbol_name = ?", (symbol_name,)).fetchone()
        if row is None:
            return {"clean_streak": 0, "is_frozen": False}
        return {"clean_streak": row[0], "is_frozen": bool(row[1])}

    def bump_clean_streak(self, symbol_name):
        """Успешный цикл: streak+1; авто-заморозка при streak >= 3."""
        st = self.conn.execute(
            "SELECT clean_streak FROM symbol_stats WHERE symbol_name = ?",
            (symbol_name,)).fetchone()
        streak = (st[0] if st else 0) + 1
        frozen = 1 if streak >= 3 else 0
        self.conn.execute(
            "INSERT INTO symbol_stats (symbol_name, clean_streak, is_frozen) "
            "VALUES (?,?,?) ON CONFLICT(symbol_name) DO UPDATE SET "
            "clean_streak = ?, is_frozen = ?",
            (symbol_name, streak, frozen, streak, frozen))
        self.conn.commit()

    def reset_streak(self, symbol_name):
        """Регресс: сброс счётчика и разморозка."""
        self.conn.execute(
            "INSERT INTO symbol_stats (symbol_name, clean_streak, is_frozen) "
            "VALUES (?,0,0) ON CONFLICT(symbol_name) DO UPDATE SET "
            "clean_streak = 0, is_frozen = 0", (symbol_name,))
        self.conn.commit()

    def unfreeze_all(self):
        """Manual Override: снять Soft-Freeze со всех модулей на 1 итерацию."""
        self.conn.execute(
            "UPDATE symbol_stats SET is_frozen = 0, clean_streak = 0")
        self.conn.commit()

    def frozen_symbols(self):
        rows = self.conn.execute(
            "SELECT symbol_name FROM symbol_stats WHERE is_frozen = 1").fetchall()
        return [r[0] for r in rows]

    def ensure_gitignore(self, target_dir):
        """Добавляет .forge/ в .gitignore целевого проекта."""
        gi = Path(target_dir) / ".gitignore"
        lines = ""
        if gi.exists():
            lines = gi.read_text(encoding="utf-8", errors="replace")
        if ".forge/" not in lines.splitlines():
            gi.write_text(lines.rstrip("\n") + ("\n" if lines else "")
                          + ".forge/\n", encoding="utf-8")
