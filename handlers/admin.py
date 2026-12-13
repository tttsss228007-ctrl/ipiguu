from __future__ import annotations

import asyncio
import csv
import html
import io
import logging
import re
from collections import Counter
from datetime import datetime

from aiogram import Bot, F, Router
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
from config import ADMIN_IDS, CLASSES, PAGE_SIZE, RESOLVE_LINKS
from dedupe import row_aliases, row_text
from links import (
    GENERIC_TEXTS,
    URL_RE,
    resolve_title,
)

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
        badge = f"🎓 {html.escape(row['class'])} · " if row["class"] else ""
        title = html.escape(row_text(row)[:60] or "аудиофайл")
        if row["username"]:
            who = "@" + html.escape(row["username"])
        else:
            who = html.escape(row["full_name"] or "—")
        lines.append(f"{icon} <b>№{row['id']}</b> {badge}{title} — {who}")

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


# Один список для /admin, /ahelp и админской части /help.
ADMIN_HELP_TEXT = (
    "/list [стр.] — все заявки\n"
    "/top [N] — самые частые заявки\n"
    "/classes — заявки и участники по классам\n"
    "/export — CSV: ссылка, текст, класс, кто\n"
    "/stats — статистика\n"
    "/played N — отметить заявку сыгранной\n"
    "/del N — удалить заявку\n"
    "/renumber — сжать номера заявок (1..N)\n"
    "/dupes — показать повторы у одного человека\n"
    "/dupes del — удалить повторы (оставить первый)\n"
    "/resolve URL — что бот видит в ссылке\n"
    "/enrich — добрать названия у старых ссылок\n"
    "/admin — этот список"
)


@router.message(Command("admin"))
@router.message(Command("ahelp"))
async def cmd_admin_help(message: Message) -> None:
    await message.answer(
        "<b>👑 Админ-команды</b>\n"
        + ADMIN_HELP_TEXT
        + "\n\nНомера заявок видны в /list и в уведомлениях."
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
    if not await db.delete_song(song_id):
        await message.answer(f"Заявка №{song_id} не найдена.")
        return

    total = await db.renumber_songs()
    if total == 0:
        await message.answer("🗑 Удалено. Заявок не осталось.")
    else:
        await message.answer(
            f"🗑 Удалено. Осталось заявок: {total} (номера 1–{total})."
        )


@router.message(Command("renumber"))
async def cmd_renumber(message: Message) -> None:
    total = await db.renumber_songs()
    if total == 0:
        await message.answer("Заявок нет — следующая получит №1.")
    else:
        await message.answer(f"🔢 Готово: заявки перенумерованы 1–{total}.")


def _duplicate_groups(rows: list) -> list[list]:
    """Повторы внутри заявок одного человека (разные люди — не дубли)."""
    by_user: dict[int, list] = {}
    for row in rows:
        by_user.setdefault(row["user_id"], []).append(row)

    groups: list[list] = []
    for user_rows in by_user.values():
        for group in _song_groups(user_rows):
            if len(group) > 1:
                groups.append(sorted(group, key=lambda row: row["id"]))
    groups.sort(key=lambda group: (-len(group), group[0]["id"]))
    return groups


async def _send_chunks(message: Message, lines: list[str], limit: int = 3500) -> None:
    chunk: list[str] = []
    size = 0
    for line in lines:
        if chunk and size + len(line) + 1 > limit:
            await message.answer("\n".join(chunk))
            chunk, size = [], 0
        chunk.append(line)
        size += len(line) + 1
    if chunk:
        await message.answer("\n".join(chunk))


@router.message(Command("dupes"))
async def cmd_dupes(message: Message, command: CommandObject) -> None:
    rows = await db.all_songs()
    groups = _duplicate_groups(rows)
    if not groups:
        await message.answer("Дублей нет — у каждого человека все заявки разные.")
        return

    arg = (command.args or "").strip().lower()
    if arg in {"del", "delete", "удалить", "чистка"}:
        removed = 0
        for group in groups:
            for row in group[1:]:
                if await db.delete_song(row["id"]):
                    removed += 1
        total = await db.renumber_songs()
        if total:
            await message.answer(
                f"🗑 Удалено дублей: {removed}. "
                f"Осталось заявок: {total} (номера 1–{total})."
            )
        else:
            await message.answer(f"🗑 Удалено дублей: {removed}. Заявок не осталось.")
        return

    lines = [f"<b>🔁 Дубли заявок</b> · групп: {len(groups)}", ""]
    for group in groups:
        first = group[0]
        who = (
            "@" + first["username"]
            if first["username"]
            else (first["full_name"] or "без имени")
        )
        label = _display_label(group)[:90]
        numbers = ", ".join(f"№{row['id']}" for row in group)
        lines.append(f"<b>{html.escape(who)}</b> — {html.escape(label)}")
        lines.append(f"{numbers} · оставить №{first['id']}")
        lines.append("")
    lines.append("Удалить лишние и перенумеровать: /dupes del")
    await _send_chunks(message, lines)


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


@router.message(Command("classes"))
async def cmd_classes(message: Message) -> None:
    song_stats = await db.class_song_stats()
    chosen = await db.class_user_counts()
    if not song_stats and not chosen:
        await message.answer(
            "Пока никто не выбрал класс. Сводка появится вместе с заявками."
        )
        return

    by_class = {
        str(row["class"] or ""): (int(row["songs"]), int(row["users"]))
        for row in song_stats
    }
    order = {name: index for index, name in enumerate(CLASSES)}
    entries = [
        (name, *by_class.get(name, (0, 0)))
        for name in CLASSES
    ]
    entries.sort(key=lambda item: (-item[1], order[item[0]]))

    lines = ["<b>🎓 Заявки по классам</b>", ""]
    for name, songs, users in entries:
        lines.append(
            f"<b>{html.escape(name)}</b> — {songs} заявок · {users} участников"
        )
    no_class = by_class.get("", (0, 0))
    if no_class[0] or no_class[1]:
        lines.append(
            f"<b>без класса</b> — {no_class[0]} заявок · {no_class[1]} участников"
        )
    lines += ["", f"Всего выбрали класс: {sum(chosen.values())}"]
    await message.answer("\n".join(lines))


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
        caption=f"CSV: {len(rows)} заявок — ссылка, текст, класс, кто.",
    )


def _song_groups(rows: list) -> list[list]:
    """Группы одинаковых заявок: склейка и по названию, и по ссылке."""
    parent = list(range(len(rows)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    seen: dict[str, int] = {}
    for index, row in enumerate(rows):
        for alias in row_aliases(row):
            if alias in seen:
                union(index, seen[alias])
            else:
                seen[alias] = index

    groups: dict[int, list] = {}
    for index, row in enumerate(rows):
        groups.setdefault(find(index), []).append(row)
    return list(groups.values())


def _display_label(members: list) -> str:
    """Красивое название группы: найденное имя трека важнее всего."""
    resolved = [
        row["resolved_title"].strip()
        for row in members
        if (row["resolved_title"] or "").strip()
    ]
    if resolved:
        return Counter(resolved).most_common(1)[0][0]

    titles: list[str] = []
    links: list[str] = []
    for row in members:
        raw = (row["title"] or "").strip()
        without_url = re.sub(r"\s+", " ", URL_RE.sub(" ", raw)).strip()
        if len(without_url) >= 3 and without_url.lower() not in GENERIC_TEXTS:
            titles.append(without_url)
        elif row["url"]:
            links.append(row["url"].strip())
    if titles:
        return Counter(titles).most_common(1)[0][0]
    if links:
        return Counter(links).most_common(1)[0][0]
    for row in members:
        text = row_text(row)
        if text:
            return text
    return "аудиофайл"


def _group_sizes(rows: list) -> dict[int, int]:
    sizes: dict[int, int] = {}
    for members in _song_groups(rows):
        for row in members:
            sizes[row["id"]] = len(members)
    return sizes


@router.message(Command("top"))
async def cmd_top(message: Message, command: CommandObject) -> None:
    limit = _parse_id(command.args) or 10
    limit = max(1, min(limit, 50))
    rows = await db.all_songs()
    if not rows:
        await message.answer("Заявок пока нет.")
        return

    groups = _song_groups(rows)
    groups.sort(key=lambda members: (-len(members), _display_label(members).lower()))
    lines = [f"<b>Топ заявок</b> · всего {len(rows)}", ""]
    for place, members in enumerate(groups[:limit], start=1):
        title = html.escape(_display_label(members)[:100])
        lines.append(f"{place}. <b>{len(members)}×</b> — {title}")

    await message.answer("\n".join(lines))


def _who(row) -> str:
    """Кто прислал заявку: имя и @username."""
    name = (row["full_name"] or "").strip()
    username = (row["username"] or "").strip()
    if username:
        return f"{name} @{username}".strip()
    return name or "—"


def _csv_cell(value: str | None) -> str:
    text = str(value or "")
    if text.startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + text
    return text


def _build_csv(rows: list) -> bytes:
    """CSV: ссылка, текст, класс и кто. Сначала самые частые заявки."""
    sizes = _group_sizes(rows)
    ordered = sorted(
        rows,
        key=lambda row: (-sizes[row["id"]], row["created_at"], row["id"]),
    )

    buffer = io.StringIO()
    buffer.write("\ufeff")  # BOM, чтобы Excel корректно открыл UTF-8
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(["Ссылка", "Текст", "Класс", "Кто"])
    for row in ordered:
        writer.writerow(
            [
                _csv_cell(row["url"]),
                _csv_cell(row_text(row)),
                _csv_cell(row["class"]),
                _csv_cell(_who(row)),
            ]
        )

    return buffer.getvalue().encode("utf-8")


@router.message(Command("resolve"))
async def cmd_resolve(message: Message, command: CommandObject) -> None:
    raw = (command.args or "").strip()
    match = URL_RE.search(raw)
    if not match:
        await message.answer("Пришли ссылку: <code>/resolve https://…</code>")
        return

    await message.answer("🔎 Смотрю ссылку…")
    url = match.group(0).rstrip(".,;:!?)»\"'")
    found = await resolve_title(url)
    if not found:
        hint = ""
        if "music.yandex." in url.lower():
            hint = (
                "\n\nЯндекс.Музыка с зарубежного сервера отдаёт заглушку. "
                "Нужен российский прокси (YANDEX_PROXY_URL)."
            )
        await message.answer("Не получилось вытащить название." + hint)
        return
    title, source = found
    await message.answer(
        f"🎵 {html.escape(title)}\n<i>источник: {html.escape(source)}</i>"
    )


_enrich_lock = asyncio.Lock()
_enrich_task: asyncio.Task | None = None


async def _notify_admins(bot: Bot, text: str) -> None:
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, text)
        except Exception:
            logger.exception("Не удалось отправить сообщение админу %s", admin_id)


async def _run_enrich(bot: Bot, force: bool) -> None:
    done = failed = 0
    try:
        async with _enrich_lock:
            rows = await db.songs_missing_titles(force=force)
            for row in rows:
                found = await resolve_title(row["url"] or "")
                if found and await db.set_resolved_title(row["id"], found[0], found[1]):
                    done += 1
                else:
                    failed += 1
                    await db.mark_enrich_failed(row["id"])
                await asyncio.sleep(0.5)
    except Exception:
        logger.exception("Разбор названий по ссылкам сорвался")
        await _notify_admins(bot, "⚠️ Разбор ссылок сорвался, подробности в логах.")
        return

    if done or failed:
        text = f"🔗 Разбор ссылок: {done} из {done + failed} готово."
        if failed:
            text += f"\n{failed} не отдали название — остались как были."
        await _notify_admins(bot, text)


def start_enrich(bot: Bot, *, force: bool = False) -> bool:
    """Запускает разбор в фоне. False — если он уже идёт."""
    global _enrich_task
    if _enrich_task is not None and not _enrich_task.done():
        return False
    _enrich_task = asyncio.create_task(_run_enrich(bot, force))
    return True


async def enrich_on_startup(bot: Bot) -> None:
    """После деплоя догоняем названия у ссылок, сохранённых раньше."""
    if not RESOLVE_LINKS:
        return
    try:
        pending = await db.count_songs_missing_titles()
    except Exception:
        logger.exception("Не удалось посчитать ссылки без названий")
        return
    if not pending:
        return
    logger.info("Разбираю названия старых ссылок: %s", pending)
    start_enrich(bot)


@router.message(Command("enrich"))
async def cmd_enrich(message: Message, command: CommandObject, bot: Bot) -> None:
    if not RESOLVE_LINKS:
        await message.answer("Разбор ссылок выключен: <code>RESOLVE_LINKS=0</code>.")
        return

    force = (command.args or "").strip().lower() in {"force", "all", "все", "заново"}
    pending = await db.count_songs_missing_titles(force=force)
    if not pending:
        await message.answer("Все ссылки уже разобраны.")
        return
    if not start_enrich(bot, force=force):
        await message.answer("Разбор уже идёт, дождись отчёта.")
        return
    await message.answer(f"🔗 Разбираю ссылок: {pending}. Напишу, когда закончу.")
