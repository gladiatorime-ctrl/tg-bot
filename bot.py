"""Telegram-бот для TDM-турниров 1×1 в PUBG Mobile.
Запуск: python bot.py (см. README.md)."""
import asyncio
import html
import logging
import os
import re
import time
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message,
    ReplyKeyboardMarkup,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

import bracket
import db
import engine

try:  # необязательно: читает .env, если установлен python-dotenv
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

TOKEN = os.environ.get("BOT_TOKEN", "")
OWNERS = {int(x) for x in os.environ.get("OWNER_IDS", "").replace(" ", "").split(",") if x}
TZ = ZoneInfo(os.environ.get("BOT_TZ", "Europe/Moscow"))
DB_PATH = os.environ.get("DB_PATH", "tdm.db")

router = Router()
relay = Router()  # подключается последним: ловит сообщения игроков, которые сейчас «в чате»


# ---------------------------------------------------------------- утилиты
def esc(s: Optional[str]) -> str:
    return html.escape(s or "")


def fmt_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%d.%m %H:%M")


def parse_dt(text: str) -> Optional[int]:
    m = re.fullmatch(r"\s*(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?\s+(\d{1,2}):(\d{2})\s*", text)
    if not m:
        return None
    d, mo, y, h, mi = m.groups()
    now = datetime.now(TZ)
    try:
        year = int(y) if y else now.year
        if y and year < 100:
            year += 2000
        dt = datetime(year, int(mo), int(d), int(h), int(mi), tzinfo=TZ)
        if not y and dt < now:
            dt = dt.replace(year=year + 1)
    except ValueError:
        return None
    return int(dt.timestamp())


def can_organize(uid: int) -> bool:
    return uid in OWNERS or db.is_org(uid)


def can_manage(uid: int, t) -> bool:
    return uid in OWNERS or uid == t["org_id"]


def player_name(uid: int) -> str:
    u = db.get_user(uid)
    if not u or not u["nick"]:
        return f"id{uid}"
    return esc(u["nick"])


def total_rounds(t_id: int) -> int:
    n = db.count_entries(t_id, ("ok",))
    r = 0
    size = bracket.next_pow2(max(n, 2))
    while size > 1:
        size //= 2
        r += 1
    return r


def channels_of(t) -> list[str]:
    return [c for c in (t["channels"] or "").split(",") if c]


def main_menu(uid: int) -> ReplyKeyboardMarkup:
    rows = [[KeyboardButton(text="🏆 Турниры"), KeyboardButton(text="⚔️ Мои матчи")],
            ]
    if can_organize(uid):
        rows[1].append(KeyboardButton(text="🎛 Организатору"))
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


async def show(cb: CallbackQuery, text: str, kb: Optional[InlineKeyboardMarkup] = None) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except Exception:
        await cb.message.answer(text, reply_markup=kb)


async def safe_send(bot: Bot, uid: int, text: str, kb: Optional[InlineKeyboardMarkup] = None) -> bool:
    try:
        await bot.send_message(uid, text, reply_markup=kb)
        return True
    except Exception as e:  # пользователь заблокировал бота и т.п.
        logging.warning("не доставлено %s: %s", uid, e)
        return False


# ---------------------------------------------------------------- старт
def contact(uid: int) -> str:
    """Ссылка на игрока в Telegram: @username или кликабельное имя."""
    u = db.get_user(uid)
    if u and u["username"]:
        return f"@{esc(u['username'])}"
    return f'<a href="tg://user?id={uid}">{player_name(uid)}</a>'


@router.message(CommandStart())
async def cmd_start(m: Message, state: FSMContext):
    await state.clear()
    db.upsert_user(m.from_user.id, m.from_user.username, m.from_user.full_name)
    await m.answer(
        "Привет! Это бот TDM-турниров 1×1 в PUBG Mobile.\n\n"
        "🏆 <b>Турниры</b> — актуальные турниры и регистрация\n"
        "⚔️ <b>Мои матчи</b> — ваши матчи и сообщение результата\n\n"
        "Соперники договариваются о матче сами в Telegram. Если у кого-то закрыты личные "
        "сообщения, можно писать через бота.",
        reply_markup=main_menu(m.from_user.id),
    )


# ---------------------------------------------------------------- список турниров
def tournament_text(t) -> str:
    n = db.count_entries(t["id"], ("ok",))
    fee = f"💰 Взнос: {esc(t['fee_text'])}" if t["fee_text"] else "💰 Бесплатно"
    chans = channels_of(t)
    subs = ("📢 Подписка: " + ", ".join(esc(c) for c in chans)) if chans else ""
    status = {"open": "идёт регистрация", "running": "турнир идёт", "finished": "завершён", "cancelled": "отменён"}[t["status"]]
    parts = [
        f"🏆 <b>{esc(t['title'])}</b> ({status})",
        esc(t["description"]) if t["description"] else "",
        f"🕒 Старт: {fmt_ts(t['start_ts'])}",
        f"👥 Участников: {n}/{t['max_players']}",
        f"⏱ На каждый матч: {t['round_minutes']} мин.",
        fee,
        subs,
    ]
    if t["status"] == "finished" and t["winner"]:
        parts.append(f"🥇 Победитель: <b>{player_name(t['winner'])}</b>")
    return "\n".join(p for p in parts if p)


@router.message(F.text == "🏆 Турниры")
async def list_t(m: Message):
    ts = db.list_tournaments()
    if not ts:
        await m.answer("Сейчас нет актуальных турниров. Загляните позже!")
        return
    kb = InlineKeyboardBuilder()
    for t in ts:
        mark = "🟢" if t["status"] == "open" else "🔴"
        kb.button(text=f"{mark} {t['title']} · {fmt_ts(t['start_ts'])}", callback_data=f"t:{t['id']}")
    kb.adjust(1)
    await m.answer("Актуальные турниры:", reply_markup=kb.as_markup())


def tournament_kb(t, uid: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    e = db.get_entry(t["id"], uid)
    if t["status"] == "open":
        if e is None:
            kb.button(text="✅ Участвовать", callback_data=f"reg:{t['id']}")
        elif e["status"] == "pending":
            kb.button(text="⏳ Заявка на проверке", callback_data="noop")
            kb.button(text="❌ Отозвать", callback_data=f"unreg:{t['id']}")
        elif e["status"] == "ok":
            kb.button(text="❌ Отказаться от участия", callback_data=f"unreg:{t['id']}")
        else:
            kb.button(text="🔁 Подать заявку снова", callback_data=f"reg:{t['id']}")
    if t["status"] in ("running", "finished"):
        kb.button(text="📊 Сетка", callback_data=f"br:{t['id']}")
    kb.adjust(1)
    return kb.as_markup()


@router.callback_query(F.data == "noop")
async def noop(cb: CallbackQuery):
    await cb.answer()


@router.callback_query(F.data.regexp(r"^t:\d+$"))
async def open_t(cb: CallbackQuery):
    t = db.get_tournament(int(cb.data.split(":")[1]))
    await cb.answer()
    if not t:
        return
    await show(cb, tournament_text(t), tournament_kb(t, cb.from_user.id))


@router.callback_query(F.data.regexp(r"^unreg:\d+$"))
async def unreg(cb: CallbackQuery):
    t = db.get_tournament(int(cb.data.split(":")[1]))
    if not t or t["status"] != "open":
        await cb.answer("Регистрация закрыта", show_alert=True)
        return
    db.delete_entry(t["id"], cb.from_user.id)
    await cb.answer("Участие отменено")
    await show(cb, tournament_text(t), tournament_kb(t, cb.from_user.id))


@router.callback_query(F.data.regexp(r"^br:\d+$"))
async def bracket_view(cb: CallbackQuery):
    t = db.get_tournament(int(cb.data.split(":")[1]))
    await cb.answer()
    if not t:
        return
    total = total_rounds(t["id"])
    lines = [f"📊 <b>{esc(t['title'])}</b>"]
    cur = 0
    for m in db.all_matches(t["id"]):
        if m["round"] != cur:
            cur = m["round"]
            lines.append(f"\n<b>{bracket.round_name(cur, total)}</b>")
        a = player_name(m["p1"])
        b = player_name(m["p2"]) if m["p2"] else "— (проход)"
        if m["winner"]:
            a = f"<b>{a}</b>" if m["winner"] == m["p1"] else a
            b = f"<b>{b}</b>" if m["winner"] == m["p2"] else b
            tail = "✅"
        else:
            tail = f"до {fmt_ts(m['deadline_ts'])}" + (" ⚠️спор" if m["status"] == "dispute" else "")
        lines.append(f"{a} — {b}  {tail}")
    await cb.message.answer("\n".join(lines))


# ---------------------------------------------------------------- регистрация
class ProofSt(StatesGroup):
    wait = State()


async def missing_subscriptions(bot: Bot, t, uid: int) -> Optional[list[str]]:
    """Список каналов без подписки. None — проверить не удалось."""
    missing = []
    for ch in channels_of(t):
        try:
            member = await bot.get_chat_member(ch, uid)
        except Exception as e:
            logging.warning("не удалось проверить %s: %s", ch, e)
            return None
        if member.status in ("left", "kicked"):
            missing.append(ch)
    return missing


@router.callback_query(F.data.regexp(r"^reg:\d+$"))
async def register(cb: CallbackQuery, state: FSMContext, bot: Bot):
    uid = cb.from_user.id
    t = db.get_tournament(int(cb.data.split(":")[1]))
    if not t or t["status"] != "open":
        await cb.answer("Регистрация закрыта", show_alert=True)
        return
    db.upsert_user(uid, cb.from_user.username, cb.from_user.full_name)
    e = db.get_entry(t["id"], uid)
    if e and e["status"] in ("ok", "pending"):
        await cb.answer("Вы уже подали заявку", show_alert=True)
        return
    if db.count_entries(t["id"]) >= t["max_players"]:
        await cb.answer("Все места заняты", show_alert=True)
        return

    missing = await missing_subscriptions(bot, t, uid)
    if missing is None:
        await cb.answer("Не удалось проверить подписку. Организатор уже уведомлён.", show_alert=True)
        await safe_send(bot, t["org_id"], f"⚠️ Бот не может проверить подписку в турнире «{esc(t['title'])}». "
                                           "Добавьте бота администратором во все указанные каналы.")
        return
    if missing:
        await cb.answer()
        kb = InlineKeyboardBuilder()
        for ch in missing:
            kb.button(text=f"Открыть {ch}", url=f"https://t.me/{ch.lstrip('@')}")
        kb.button(text="🔄 Я подписался, проверить", callback_data=f"reg:{t['id']}")
        kb.adjust(1)
        await cb.message.answer("Чтобы участвовать, подпишитесь на каналы:", reply_markup=kb.as_markup())
        return

    await cb.answer()
    if t["fee_text"]:
        await state.set_state(ProofSt.wait)
        await state.update_data(t_id=t["id"])
        await cb.message.answer(
            f"💰 Взнос: <b>{esc(t['fee_text'])}</b>\n\nОплатите и пришлите <b>скриншот оплаты</b> одним фото. "
            "Организатор проверит и подтвердит участие. Отмена: /cancel"
        )
        return
    db.save_entry(t["id"], uid, "ok")
    await cb.message.answer(f"Вы зарегистрированы в «{esc(t['title'])}» ✅\nСтарт: {fmt_ts(t['start_ts'])}")


@router.message(Command("cancel"))
async def cancel_any(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Отменено.", reply_markup=main_menu(m.from_user.id))


@router.message(ProofSt.wait, F.photo | F.document)
async def got_proof(m: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    t = db.get_tournament(data["t_id"])
    await state.clear()
    if not t or t["status"] != "open":
        await m.answer("Регистрация уже закрыта.")
        return
    file_id = m.photo[-1].file_id if m.photo else m.document.file_id
    db.save_entry(t["id"], m.from_user.id, "pending", file_id)
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Подтвердить", callback_data=f"ok:{t['id']}:{m.from_user.id}")
    kb.button(text="❌ Отклонить", callback_data=f"no:{t['id']}:{m.from_user.id}")
    cap = f"Оплата: «{esc(t['title'])}»\nИгрок: {player_name(m.from_user.id)}"
    if m.from_user.username:
        cap += f" (@{esc(m.from_user.username)})"
    try:
        if m.photo:
            await bot.send_photo(t["org_id"], file_id, caption=cap, reply_markup=kb.as_markup())
        else:
            await bot.send_document(t["org_id"], file_id, caption=cap, reply_markup=kb.as_markup())
    except Exception:
        logging.exception("не удалось отправить чек организатору")
    await m.answer("Скриншот отправлен организатору. Мы сообщим, когда он подтвердит участие ⏳")


@router.message(ProofSt.wait)
async def proof_wrong(m: Message):
    await m.answer("Нужен скриншот оплаты (фото). Отмена: /cancel")


@router.callback_query(F.data.regexp(r"^(ok|no):\d+:\d+$"))
async def decide_entry(cb: CallbackQuery, bot: Bot):
    action, t_id, uid = cb.data.split(":")
    t = db.get_tournament(int(t_id))
    if not t or not can_manage(cb.from_user.id, t):
        await cb.answer("Нет доступа", show_alert=True)
        return
    e = db.get_entry(t["id"], int(uid))
    if not e or e["status"] != "pending":
        await cb.answer("Заявка уже обработана", show_alert=True)
        return
    if action == "ok":
        db.save_entry(t["id"], int(uid), "ok")
        await safe_send(bot, int(uid), f"✅ Участие в «{esc(t['title'])}» подтверждено! Старт: {fmt_ts(t['start_ts'])}")
        mark = "✅ подтверждено"
    else:
        db.save_entry(t["id"], int(uid), "rejected")
        await safe_send(bot, int(uid), f"❌ Заявка на «{esc(t['title'])}» отклонена организатором.")
        mark = "❌ отклонено"
    await cb.answer(mark)
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
        await cb.message.answer(f"{player_name(int(uid))}: {mark}")
    except Exception:
        pass


# ---------------------------------------------------------------- матчи
def match_kb(m) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🏆 Я победил", callback_data=f"res:{m['id']}:win")
    kb.button(text="😔 Я проиграл", callback_data=f"res:{m['id']}:lose")
    kb.button(text="💬 Написать сопернику", callback_data=f"chat:{m['id']}")
    kb.adjust(2, 1)
    return kb.as_markup()


def match_text(m, viewer: int) -> str:
    t = db.get_tournament(m["tournament_id"])
    opp = m["p2"] if viewer == m["p1"] else m["p1"]
    total = total_rounds(t["id"])
    return (
        f"🎮 <b>{esc(t['title'])}</b> · {bracket.round_name(m['round'], total)}\n"
        f"Режим: TDM 1×1\n"
        f"Соперник: <b>{player_name(opp)}</b> — {contact(opp)}\n"
        f"⏰ Отыграть до: <b>{fmt_ts(m['deadline_ts'])}</b>\n\n"
        "Договоритесь с соперником о времени и лобби сами в Telegram. После матча оба нажмите "
        "«Я победил» / «Я проиграл». Если не получается написать — «Написать сопернику» (через бота)."
    )


async def send_match(bot: Bot, m_id: int) -> None:
    m = db.get_match(m_id)
    if not m or m["p2"] is None:
        return
    for uid in (m["p1"], m["p2"]):
        await safe_send(bot, uid, match_text(m, uid), match_kb(m))


@router.message(F.text == "⚔️ Мои матчи")
async def my_matches(m: Message):
    ms = db.user_matches(m.from_user.id)
    if not ms:
        await m.answer("Активных матчей нет.")
        return
    for mt in ms:
        await m.answer(match_text(mt, m.from_user.id), reply_markup=match_kb(mt))


@router.callback_query(F.data.regexp(r"^res:\d+:(win|lose)$"))
async def report_result(cb: CallbackQuery, bot: Bot):
    _, mid, val = cb.data.split(":")
    m = db.get_match(int(mid))
    if not m or cb.from_user.id not in (m["p1"], m["p2"]):
        await cb.answer("Это не ваш матч", show_alert=True)
        return
    out = engine.report(int(mid), cb.from_user.id, val, int(time.time()))
    if out.status == "closed":
        await cb.answer("Матч уже завершён или спорный — ждите решения организатора", show_alert=True)
        return
    await cb.answer("Принято")
    if out.status == "waiting":
        await cb.message.answer("Результат записан. Ждём ответ соперника (если его не будет до дедлайна, засчитаем ваш).")
    await handle_outcome(bot, out)


# ---------------------------------------------------------------- чат через бота
async def in_chat(m: Message) -> bool:
    return m.chat.type == "private" and db.get_chat(m.from_user.id) is not None


def chat_kb(m_id: int, reply: bool) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if reply:
        kb.button(text="↩️ Ответить", callback_data=f"chat:{m_id}")
    else:
        kb.button(text="🚪 Закончить чат", callback_data="chatstop")
    return kb.as_markup()


@router.callback_query(F.data.regexp(r"^chat:\d+$"))
async def chat_start(cb: CallbackQuery):
    m = db.get_match(int(cb.data.split(":")[1]))
    if not m or cb.from_user.id not in (m["p1"], m["p2"]) or m["p2"] is None:
        await cb.answer("Чат недоступен", show_alert=True)
        return
    db.set_chat(cb.from_user.id, m["id"])
    await cb.answer()
    await cb.message.answer("💬 Чат с соперником включён. Всё, что вы напишете (текст, фото, голосовые), "
                            "уйдёт ему через бота. Нажмите кнопку ниже, когда закончите.",
                            reply_markup=chat_kb(m["id"], False))


@router.callback_query(F.data == "chatstop")
async def chat_stop(cb: CallbackQuery):
    db.clear_chat(cb.from_user.id)
    await cb.answer("Чат закрыт")
    await cb.message.answer("Чат с соперником закрыт.", reply_markup=main_menu(cb.from_user.id))


@relay.message(in_chat)
async def relay_message(m: Message, bot: Bot):
    mid = db.get_chat(m.from_user.id)
    mt = db.get_match(mid) if mid else None
    if not mt or mt["status"] not in ("pending", "dispute"):
        db.clear_chat(m.from_user.id)
        await m.answer("Матч уже завершён, чат закрыт.")
        return
    opp = mt["p2"] if m.from_user.id == mt["p1"] else mt["p1"]
    try:
        head = f"💬 <b>{player_name(m.from_user.id)}</b>:"
        if m.text:
            await bot.send_message(opp, f"{head}\n{esc(m.text)}", reply_markup=chat_kb(mt["id"], True))
        else:
            await bot.send_message(opp, head)
            await m.copy_to(opp, reply_markup=chat_kb(mt["id"], True))
    except Exception:
        await m.answer("Не удалось доставить: соперник, возможно, заблокировал бота. Сообщите организатору.")


# ---------------------------------------------------------------- уведомления
async def handle_outcome(bot: Bot, o: engine.Outcome) -> None:
    if o.match_id and o.status == "dispute":
        m = db.get_match(o.match_id)
        t = db.get_tournament(m["tournament_id"])
        for uid in (m["p1"], m["p2"]):
            await safe_send(bot, uid, "⚠️ Результат матча спорный. Решение примет организатор — ожидайте.")
        kb = InlineKeyboardBuilder()
        kb.button(text=f"Победил {re.sub('<[^>]+>', '', player_name(m['p1']))}", callback_data=f"w:{m['id']}:{m['p1']}")
        kb.button(text=f"Победил {re.sub('<[^>]+>', '', player_name(m['p2']))}", callback_data=f"w:{m['id']}:{m['p2']}")
        kb.adjust(1)
        text = (f"⚠️ Спорный матч в «{esc(t['title'])}»: {player_name(m['p1'])} vs {player_name(m['p2'])}\n"
                f"Отчёты: {m['r1'] or '—'} / {m['r2'] or '—'}. Свяжитесь с игроками и выберите победителя.")
        await safe_send(bot, t["org_id"], text, kb.as_markup())
        return
    if o.match_id and o.status == "done" and o.winner:
        m = db.get_match(o.match_id)
        for uid in (m["p1"], m["p2"]):
            res = "🏆 Вы прошли дальше!" if uid == o.winner else "На этом турнир для вас закончен. Спасибо за игру!"
            await safe_send(bot, uid, f"Матч завершён. Победитель: <b>{player_name(o.winner)}</b>.\n{res}")
    for mid in o.new_matches:
        await send_match(bot, mid)
    if o.finished_winner and o.tournament_id:
        t = db.get_tournament(o.tournament_id)
        everyone = {e["user_id"] for e in db.list_entries(t["id"], "ok")} | {t["org_id"]}
        for uid in everyone:
            await safe_send(bot, uid, f"🏁 Турнир «{esc(t['title'])}» завершён!\n🥇 Победитель: <b>{player_name(o.finished_winner)}</b>")


async def scheduler(bot: Bot) -> None:
    while True:
        try:
            outs, remind = engine.check_deadlines(int(time.time()))
            for mid in remind:
                m = db.get_match(mid)
                for uid in (m["p1"], m["p2"]):
                    await safe_send(bot, uid, f"⏰ До конца времени на матч осталось меньше 10 минут (до {fmt_ts(m['deadline_ts'])}). "
                                              "Сыграйте и сообщите результат.")
            for o in outs:
                await handle_outcome(bot, o)
        except Exception:
            logging.exception("ошибка таймера")
        await asyncio.sleep(30)


@router.callback_query(F.data.regexp(r"^w:\d+:\d+$"))
async def organizer_winner(cb: CallbackQuery, bot: Bot):
    _, mid, uid = cb.data.split(":")
    m = db.get_match(int(mid))
    t = db.get_tournament(m["tournament_id"]) if m else None
    if not t or not can_manage(cb.from_user.id, t):
        await cb.answer("Нет доступа", show_alert=True)
        return
    try:
        out = engine.set_winner(int(mid), int(uid), int(time.time()))
    except ValueError as e:
        await cb.answer(str(e), show_alert=True)
        return
    await cb.answer("Готово")
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await handle_outcome(bot, out)


# ---------------------------------------------------------------- организатор
class NewT(StatesGroup):
    title = State()
    desc = State()
    when = State()
    size = State()
    minutes = State()
    fee = State()
    channels = State()


@router.message(F.text == "🎛 Организатору")
async def org_panel(m: Message):
    if not can_organize(m.from_user.id):
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Новый турнир", callback_data="newt")
    for t in db.org_tournaments(m.from_user.id):
        kb.button(text=f"{t['title']} · {t['status']}", callback_data=f"org:{t['id']}")
    kb.adjust(1)
    await m.answer("Панель организатора:", reply_markup=kb.as_markup())


@router.callback_query(F.data == "newt")
async def newt(cb: CallbackQuery, state: FSMContext):
    if not can_organize(cb.from_user.id):
        await cb.answer("Нет доступа", show_alert=True)
        return
    await cb.answer()
    await state.clear()
    await state.set_state(NewT.title)
    await cb.message.answer("Название турнира? (Отмена: /cancel)")


@router.message(NewT.title, F.text)
async def newt_title(m: Message, state: FSMContext):
    await state.update_data(title=m.text.strip()[:80])
    await state.set_state(NewT.desc)
    await m.answer("Описание (правила, призы). Если не нужно — отправьте «-»:")


@router.message(NewT.desc, F.text)
async def newt_desc(m: Message, state: FSMContext):
    await state.update_data(desc=None if m.text.strip() == "-" else m.text.strip()[:700])
    await state.set_state(NewT.when)
    await m.answer(f"Когда старт? Формат: <code>ДД.ММ ЧЧ:ММ</code> (время по {TZ.key}), например <code>25.12 19:00</code>")


@router.message(NewT.when, F.text)
async def newt_when(m: Message, state: FSMContext):
    ts = parse_dt(m.text)
    if ts is None or ts < time.time():
        await m.answer("Не понял дату или она в прошлом. Пример: <code>25.12 19:00</code>")
        return
    await state.update_data(start_ts=ts)
    await state.set_state(NewT.size)
    kb = InlineKeyboardBuilder()
    for n in (8, 16, 32, 64):
        kb.button(text=str(n), callback_data=f"sz:{n}")
    await m.answer("Сколько максимум участников?", reply_markup=kb.as_markup())


@router.callback_query(NewT.size, F.data.regexp(r"^sz:\d+$"))
async def newt_size(cb: CallbackQuery, state: FSMContext):
    await state.update_data(max_players=int(cb.data.split(":")[1]))
    await state.set_state(NewT.minutes)
    await cb.answer()
    kb = InlineKeyboardBuilder()
    for n in (20, 30, 45, 60, 90):
        kb.button(text=f"{n} мин", callback_data=f"mn:{n}")
    await cb.message.answer("Сколько минут давать на каждый матч (до дедлайна раунда)?", reply_markup=kb.as_markup())


@router.callback_query(NewT.minutes, F.data.regexp(r"^mn:\d+$"))
async def newt_minutes(cb: CallbackQuery, state: FSMContext):
    await state.update_data(round_minutes=int(cb.data.split(":")[1]))
    await state.set_state(NewT.fee)
    await cb.answer()
    await cb.message.answer("Взнос? Напишите сумму и реквизиты одним сообщением (например: «100 ₽, карта 0000 0000 0000 0000»). "
                            "Если турнир бесплатный — «-»:")


@router.message(NewT.fee, F.text)
async def newt_fee(m: Message, state: FSMContext):
    await state.update_data(fee_text=None if m.text.strip() == "-" else m.text.strip()[:300])
    await state.set_state(NewT.channels)
    await m.answer("Нужна подписка на каналы? Перечислите через пробел, например: <code>@channel1 @channel2</code>.\n"
                   "Бот должен быть <b>администратором</b> этих каналов. Если не нужно — «-»:")


@router.message(NewT.channels, F.text)
async def newt_channels(m: Message, state: FSMContext, bot: Bot):
    chans: list[str] = []
    if m.text.strip() != "-":
        chans = [c if c.startswith("@") else "@" + c for c in m.text.replace(",", " ").split()]
        me = await bot.me()
        for ch in chans:
            try:
                member = await bot.get_chat_member(ch, me.id)
                if member.status not in ("administrator", "creator"):
                    raise ValueError("не админ")
            except Exception:
                await m.answer(f"Не вижу бота администратором в {esc(ch)}. Добавьте его и отправьте список каналов заново (или «-»).")
                return
    d = await state.get_data()
    t_id = db.create_tournament(
        org_id=m.from_user.id, title=d["title"], description=d["desc"], start_ts=d["start_ts"],
        max_players=d["max_players"], round_minutes=d["round_minutes"], fee_text=d["fee_text"],
        channels=",".join(chans) or None,
    )
    await state.clear()
    await m.answer(f"Турнир создан ✅ и уже виден игрокам.\n\n{tournament_text(db.get_tournament(t_id))}",
                   reply_markup=main_menu(m.from_user.id))


@router.callback_query(F.data.regexp(r"^org:\d+$"))
async def org_manage(cb: CallbackQuery):
    t = db.get_tournament(int(cb.data.split(":")[1]))
    if not t or not can_manage(cb.from_user.id, t):
        await cb.answer("Нет доступа", show_alert=True)
        return
    await cb.answer()
    ok = db.list_entries(t["id"], "ok")
    pending = db.count_entries(t["id"], ("pending",))
    names = "\n".join(f"• {esc(e['nick'])}" + (f" (@{esc(e['username'])})" if e["username"] else "") for e in ok) or "пока никого"
    kb = InlineKeyboardBuilder()
    if t["status"] == "open":
        kb.button(text="▶️ Запустить турнир (составить сетку)", callback_data=f"start:{t['id']}")
        kb.button(text="🗑 Отменить турнир", callback_data=f"cancelt:{t['id']}")
    if t["status"] in ("running", "finished"):
        kb.button(text="📊 Сетка", callback_data=f"br:{t['id']}")
    kb.adjust(1)
    await cb.message.answer(f"{tournament_text(t)}\n\nПодтверждённые ({len(ok)}):\n{names}"
                            + (f"\n\nОжидают проверки оплаты: {pending}" if pending else ""),
                            reply_markup=kb.as_markup())


@router.callback_query(F.data.regexp(r"^start:\d+$"))
async def org_start(cb: CallbackQuery, bot: Bot):
    t = db.get_tournament(int(cb.data.split(":")[1]))
    if not t or not can_manage(cb.from_user.id, t):
        await cb.answer("Нет доступа", show_alert=True)
        return
    try:
        out = engine.start(t["id"], int(time.time()))
    except ValueError as e:
        await cb.answer(str(e), show_alert=True)
        return
    await cb.answer("Турнир запущен")
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    for pending in db.list_entries(t["id"], "pending"):
        db.save_entry(t["id"], pending["user_id"], "rejected")
        await safe_send(bot, pending["user_id"], f"Регистрация на «{esc(t['title'])}» закрыта, ваша оплата не была подтверждена вовремя.")
    for m in db.round_matches(t["id"], 1):
        if m["p2"] is None:
            await safe_send(bot, m["p1"], f"🎟 «{esc(t['title'])}»: в первом раунде вам не нашлось пары — вы проходите дальше без игры.")
    await cb.message.answer("Сетка составлена, игроки получили свои матчи.")
    await handle_outcome(bot, out)


@router.callback_query(F.data.regexp(r"^cancelt:\d+$"))
async def org_cancel(cb: CallbackQuery, bot: Bot):
    t = db.get_tournament(int(cb.data.split(":")[1]))
    if not t or not can_manage(cb.from_user.id, t) or t["status"] != "open":
        await cb.answer("Нельзя отменить", show_alert=True)
        return
    db.set_tournament_status(t["id"], "cancelled")
    await cb.answer("Отменено")
    for e in db.list_entries(t["id"], "ok") + db.list_entries(t["id"], "pending"):
        await safe_send(bot, e["user_id"], f"Турнир «{esc(t['title'])}» отменён организатором. "
                                           "Если вы платили взнос, свяжитесь с организатором для возврата.")


# ---------------------------------------------------------------- владелец
@router.message(Command("addorg"))
async def add_org(m: Message):
    if m.from_user.id not in OWNERS:
        return
    parts = (m.text or "").split()
    if len(parts) != 2 or not parts[1].lstrip("-").isdigit():
        await m.answer("Использование: /addorg <telegram id>")
        return
    db.add_org(int(parts[1]))
    await m.answer("Организатор добавлен ✅")


@router.message(Command("delorg"))
async def del_org(m: Message):
    if m.from_user.id not in OWNERS:
        return
    parts = (m.text or "").split()
    if len(parts) != 2 or not parts[1].lstrip("-").isdigit():
        await m.answer("Использование: /delorg <telegram id>")
        return
    db.del_org(int(parts[1]))
    await m.answer("Организатор удалён.")


@router.message(Command("id"))
async def my_id(m: Message):
    await m.answer(f"Ваш Telegram ID: <code>{m.from_user.id}</code>")


# ---------------------------------------------------------------- запуск
async def main() -> None:
    if not TOKEN:
        raise SystemExit("Задайте BOT_TOKEN (см. .env.example)")
    logging.basicConfig(level=logging.INFO)
    db.init(DB_PATH)
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    dp.include_router(relay)  # последним, чтобы не перехватывать кнопки меню и состояния
    asyncio.create_task(scheduler(bot))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
