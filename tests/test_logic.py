import os, random, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import bracket, db, engine


def fresh(players: int, minutes=30):
    path = tempfile.mktemp(suffix=".db")
    db.init(path)
    tid = db.create_tournament(org_id=1, title="T", start_ts=0, max_players=64, round_minutes=minutes)
    for u in range(100, 100 + players):
        db.upsert_user(u, f"u{u}")
        db.save_entry(tid, u, "ok")
    return tid


def play_all(tid, now=1000):
    """Играем турнир: в каждом матче p1 сообщает победу, p2 поражение."""
    while db.get_tournament(tid)["status"] == "running":
        pend = [m for m in db.all_matches(tid) if m["status"] == "pending"]
        assert pend, "турнир завис"
        for m in pend:
            engine.report(m["id"], m["p1"], "win", now)
            engine.report(m["id"], m["p2"], "lose", now)
    return db.get_tournament(tid)


def test_first_round_no_double_bye():
    for n in range(2, 70):
        pairs = bracket.first_round(list(range(n)), random.Random(n))
        assert all(a is not None for a, _ in pairs)
        assert sum(1 for _, b in pairs if b is None) == bracket.next_pow2(n) - n
        flat = [x for p in pairs for x in p if x is not None]
        assert sorted(flat) == list(range(n))


def test_resolve():
    assert bracket.resolve("win", "lose") == "p1"
    assert bracket.resolve("lose", "win") == "p2"
    assert bracket.resolve("win", "win") == "dispute"
    assert bracket.resolve("lose", "lose") == "dispute"
    assert bracket.resolve("win", None) is None
    assert bracket.default_winner("win", None) == "p1"
    assert bracket.default_winner(None, "win") == "p2"
    assert bracket.default_winner("lose", None) == "p2"
    assert bracket.default_winner(None, None) is None


def test_full_tournament_various_sizes():
    for n in (2, 3, 5, 8, 11, 16, 23):
        tid = fresh(n)
        engine.start(tid, 0, random.Random(1))
        t = play_all(tid)
        assert t["status"] == "finished" and t["winner"] is not None, n


def test_dispute_and_set_winner():
    tid = fresh(2)
    engine.start(tid, 0, random.Random(1))
    m = db.all_matches(tid)[0]
    engine.report(m["id"], m["p1"], "win", 10)
    out = engine.report(m["id"], m["p2"], "win", 10)
    assert out.status == "dispute"
    out = engine.set_winner(m["id"], m["p2"], 20)
    assert out.finished_winner == m["p2"]


def test_deadlines():
    tid = fresh(4, minutes=10)
    engine.start(tid, 0, random.Random(2))
    ms = db.all_matches(tid)
    engine.report(ms[0]["id"], ms[0]["p1"], "win", 5)          # отчитался один
    outs, remind = engine.check_deadlines(560)                  # за 40 сек до дедлайна (600)
    assert not outs and len(remind) == 2
    outs, _ = engine.check_deadlines(700)
    kinds = sorted(o.status for o in outs)
    assert kinds == ["dispute", "done"]                         # один авто-победа, другой спор
    disputed = [o for o in outs if o.status == "dispute"][0]
    m = db.get_match(disputed.match_id)
    engine.set_winner(m["id"], m["p1"], 800)
    assert db.last_round(tid) == 2


def test_chat_and_user_matches():
    tid = fresh(2)
    engine.start(tid, 0, random.Random(1))
    m = db.all_matches(tid)[0]
    db.set_chat(m["p1"], m["id"])
    assert db.get_chat(m["p1"]) == m["id"]
    db.clear_chat(m["p1"])
    assert db.get_chat(m["p1"]) is None
    assert len(db.user_matches(m["p1"])) == 1


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
