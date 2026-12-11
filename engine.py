"""Логика турнира поверх базы: старт, отчёты о результатах, дедлайны, продвижение по сетке."""
from dataclasses import dataclass, field
from typing import Optional

import bracket
import db


@dataclass
class Outcome:
    """Что произошло: бот по этому отправляет уведомления."""
    new_matches: list[int] = field(default_factory=list)   # id матчей, о которых надо сообщить
    finished_winner: Optional[int] = None                  # победитель турнира, если он закончился
    tournament_id: Optional[int] = None
    status: str = "ok"                                     # ok | waiting | dispute | done
    match_id: Optional[int] = None
    winner: Optional[int] = None


def _make_round(t_id: int, rnd: int, pairs: list, now: int, minutes: int) -> list[int]:
    created = []
    for idx, (a, b) in enumerate(pairs):
        mid = db.create_match(t_id, rnd, idx, a, b, now + minutes * 60)
        if b is None:  # проход без игры
            db.finish_match(mid, a)
        else:
            created.append(mid)
    return created


def start(t_id: int, now: int, rng=None) -> Outcome:
    t = db.get_tournament(t_id)
    if t is None or t["status"] != "open":
        raise ValueError("турнир нельзя запустить")
    players = [e["user_id"] for e in db.list_entries(t_id, "ok")]
    if len(players) < 2:
        raise ValueError("нужно минимум 2 подтверждённых игрока")
    pairs = bracket.first_round(players, rng)
    db.set_tournament_status(t_id, "running")
    out = Outcome(tournament_id=t_id)
    out.new_matches = _make_round(t_id, 1, pairs, now, t["round_minutes"])
    adv = advance(t_id, now)
    out.new_matches += adv.new_matches
    out.finished_winner = adv.finished_winner
    return out


def advance(t_id: int, now: int) -> Outcome:
    """Если раунд сыгран — создаём следующий или завершаем турнир."""
    out = Outcome(tournament_id=t_id)
    t = db.get_tournament(t_id)
    if t is None or t["status"] != "running":
        return out
    while True:
        rnd = db.last_round(t_id)
        ms = db.round_matches(t_id, rnd)
        if not ms or any(m["status"] != "done" for m in ms):
            return out
        winners = [m["winner"] for m in ms]
        if len(winners) == 1:
            db.set_tournament_status(t_id, "finished", winners[0])
            out.finished_winner = winners[0]
            return out
        out.new_matches += _make_round(t_id, rnd + 1, bracket.next_round(winners), now, t["round_minutes"])


def _side(m, user_id: int) -> Optional[str]:
    if m["p1"] == user_id:
        return "p1"
    if m["p2"] == user_id:
        return "p2"
    return None


def report(match_id: int, user_id: int, value: str, now: int) -> Outcome:
    """Игрок сообщает 'win' или 'lose'."""
    m = db.get_match(match_id)
    out = Outcome(match_id=match_id)
    if m is None or m["status"] != "pending":
        out.status = "closed"
        return out
    side = _side(m, user_id)
    if side is None:
        raise ValueError("вы не участник матча")
    db.set_report(match_id, side, value)
    m = db.get_match(match_id)
    out.tournament_id = m["tournament_id"]
    res = bracket.resolve(m["r1"], m["r2"])
    if res is None:
        out.status = "waiting"
    elif res == "dispute":
        db.set_match_status(match_id, "dispute")
        out.status = "dispute"
    else:
        winner = m["p1"] if res == "p1" else m["p2"]
        db.finish_match(match_id, winner)
        out.status = "done"
        out.winner = winner
        adv = advance(m["tournament_id"], now)
        out.new_matches = adv.new_matches
        out.finished_winner = adv.finished_winner
    return out


def set_winner(match_id: int, winner: int, now: int) -> Outcome:
    """Решение организатора по спорному матчу."""
    m = db.get_match(match_id)
    if m is None or winner not in (m["p1"], m["p2"]):
        raise ValueError("неверный победитель")
    if m["status"] == "done":
        raise ValueError("матч уже завершён")
    db.finish_match(match_id, winner)
    adv = advance(m["tournament_id"], now)
    return Outcome(
        tournament_id=m["tournament_id"], match_id=match_id, winner=winner, status="done",
        new_matches=adv.new_matches, finished_winner=adv.finished_winner,
    )


def check_deadlines(now: int) -> tuple[list[Outcome], list[int]]:
    """Вызывается по таймеру. Возвращает (итоги по просроченным матчам, id матчей для напоминания)."""
    outcomes: list[Outcome] = []
    remind: list[int] = []
    for m in db.pending_matches():
        if m["deadline_ts"] < now:
            res = bracket.default_winner(m["r1"], m["r2"])
            if res is None:
                db.set_match_status(m["id"], "dispute")
                outcomes.append(Outcome(tournament_id=m["tournament_id"], match_id=m["id"], status="dispute"))
            else:
                winner = m["p1"] if res == "p1" else m["p2"]
                db.finish_match(m["id"], winner)
                adv = advance(m["tournament_id"], now)
                outcomes.append(Outcome(
                    tournament_id=m["tournament_id"], match_id=m["id"], status="done", winner=winner,
                    new_matches=adv.new_matches, finished_winner=adv.finished_winner,
                ))
        elif m["deadline_ts"] - now <= 600 and not m["reminded"]:
            db.mark_reminded(m["id"])
            remind.append(m["id"])
    return outcomes, remind
