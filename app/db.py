"""SQLite 连接与表结构。

记载（人物、生父、过继年段）全部保存在 SQLite。
开启 WAL：写入不阻塞只读查询，查询在事务快照上运行，
因此核对/更正期间仍可查原谱。
"""
import sqlite3

from flask import Flask, current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS person (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS bio_father (
    person_id INTEGER PRIMARY KEY
              REFERENCES person(id) ON DELETE RESTRICT,
    father_id INTEGER NOT NULL
              REFERENCES person(id) ON DELETE RESTRICT,
    CHECK (person_id <> father_id)
);

-- 过继年段：[start_year, end_year)，end_year 为空表示至今
CREATE TABLE IF NOT EXISTS adoption (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id  INTEGER NOT NULL REFERENCES person(id) ON DELETE RESTRICT,
    father_id  INTEGER NOT NULL REFERENCES person(id) ON DELETE RESTRICT,
    start_year INTEGER NOT NULL,
    end_year   INTEGER,
    CHECK (end_year IS NULL OR start_year < end_year),
    CHECK (person_id <> father_id)
);

CREATE INDEX IF NOT EXISTS idx_adoption_person_start
    ON adoption(person_id, start_year);
"""


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, detect_types=sqlite3.PARSE_DECLTYPES, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def close_db(_exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_schema(path: str) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def init_app(app: Flask) -> None:
    app.teardown_appcontext(close_db)
