from __future__ import annotations

import csv
import html
import io
import logging
from collections import Counter
from datetime import datetime

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

import db
from config import ADMIN_IDS, PAGE_SIZE

logger = logging.getLogger(__name__)

router = Router(name="admin")
# Админ-команды только в личке и только для владельцев.
router.message.filter(F.chat.type == ChatType.PRIVATE, F.from_user.id.in_(ADMIN_IDS))
router.callback_query.filter(
    F.message.chat.type == ChatType.PRIVATE, F.from_user.id.in_(ADMIN_IDS)
)


def _parse_id(raw: str | None) -> int | None:
    if not raw:
        return None
    first = raw.strip().split()[0] if raw.strip() else ""
    try:
        return int(first)
    except ValueError:
        return None


async def _render_list(
    page: int,
) -> tuple[str, InlineKeyboardMarkup | None] | None:
    total = await db.count_songs()
    if total == 0:
        return None

    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(page, 1), pages)
    rows = await db.list_songs((page - 1) * PAGE_SIZE, PAGE_SIZE)

    lines = [f"<b>Заявки</b> · стр. {page}/{pages} · всего {total}", ""]
    for row in rows:
        icon = "✅" if row["status"] == "played" else "🕓"
        title = html.escape((row["title"] or row["url"] or "аудиофайл")[:60])
        if row["username"]:
            who = "@" + html.escape(row["username"])
        else:
            who = html.escape(row["full_name"] or "—")
        lines.append(f"{icon} <b>№{row['id']}</b> {title} — {who}")

    lines += ["", "<i>/played N — сыграно · /del N — удалить</i>"]

    markup: InlineKeyboardMarkup | None = None
    if pages > 1:
        builder = InlineKeyboardBuilder()
        if page > 1:
            builder.button(text="◀ Назад", callback_data=f"alist:{page - 1}")
        builder.button(text=f"{page}/{pages}", callback_data="noop")
        if page < pages:
            builder.button(text="Вперёд ▶", callback_data=f"alist:{page + 1}")
        markup = builder.as_markup()

    return "\n".join(lines), markup


@router.message(Command("admin"))
@router.message(Command("ahelp"))
async def cmd_admin_help(message: Message) -> None:
    await message.answer(
        "<b>Админ-команды</b>\n"
        "/list [стр.] — все заявки\n"
        "/top [N] — самые частые заявки\n"
        "/export — CSV: ссылка, текст, время\n"
        "/stats — статистика\n"
        "/played N — отметить заявку сыгранной\n"
        "/del N — удалить заявку\n\n"
        "Номера заявок видны в /list и в уведомлениях."
    )


@router.message(Command("list"))
async def cmd_list(message: Message, command: CommandObject) -> None:
    page = _parse_id(command.args) or 1
    rendered = await _render_list(page)
    if rendered is None:
        await message.answer("Заявок пока нет.")
        return
    text, markup = rendered
    await message.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith("alist:"))
async def callback_list(callback: CallbackQuery) -> None:
    page = _parse_id(callback.data.split(":", 1)[1]) if callback.data else 1
    rendered = await _render_list(page or 1)
    if rendered is None:
        await callback.answer("Заявок пока нет.", show_alert=True)
        return
    text, markup = rendered
    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(text, reply_markup=markup)
        except Exception:
            await callback.message.answer(text, reply_markup=markup)
    await callback.answer()


@router.callback_query(F.data == "noop")
async def callback_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@router.message(Command("played"))
async def cmd_played(message: Message, command: CommandObject) -> None:
    song_id = _parse_id(command.args)
    if song_id is None:
        await message.answer("Укажи номер заявки: /played 12")
        return
    if await db.set_status(song_id, "played"):
        await message.answer(f"✅ Заявка №{song_id} отмечена сыгранной.")
    else:
        await message.answer(f"Заявка №{song_id} не найдена.")


@router.message(Command("del"))
async def cmd_delete(message: Message, command: CommandObject) -> None:
    song_id = _parse_id(command.args)
    if song_id is None:
        await message.answer("Укажи номер заявки: /del 12")
        return
    if await db.delete_song(song_id):
        await message.answer(f"🗑 Заявка №{song_id} удалена.")
    else:
        await message.answer(f"Заявка №{song_id} не найдена.")


@router.message(Command("stats"))
async def cmd_stats(message: Message) -> None:
    data = await db.stats()
    await message.answer(
        "<b>📊 Статистика</b>\n"
        f"Всего заявок: {data['total']}\n"
        f"Уникальных участников: {data['users']}\n"
        f"🕓 Ещё не сыграно: {data['new']}\n"
        f"✅ Сыграно: {data['played']}\n"
        f"📅 Сегодня: {data['today']}"
    )


@router.message(Command("export"))
async def cmd_export(message: Message) -> None:
    rows = await db.all_songs()
    if not rows:
        await message.answer("Заявок пока нет — экспортировать нечего.")
        return

    data = _build_csv(rows)
    filename = f"songs_{datetime.now():%Y%m%d_%H%M}.csv"
    await message.answer_document(
        BufferedInputFile(data, filename=filename),
        caption=f"CSV: {len(rows)} заявок.",
    )


def _song_text(row) -> str:
    """Что человек прислал: текст заявки или название трека."""
    return (row["title"] or "").strip() or (row["url"] or "").strip()


def _song_key(row) -> str:
    """Ключ склейки: ссылка важнее текста, регистр и пробелы не важны."""
    if row["url"]:
        return "url:" + row["url"].strip().lower()
    text = _song_text(row).lower()
    return "text:" + " ".join(text.split())


def _popularity(rows: list) -> Counter:
    return Counter(_song_key(row) for row in rows)


@router.message(Command("top"))
async def cmd_top(message: Message, command: CommandObject) -> None:
    limit = _parse_id(command.args) or 10
    limit = max(1, min(limit, 50))
    rows = await db.all_songs()
    if not rows:
        await message.answer("Заявок пока нет.")
        return

    counts = _popularity(rows)
    labels: dict[str, str] = {}
    for row in rows:
        key = _song_key(row)
        if key not in labels:
            labels[key] = _song_text(row) or "аудиофайл"

    ordered = sorted(counts.items(), key=lambda item: (-item[1], labels[item[0]].lower()))
    lines = [f"<b>Топ заявок</b> · всего {len(rows)}", ""]
    for place, (key, count) in enumerate(ordered[:limit], start=1):
        title = html.escape(labels[key][:100])
        lines.append(f"{place}. <b>{count}×</b> — {title}")

    await message.answer("\n".join(lines))


def _build_csv(rows: list) -> bytes:
    """CSV: только ссылка, текст и время. Сначала самые частые заявки."""
    counts = _popularity(rows)
    ordered = sorted(
        rows,
        key=lambda row: (-counts[_song_key(row)], row["created_at"], row["id"]),
    )

    buffer = io.StringIO()
    buffer.write("\ufeff")  # BOM, чтобы Excel корректно открыл UTF-8
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(["Ссылка", "Текст", "Время"])
    for row in ordered:
        writer.writerow([row["url"] or "", _song_text(row), row["created_at"]])

    return buffer.getvalue().encode("utf-8")
