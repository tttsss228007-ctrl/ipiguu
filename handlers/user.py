from __future__ import annotations

import asyncio
import html
import logging
import re
import time

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

import db
from config import (
    ADMIN_IDS,
    CLASSES,
    MAX_SONGS_PER_USER,
    RATE_LIMIT_SECONDS,
    RESOLVE_LINKS,
)
from dedupe import find_duplicate, row_text, song_aliases
from handlers.admin import ADMIN_HELP_TEXT
from links import (
    MAX_TITLE_LENGTH,
    clean_file_name,
    clean_title,
    meaningful_text,
    resolve_title,
    url_key,
)

logger = logging.getLogger(__name__)

router = Router(name="user")
# Бот работает только в личных сообщениях.
router.message.filter(F.chat.type == ChatType.PRIVATE)

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
AUDIO_EXTENSIONS = (
    ".mp3",
    ".m4a",
    ".ogg",
    ".opus",
    ".flac",
    ".wav",
    ".aac",
    ".wma",
)
MAX_TEXT_LENGTH = 500
# Список песен одним сообщением: 20 строк по ~100 символов.
MAX_BATCH_TEXT = 2000
# Нумерация и маркеры списка в начале строки: «1. », «2) », «- », «• ».
LIST_MARKER_RE = re.compile(r"^\s*(?:[-–—•*·]+|\d{1,3}\s*[.)\]])\s*")

# user_id -> monotonic timestamp последней принятой заявки
_last_submission: dict[int, float] = {}
# user_id -> (song_id, время): ссылка сохранена, но название не прочиталось —
# ждём название текстом, чтобы подписать уже существующую заявку.
_pending_title: dict[int, tuple[int, float]] = {}
_pending_choice: dict[int, tuple[int, str, float, Message]] = {}
PENDING_TITLE_SECONDS = 900
PENDING_SIGN = "pt:sign"
PENDING_NEW = "pt:new"
_user_locks: dict[int, asyncio.Lock] = {}


def _peek_pending_title(user_id: int) -> int | None:
    pending = _pending_title.get(user_id)
    if pending is None:
        return None
    song_id, saved_at = pending
    if time.monotonic() - saved_at > PENDING_TITLE_SECONDS:
        _pending_title.pop(user_id, None)
        return None
    return song_id


def _clear_pending_title(user_id: int) -> None:
    _pending_title.pop(user_id, None)


def _lock_for(user_id: int) -> asyncio.Lock:
    lock = _user_locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _user_locks[user_id] = lock
    return lock


def pending_keyboard(song_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=f"✍️ Подписать №{song_id}", callback_data=PENDING_SIGN)
    builder.button(text="➕ Это новая заявка", callback_data=PENDING_NEW)
    builder.adjust(1)
    return builder.as_markup()


def split_songs(text: str) -> list[str]:
    """Разбивает список песен на отдельные заявки: по строкам и «;»."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    parts: list[str] = []
    for line in normalized.split("\n"):
        for chunk in line.split(";"):
            piece = LIST_MARKER_RE.sub("", chunk.strip())
            piece = re.sub(r"\s+", " ", piece).strip(" -–—|")
            if piece.endswith(":"):
                # «Список:» или «Слушай:» — это подпись, а не песня.
                piece = piece[:-1].strip(" -–—|")
            if not piece:
                continue
            if not URL_RE.search(piece) and not meaningful_text(piece):
                continue
            if len(piece) > MAX_TEXT_LENGTH:
                continue
            parts.append(piece)

    # Одна и та же строка дважды в одном сообщении — заявка одна.
    unique: list[str] = []
    seen: set[str] = set()
    for piece in parts:
        key = piece.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(piece)
    return unique


CLASS_PREFIX = "cls:"


def _user_full_name(user) -> str:
    if user is None:
        return "без имени"
    parts = [user.first_name or "", user.last_name or ""]
    return " ".join(part for part in parts if part).strip() or "без имени"


def _full_name(message: Message) -> str:
    return _user_full_name(message.from_user)


def class_label(value: str | None) -> str:
    return value or "без класса"


def _normalize_class(raw: str) -> str | None:
    value = raw.strip().lower()
    return value if value in CLASSES else None


def class_keyboard(current: str | None = None) -> InlineKeyboardMarkup:
    """Кнопки выбора класса: по три в ряд, текущий отмечен галочкой."""
    builder = InlineKeyboardBuilder()
    for name in CLASSES:
        text = f"✅ {name}" if name == current else name
        builder.button(text=text, callback_data=f"{CLASS_PREFIX}{name}")
    builder.adjust(3)
    return builder.as_markup()


async def _ask_class(
    message: Message, *, header: str | None = None
) -> None:
    current = await db.get_user_class(message.from_user.id) if message.from_user else None
    text = header or "Сначала выбери свой класс — потом присылай треки."
    text += "\n\nПоменять класс потом можно командой /class."
    await message.answer(text, reply_markup=class_keyboard(current))


async def _require_class(message: Message) -> str | None:
    """Класс из базы; если его нет — показываем кнопки и ничего не принимаем."""
    user = message.from_user
    if user is None:
        return None
    chosen = await db.get_user_class(user.id)
    if chosen in CLASSES:
        return chosen
    await _ask_class(message)
    return None


def _row_title(row) -> str:
    """Как показать заявку: текст человека, иначе найденное название, иначе ссылка."""
    raw = (row["title"] or "").strip()
    resolved = (row["resolved_title"] or "").strip()
    if resolved and not meaningful_text(raw):
        return resolved
    return raw or resolved or (row["url"] or "").strip() or "аудиофайл"


async def _notify_admin(
    bot: Bot,
    *,
    song_id: int,
    message: Message,
    kind: str,
    title: str | None,
    url: str | None,
    created_at: str,
    resolved_title: str | None = None,
    class_name: str | None = None,
) -> None:
    if not ADMIN_IDS:
        return

    user = message.from_user
    if user is None:
        return

    username = f"@{user.username}" if user.username else "без username"
    kind_label = {"text": "текст", "link": "ссылка", "audio": "аудиофайл"}[kind]

    lines = [
        f"🎵 <b>Новая заявка №{song_id}</b>",
        f"🎓 Класс: <b>{html.escape(class_label(class_name))}</b>",
        f"👤 {html.escape(_full_name(message))}",
        f"🔗 {html.escape(username)} · ID <code>{user.id}</code>",
        f"📅 {html.escape(created_at)}",
        f"📎 {kind_label}",
    ]
    if title:
        lines.append(f"📝 {html.escape(title)}")
    if resolved_title and resolved_title != title:
        lines.append(f"🎧 {html.escape(resolved_title)}")
    if url:
        lines.append(f"🌐 {html.escape(url)}")

    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                "\n".join(lines),
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            # Пересылаем оригинал: текст со ссылкой и аудио остаются как есть.
            await bot.copy_message(
                chat_id=admin_id,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
            )
        except Exception:
            logger.exception(
                "Не удалось отправить заявку №%s админу %s", song_id, admin_id
            )


async def _resolve_link(url: str | None) -> tuple[str | None, str | None, str | None]:
    """Название трека по ссылке: (название, источник, ключ ссылки)."""
    if not url:
        return None, None, None

    link_key = url_key(url)
    known = await db.find_title_by_url_key(link_key)
    if known:
        return known, "db", link_key
    if not RESOLVE_LINKS:
        return None, None, link_key

    found = await resolve_title(url)
    if found:
        return found[0], found[1], link_key
    return None, None, link_key


async def _create_song(
    message: Message,
    *,
    kind: str,
    title: str | None,
    url: str | None = None,
    file_id: str | None = None,
    class_name: str | None = None,
) -> tuple[int | None, str | None, str, object | None]:
    """Сохраняет одну заявку или находит её дубль.

    Возвращает (номер, найденное название, время, дубль).
    Если номер None — заявка уже была, в дубле лежит старая строка.
    """
    user = message.from_user
    assert user is not None

    created_at = db.now_str()
    resolved_title, resolved_via, link_key = await _resolve_link(url)

    aliases = song_aliases(
        title=title, resolved_title=resolved_title, url=url, file_id=file_id
    )
    existing = await db.get_user_songs(user.id, limit=1000)
    duplicate = find_duplicate(existing, aliases)
    if duplicate is not None:
        return None, resolved_title, created_at, duplicate

    song_id = await db.add_song(
        user_id=user.id,
        username=user.username,
        full_name=_full_name(message),
        chat_id=message.chat.id,
        message_id=message.message_id,
        kind=kind,
        title=title,
        url=url,
        file_id=file_id,
        created_at=created_at,
        resolved_title=resolved_title,
        resolved_via=resolved_via,
        link_key=link_key,
        class_name=class_name,
    )
    return song_id, resolved_title, created_at, None


async def _save_song(
    message: Message,
    bot: Bot,
    *,
    kind: str,
    title: str | None,
    url: str | None = None,
    file_id: str | None = None,
    ignore_rate_limit: bool = False,
) -> None:
    user = message.from_user
    if user is None:
        return

    class_name = await _require_class(message)
    if class_name is None:
        return

    async with _lock_for(user.id):
        now = time.monotonic()
        last = _last_submission.get(user.id)
        if (
            not ignore_rate_limit
            and last is not None
            and now - last < RATE_LIMIT_SECONDS
        ):
            await message.answer(
                "Слишком быстро 🙂 Подожди пару секунд и пришли ещё раз."
            )
            return

        if MAX_SONGS_PER_USER > 0:
            sent = await db.count_user_songs(user.id)
            if sent >= MAX_SONGS_PER_USER:
                await message.answer(
                    f"Ты уже отправил максимум заявок ({MAX_SONGS_PER_USER}). "
                    "Если нужно поменять — напиши организатору."
                )
                return

        song_id, resolved_title, created_at, duplicate = await _create_song(
            message,
            kind=kind,
            title=title,
            url=url,
            file_id=file_id,
            class_name=class_name,
        )
        if song_id is not None:
            _last_submission[user.id] = now

    if song_id is None and duplicate is not None:
        label = row_text(duplicate)[:120] or "этот трек"
        await message.answer(
            f"⏭ Этот трек уже есть: заявка №{duplicate['id']} — "
            f"«{html.escape(label)}».\nПовторно не добавляю."
        )
        return

    lines = [f"✅ Принято! Заявка №{song_id}."]
    bare_link = bool(url) and not meaningful_text(title or "")
    # Если человек прислал только ссылку — показываем, что за трек.
    if resolved_title and bare_link:
        lines.append(f"🎵 {html.escape(resolved_title)}")
    if bare_link and not resolved_title:
        _pending_title[user.id] = (song_id, time.monotonic())
        lines += [
            "",
            f"⚠️ Название не прочитал. Пришли его текстом — предложу подписать "
            f"заявку №{song_id} или добавить новую.",
        ]
    lines += [
        "Хочешь добавить ещё — просто пришли следующий трек.",
        "Свои заявки можно посмотреть командой /my",
    ]
    await message.answer("\n".join(lines))
    await _notify_admin(
        bot,
        song_id=song_id,
        message=message,
        kind=kind,
        title=title,
        url=url,
        created_at=created_at,
        resolved_title=resolved_title,
        class_name=class_name,
    )


def _part_url(part: str) -> str | None:
    match = URL_RE.search(part)
    return match.group(0).rstrip(".,;:!?)»\"'") if match else None


def _duplicate_lines(skipped: list[tuple[str, object]], limit: int = 10) -> list[str]:
    lines: list[str] = []
    for part, duplicate in skipped[:limit]:
        label = row_text(duplicate)[:80] or part[:80]
        lines.append(f"• «{html.escape(label)}» — уже №{duplicate['id']}")
    if len(skipped) > limit:
        lines.append(f"…и ещё {len(skipped) - limit}")
    return lines


async def _save_batch(message: Message, bot: Bot, parts: list[str]) -> None:
    """Список песен одним сообщением — каждая часть становится заявкой."""
    user = message.from_user
    if user is None:
        return

    class_name = await _require_class(message)
    if class_name is None:
        return

    async with _lock_for(user.id):
        now = time.monotonic()
        last = _last_submission.get(user.id)
        if last is not None and now - last < RATE_LIMIT_SECONDS:
            await message.answer(
                "Слишком быстро 🙂 Подожди пару секунд и пришли ещё раз."
            )
            return

        allowed = parts
        if MAX_SONGS_PER_USER > 0:
            sent = await db.count_user_songs(user.id)
            remaining = MAX_SONGS_PER_USER - sent
            if remaining <= 0:
                await message.answer(
                    f"Ты уже отправил максимум заявок ({MAX_SONGS_PER_USER}). "
                    "Если нужно поменять — напиши организатору."
                )
                return
            allowed = parts[:remaining]

        _last_submission[user.id] = now

        # Ссылки разбираем параллельно, чтобы длинный список не ждал по таймауту.
        urls = [_part_url(part) for part in allowed]
        resolved = await asyncio.gather(*(_resolve_link(url) for url in urls))

        existing = await db.get_user_songs(user.id, limit=1000)
        songs: list[dict] = []
        skipped: list[tuple[str, object]] = []
        for part, url, (resolved_title, resolved_via, link_key) in zip(
            allowed, urls, resolved
        ):
            aliases = song_aliases(
                title=part, resolved_title=resolved_title, url=url
            )
            duplicate = find_duplicate(existing + songs, aliases)
            if duplicate is not None:
                skipped.append((part, duplicate))
                continue

            song_id = await db.add_song(
                user_id=user.id,
                username=user.username,
                full_name=_full_name(message),
                chat_id=message.chat.id,
                message_id=message.message_id,
                kind="link" if url else "text",
                title=part,
                url=url,
                file_id=None,
                created_at=db.now_str(),
                resolved_title=resolved_title,
                resolved_via=resolved_via,
                link_key=link_key,
                class_name=class_name,
            )
            songs.append(
                {
                    "id": song_id,
                    "title": part,
                    "resolved": resolved_title,
                    "resolved_title": resolved_title,
                    "url": url,
                    "file_id": None,
                }
            )

    if not songs:
        lines = [
            f"⏭ Новых заявок нет — все эти треки уже есть ({len(skipped)}):"
        ]
        lines += _duplicate_lines(skipped)
        await message.answer("\n".join(lines))
        return

    if len(songs) == 1:
        song = songs[0]
        lines = [f"✅ Принято! Заявка №{song['id']}."]
        if song["resolved"] and not meaningful_text(song["title"]):
            lines.append(f"🎵 {html.escape(song['resolved'])}")
    else:
        lines = [
            f"✅ Принял заявок: {len(songs)} "
            f"(№{songs[0]['id']}–№{songs[-1]['id']})."
        ]
    if skipped:
        lines += ["", f"⏭ Пропустил дубли ({len(skipped)}):"]
        lines += _duplicate_lines(skipped)
    unresolved = [
        song for song in songs if song["url"] and not song["resolved"]
    ]
    if unresolved:
        first = unresolved[0]
        _pending_title[user.id] = (first["id"], time.monotonic())
        numbers = ", ".join(f"№{song['id']}" for song in unresolved)
        noun = "заявки" if len(unresolved) == 1 else "заявок"
        lines += [
            "",
            f"⚠️ Не прочитал название у {noun}: {numbers}. Пришли название "
            f"для №{first['id']} — предложу подписать её или добавить новую.",
        ]
    if len(allowed) < len(parts):
        lines.append(
            f"⚠️ Ещё {len(parts) - len(allowed)} не взял: лимит {MAX_SONGS_PER_USER} заявок."
        )
    lines += ["", "Свои заявки — /my"]
    await message.answer("\n".join(lines))
    await _notify_admin_batch(
        bot, message=message, songs=songs, class_name=class_name
    )


async def _notify_admin_batch(
    bot: Bot, *, message: Message, songs: list[dict], class_name: str | None = None
) -> None:
    if not ADMIN_IDS or not songs:
        return
    user = message.from_user
    if user is None:
        return

    username = f"@{user.username}" if user.username else "без username"
    lines = [
        f"🎵 <b>Новые заявки: {len(songs)}</b>",
        f"🎓 Класс: <b>{html.escape(class_label(class_name))}</b>",
        f"👤 {html.escape(_full_name(message))}",
        f"🔗 {html.escape(username)} · ID <code>{user.id}</code>",
        f"📅 {html.escape(db.now_str())}",
        "",
    ]
    for song in songs:
        is_link_only = not meaningful_text(song["title"])
        label = song["resolved"] if song["resolved"] and is_link_only else song["title"]
        lines.append(f"№{song['id']} — {html.escape(label[:120])}")

    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                "\n".join(lines),
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            # Оригинал пересылаем один раз, а не на каждую песню.
            await bot.copy_message(
                chat_id=admin_id,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
            )
        except Exception:
            logger.exception(
                "Не удалось отправить список заявок админу %s", admin_id
            )


def _admin_command_list() -> str:
    commands: list[str] = []
    for line in ADMIN_HELP_TEXT.splitlines():
        command = line.split(" ", 1)[0].strip()
        if command.startswith("/") and command not in commands:
            commands.append(command)
    return " ".join(commands)


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    user = message.from_user
    name = html.escape(user.first_name if user else "друг")
    chosen = await db.get_user_class(user.id) if user else None

    lines = [f"Привет, {name}!", ""]
    if chosen in CLASSES:
        lines += [
            f"🎓 Твой класс: <b>{html.escape(chosen)}</b> · поменять — /class",
            "",
        ]
    else:
        lines += ["🎓 Сначала выбери свой класс — кнопки ниже.", ""]

    lines += [
        "Пришли трек: название текстом, ссылку или аудиофайл.",
        "Можно сразу списком — каждая песня с новой строки, я разобью на отдельные заявки.",
        "",
        "Свои заявки — /my · помощь — /help",
    ]

    if user and user.id in ADMIN_IDS:
        lines += [
            "",
            f"👑 Ты админ. Команды: {_admin_command_list()}",
            "Подробнее — /admin",
        ]

    markup = None if chosen in CLASSES else class_keyboard(chosen)
    await message.answer("\n".join(lines), reply_markup=markup)


@router.message(Command("class"))
async def cmd_class(message: Message, command: CommandObject) -> None:
    user = message.from_user
    if user is None:
        return

    raw = (command.args or "").strip()
    if raw:
        value = _normalize_class(raw)
        if value is None:
            await message.answer(
                "Такого класса нет. Доступные: " + ", ".join(CLASSES)
            )
            return
        moved = await db.set_user_class(
            user.id,
            value,
            full_name=_user_full_name(user),
            username=user.username,
        )
        tail = (
            f"Старые заявки тоже отнесены к {value}: {moved}."
            if moved
            else "Новые заявки пойдут с этой пометкой."
        )
        await message.answer(
            f"🎓 Готово! Твой класс: <b>{html.escape(value)}</b>.\n{tail}"
        )
        return

    current = await db.get_user_class(user.id)
    if current in CLASSES:
        header = f"🎓 Сейчас твой класс: <b>{html.escape(current)}</b>."
    else:
        header = "🎓 Выбери свой класс."
    await message.answer(
        header + "\nВсе твои заявки — и старые, и новые — будут отнесены к выбранному классу.",
        reply_markup=class_keyboard(current),
    )


@router.callback_query(F.data.startswith(CLASS_PREFIX))
async def callback_class(callback: CallbackQuery) -> None:
    user = callback.from_user
    value = _normalize_class((callback.data or "")[len(CLASS_PREFIX):])
    if value is None:
        await callback.answer("Такого класса нет.", show_alert=True)
        return

    moved = await db.set_user_class(
        user.id,
        value,
        full_name=_user_full_name(user),
        username=user.username,
    )
    await callback.answer(f"Класс: {value}")

    text = (
        f"🎓 Твой класс: <b>{html.escape(value)}</b>.\n\n"
        "Присылай трек: название, ссылку или аудиофайл.\n"
        + (
            f"Старые заявки тоже отнесены к {html.escape(value)}: {moved}.\n"
            if moved
            else ""
        )
        + "Поменять класс — /class"
    )
    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text(text)
        except Exception:
            await callback.message.answer(text)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    lines = [
        "<b>Как отправить заявку</b>",
        "Выбранный класс сохраняется за тобой, и все твои заявки — старые и новые — относятся к нему.",
        "Пришли в этот чат название песни, ссылку на трек или аудиофайл.",
        "Бот сохранит заявку и передаст её организатору. Один и тот же трек "
        "второй раз не добавится — бот покажет номер уже существующей заявки.",
        "",
        "Можно сразу список: каждая песня с новой строки (нумерация «1.» и «-» "
        "не мешает) или через «;» — бот разобьёт на отдельные заявки.",
        "",
        "<b>Команды</b>",
        "/start — инструкция",
        "/class — выбрать или поменять класс",
        "/my — мои заявки",
        "/help — эта справка",
        "",
        "Заявки других людей увидеть нельзя.",
    ]
    if message.from_user and message.from_user.id in ADMIN_IDS:
        lines += ["", "<b>👑 Админ-команды</b>", ADMIN_HELP_TEXT]
    await message.answer("\n".join(lines))


@router.message(Command("my"))
async def cmd_my(message: Message) -> None:
    user = message.from_user
    if user is None:
        return

    current = await db.get_user_class(user.id)
    rows = await db.get_user_songs(user.id)
    if not rows:
        header = (
            f"🎓 Твой класс: <b>{html.escape(current)}</b>\n\n"
            if current in CLASSES
            else "🎓 Класс ещё не выбран — /class\n\n"
        )
        await message.answer(
            header
            + "Ты ещё не присылал заявки.\n"
            "Пришли название, ссылку или аудиофайл — и трек попадёт в список."
        )
        return

    header = (
        f"🎓 Твой класс: <b>{html.escape(current)}</b>"
        if current in CLASSES
        else "🎓 Класс не выбран — /class"
    )
    lines = [f"<b>Твои заявки</b> ({len(rows)})", header, ""]
    for row in rows:
        icon = "✅" if row["status"] == "played" else "🕓"
        badge = f" [{html.escape(row['class'])}]" if row["class"] else ""
        title = html.escape(_row_title(row)[:120])
        lines.append(f"{icon} <b>№{row['id']}</b>{badge} — {title}")
    lines += ["", "🕓 — ещё не сыграна · ✅ — уже сыграна"]

    await message.answer("\n".join(lines))


@router.message(F.text.startswith("/"))
async def unknown_command(message: Message) -> None:
    await message.answer("Неизвестная команда. Список команд — /help")


@router.message(F.audio)
async def handle_audio(message: Message, bot: Bot) -> None:
    audio = message.audio
    if audio is None:
        return
    parts = [(audio.performer or "").strip(), (audio.title or "").strip()]
    combined = " — ".join(part for part in parts if part)
    if meaningful_text(combined):
        title = clean_title(combined)
    else:
        title = clean_file_name(audio.file_name or "") or "Аудиофайл"
    await _save_song(message, bot, kind="audio", title=title, file_id=audio.file_id)


@router.message(F.document)
async def handle_document(message: Message, bot: Bot) -> None:
    document = message.document
    if document is None:
        return

    file_name = (document.file_name or "").lower()
    mime_type = document.mime_type or ""
    is_audio = mime_type.startswith("audio/") or file_name.endswith(AUDIO_EXTENSIONS)

    if not is_audio:
        await message.answer(
            "Такой файл я не принимаю. Пришли аудиофайл (mp3, m4a, ogg и т.п.), "
            "ссылку на трек или название песни текстом."
        )
        return

    title = clean_file_name(document.file_name or "") or "Аудиофайл"
    await _save_song(message, bot, kind="audio", title=title, file_id=document.file_id)


async def _process_text(
    message: Message,
    bot: Bot,
    text: str,
    *,
    ignore_rate_limit: bool = False,
) -> None:
    parts = split_songs(text)
    if len(parts) > 1:
        await _save_batch(message, bot, parts)
        return

    if not parts:
        if len(text) > MAX_TEXT_LENGTH:
            await message.answer(
                f"Слишком длинное сообщение. Максимум {MAX_TEXT_LENGTH} символов."
            )
        else:
            await message.answer(
                "Не понял заявку 🤔 Пришли название песни, ссылку на трек "
                "или аудиофайл.\nНапример: «Мираж — Музыка нас связала»."
            )
        return

    part = parts[0]
    match = URL_RE.search(part)
    url = match.group(0).rstrip(".,;:!?)»\"'") if match else None
    kind = "link" if url else "text"
    await _save_song(
        message,
        bot,
        kind=kind,
        title=part,
        url=url,
        ignore_rate_limit=ignore_rate_limit,
    )


@router.message(F.text)
async def handle_text(message: Message, bot: Bot) -> None:
    text = (message.text or "").strip()
    if not text or text.startswith("/"):
        return
    if len(text) > MAX_BATCH_TEXT:
        await message.answer(
            f"Слишком длинное сообщение. Максимум {MAX_BATCH_TEXT} символов."
        )
        return

    user = message.from_user
    if (
        user is not None
        and not URL_RE.search(text)
        and len(split_songs(text)) == 1
    ):
        pending_id = _peek_pending_title(user.id)
        if pending_id is not None:
            title = re.sub(r"\s+", " ", text).strip()[:MAX_TITLE_LENGTH]
            if meaningful_text(title):
                _pending_choice[user.id] = (
                    pending_id,
                    title,
                    time.monotonic(),
                    message,
                )
                await message.answer(
                    f"Похоже, это название для заявки №{pending_id}. "
                    "Подписать её или добавить как новую заявку?",
                    reply_markup=pending_keyboard(pending_id),
                )
                return

    await _process_text(message, bot, text)


@router.callback_query(F.data == PENDING_SIGN)
@router.callback_query(F.data == PENDING_NEW)
async def callback_pending(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    choice = _pending_choice.pop(user.id, None)
    if choice is None:
        await callback.answer("Уже неактуально", show_alert=True)
        return

    song_id, title, saved_at, source = choice
    if time.monotonic() - saved_at > PENDING_TITLE_SECONDS:
        _clear_pending_title(user.id)
        await callback.answer("Уже неактуально", show_alert=True)
        return

    if callback.data == PENDING_SIGN:
        _clear_pending_title(user.id)
        if await db.set_song_title(song_id, title):
            text = f"✅ Подписал заявку №{song_id}: «{html.escape(title)}»."
            await callback.answer("Подписано")
        else:
            text = f"Заявка №{song_id} уже удалена."
            await callback.answer("Заявки нет", show_alert=True)
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_text(text)
            except Exception:
                pass
        return

    _clear_pending_title(user.id)
    await callback.answer("Добавляю")
    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_text("➕ Добавляю как новую заявку.")
        except Exception:
            pass
    await _process_text(source, bot, title, ignore_rate_limit=True)


@router.message()
async def handle_other(message: Message) -> None:
    if message.from_user and await db.get_user_class(message.from_user.id) not in CLASSES:
        await _ask_class(message)
        return
    await message.answer(
        "Я принимаю только название песни текстом, ссылку на трек или аудиофайл.\n"
        "Например: «Мираж — Музыка нас связала» или ссылку на YouTube."
    )
