"""Чистая логика сетки: без базы данных и Telegram, поэтому легко тестируется."""
import random
from typing import Optional


def next_pow2(n: int) -> int:
    p = 1
    while p < n:
        p *= 2
    return p


def first_round(players: list[int], rng: Optional[random.Random] = None) -> list[tuple[int, Optional[int]]]:
    """Пары первого раунда. Если игроков не степень двойки, часть игроков
    проходит дальше без игры (соперник None). Двух «пустых» мест в одной паре не бывает."""
    if len(players) < 2:
        raise ValueError("нужно минимум 2 игрока")
    rng = rng or random.Random()
    ps = list(players)
    rng.shuffle(ps)
    size = next_pow2(len(ps))
    half = size // 2
    top = ps[:half]
    bottom = ps[half:] + [None] * (size - len(ps))
    return list(zip(top, bottom))


def next_round(winners: list[int]) -> list[tuple[int, int]]:
    """Пары следующего раунда из победителей предыдущего (в порядке матчей)."""
    if len(winners) % 2:
        raise ValueError("нечётное число победителей")
    return [(winners[i], winners[i + 1]) for i in range(0, len(winners), 2)]


def resolve(r1: Optional[str], r2: Optional[str]) -> Optional[str]:
    """Итог по отчётам игроков: 'p1', 'p2', 'dispute' или None (ждём)."""
    if r1 is None or r2 is None:
        return None
    if r1 == "win" and r2 == "lose":
        return "p1"
    if r1 == "lose" and r2 == "win":
        return "p2"
    return "dispute"


def default_winner(r1: Optional[str], r2: Optional[str]) -> Optional[str]:
    """После дедлайна: если отчитался только один — верим ему. Иначе None (спор)."""
    if r1 == "win" and r2 is None:
        return "p1"
    if r1 == "lose" and r2 is None:
        return "p2"
    if r2 == "win" and r1 is None:
        return "p2"
    if r2 == "lose" and r1 is None:
        return "p1"
    return None


def round_name(round_no: int, total_rounds: int) -> str:
    left = total_rounds - round_no
    if left == 0:
        return "Финал"
    if left == 1:
        return "Полуфинал"
    if left == 2:
        return "Четвертьфинал"
    return f"Раунд {round_no}"
