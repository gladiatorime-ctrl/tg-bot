"""Хранилище на SQLite (стандартная библиотека, без доп. зависимостей).
Бот небольшой, запросы быстрые, поэтому вызываем их синхронно."""
import sqlite3
import time
from typing import Any, Optional

_conn: Optional[sqlite3.Connection] = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  tg_id INTEGER PRIMARY KEY, username TEXT, nick TEXT, pubg_id TEXT
);
CREATE TABLE IF NOT EXISTS organizers (tg_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS tournaments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  org_id INTEGER NOT NULL,
  title TEXT NOT NULL,
  description TEXT,
  start_ts INTEGER NOT NULL,
  max_players INTEGER NOT NULL,
  round_minutes INTEGER NOT NULL,
  fee_text TEXT,
  channels TEXT,
  status TEXT NOT NULL DEFAULT 'open',
  winner INTEGER,
  created_ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
  tournament_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  status TEXT NOT NULL, proof TEXT,
  PRIMARY KEY (tournament_id, user_id)
);
CREATE TABLE IF NOT EXISTS matches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tournament_id INTEGER NOT NULL, round INTEGER NOT NULL, idx INTEGER NOT NULL,
  p1 INTEGER NOT NULL, p2 INTEGER,
  winner INTEGER, status TEXT NOT NULL DEFAULT 'pending',
  r1 TEXT, r2 TEXT, deadline_ts INTEGER NOT NULL, reminded INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chats (user_id INTEGER PRIMARY KEY, match_id INTEGER NOT NULL);
"""


def init(path: str) -> None:
    global _conn
    _conn = sqlite3.connect(path)
    _conn.row_factory = sqlite3.Row
    _conn.executescript(SCHEMA)
    _conn.commit()


def _q(sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    assert _conn is not None, "db.init() не вызван"
    cur = _conn.execute(sql, args)
    rows = cur.fetchall()
    _conn.commit()
    return rows


def _one(sql: str, args: tuple = ()) -> Optional[sqlite3.Row]:
    rows = _q(sql, args)
    return rows[0] if rows else None


def _exec(sql: str, args: tuple = ()) -> int:
    assert _conn is not None, "db.init() не вызван"
    cur = _conn.execute(sql, args)
    _conn.commit()
    return cur.lastrowid or 0


# ---------- пользователи ----------
def upsert_user(tg_id: int, username: Optional[str], name: Optional[str] = None) -> None:
    """Запоминаем Telegram-имя и @username игрока (ник в игре не нужен)."""
    _exec(
        "INSERT INTO users (tg_id, username, nick) VALUES (?, ?, ?) "
        "ON CONFLICT(tg_id) DO UPDATE SET username = excluded.username, "
        "nick = COALESCE(excluded.nick, nick)",
        (tg_id, username, name),
    )


def set_profile(tg_id: int, nick: str, pubg_id: str) -> None:
    _exec("UPDATE users SET nick = ?, pubg_id = ? WHERE tg_id = ?", (nick, pubg_id, tg_id))


def get_user(tg_id: int) -> Optional[sqlite3.Row]:
    return _one("SELECT * FROM users WHERE tg_id = ?", (tg_id,))


# ---------- организаторы ----------
def is_org(tg_id: int) -> bool:
    return _one("SELECT 1 FROM organizers WHERE tg_id = ?", (tg_id,)) is not None


def add_org(tg_id: int) -> None:
    _exec("INSERT OR IGNORE INTO organizers (tg_id) VALUES (?)", (tg_id,))


def del_org(tg_id: int) -> None:
    _exec("DELETE FROM organizers WHERE tg_id = ?", (tg_id,))


# ---------- турниры ----------
def create_tournament(**f: Any) -> int:
    return _exec(
        "INSERT INTO tournaments (org_id, title, description, start_ts, max_players, "
        "round_minutes, fee_text, channels, created_ts) VALUES (?,?,?,?,?,?,?,?,?)",
        (
            f["org_id"], f["title"], f.get("description"), f["start_ts"], f["max_players"],
            f["round_minutes"], f.get("fee_text"), f.get("channels"), int(time.time()),
        ),
    )


def get_tournament(t_id: int) -> Optional[sqlite3.Row]:
    return _one("SELECT * FROM tournaments WHERE id = ?", (t_id,))


def list_tournaments(statuses: tuple[str, ...] = ("open", "running")) -> list[sqlite3.Row]:
    marks = ",".join("?" * len(statuses))
    return _q(f"SELECT * FROM tournaments WHERE status IN ({marks}) ORDER BY start_ts", statuses)


def org_tournaments(org_id: int) -> list[sqlite3.Row]:
    return _q("SELECT * FROM tournaments WHERE org_id = ? ORDER BY id DESC LIMIT 20", (org_id,))


def set_tournament_status(t_id: int, status: str, winner: Optional[int] = None) -> None:
    _exec("UPDATE tournaments SET status = ?, winner = ? WHERE id = ?", (status, winner, t_id))


# ---------- заявки ----------
def get_entry(t_id: int, user_id: int) -> Optional[sqlite3.Row]:
    return _one("SELECT * FROM entries WHERE tournament_id = ? AND user_id = ?", (t_id, user_id))


def save_entry(t_id: int, user_id: int, status: str, proof: Optional[str] = None) -> None:
    _exec(
        "INSERT INTO entries (tournament_id, user_id, status, proof) VALUES (?,?,?,?) "
        "ON CONFLICT(tournament_id, user_id) DO UPDATE SET status = excluded.status, "
        "proof = COALESCE(excluded.proof, proof)",
        (t_id, user_id, status, proof),
    )


def delete_entry(t_id: int, user_id: int) -> None:
    _exec("DELETE FROM entries WHERE tournament_id = ? AND user_id = ?", (t_id, user_id))


def count_entries(t_id: int, statuses: tuple[str, ...] = ("ok", "pending")) -> int:
    marks = ",".join("?" * len(statuses))
    row = _one(
        f"SELECT COUNT(*) AS c FROM entries WHERE tournament_id = ? AND status IN ({marks})",
        (t_id, *statuses),
    )
    return int(row["c"]) if row else 0


def list_entries(t_id: int, status: str = "ok") -> list[sqlite3.Row]:
    return _q(
        "SELECT e.*, u.nick, u.pubg_id, u.username FROM entries e "
        "LEFT JOIN users u ON u.tg_id = e.user_id WHERE e.tournament_id = ? AND e.status = ?",
        (t_id, status),
    )


# ---------- матчи ----------
def create_match(t_id: int, rnd: int, idx: int, p1: int, p2: Optional[int], deadline: int) -> int:
    return _exec(
        "INSERT INTO matches (tournament_id, round, idx, p1, p2, deadline_ts) VALUES (?,?,?,?,?,?)",
        (t_id, rnd, idx, p1, p2, deadline),
    )


def get_match(m_id: int) -> Optional[sqlite3.Row]:
    return _one("SELECT * FROM matches WHERE id = ?", (m_id,))


def round_matches(t_id: int, rnd: int) -> list[sqlite3.Row]:
    return _q("SELECT * FROM matches WHERE tournament_id = ? AND round = ? ORDER BY idx", (t_id, rnd))


def all_matches(t_id: int) -> list[sqlite3.Row]:
    return _q("SELECT * FROM matches WHERE tournament_id = ? ORDER BY round, idx", (t_id,))


def last_round(t_id: int) -> int:
    row = _one("SELECT MAX(round) AS r FROM matches WHERE tournament_id = ?", (t_id,))
    return int(row["r"]) if row and row["r"] is not None else 0


def set_report(m_id: int, side: str, value: str) -> None:
    col = "r1" if side == "p1" else "r2"
    _exec(f"UPDATE matches SET {col} = ? WHERE id = ?", (value, m_id))


def finish_match(m_id: int, winner: int) -> None:
    _exec("UPDATE matches SET winner = ?, status = 'done' WHERE id = ?", (winner, m_id))


def set_match_status(m_id: int, status: str) -> None:
    _exec("UPDATE matches SET status = ? WHERE id = ?", (status, m_id))


def mark_reminded(m_id: int) -> None:
    _exec("UPDATE matches SET reminded = 1 WHERE id = ?", (m_id,))


def pending_matches() -> list[sqlite3.Row]:
    return _q("SELECT * FROM matches WHERE status = 'pending' AND p2 IS NOT NULL")


def user_matches(user_id: int) -> list[sqlite3.Row]:
    return _q(
        "SELECT m.*, t.title FROM matches m JOIN tournaments t ON t.id = m.tournament_id "
        "WHERE (m.p1 = ? OR m.p2 = ?) AND m.status IN ('pending','dispute') ORDER BY m.deadline_ts",
        (user_id, user_id),
    )


# ---------- чат через бота ----------
def set_chat(user_id: int, match_id: int) -> None:
    _exec("INSERT OR REPLACE INTO chats (user_id, match_id) VALUES (?, ?)", (user_id, match_id))


def get_chat(user_id: int) -> Optional[int]:
    row = _one("SELECT match_id FROM chats WHERE user_id = ?", (user_id,))
    return int(row["match_id"]) if row else None


def clear_chat(user_id: int) -> None:
    _exec("DELETE FROM chats WHERE user_id = ?", (user_id,))
