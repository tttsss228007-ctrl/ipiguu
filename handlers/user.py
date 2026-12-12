from __future__ import annotations

import asyncio
import html
import logging
import re
import time

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandStart
from aiogram.types import LinkPreviewOptions, Message

import db
from config import (
    ADMIN_IDS,
    MAX_SONGS_PER_USER,
    RATE_LIMIT_SECONDS,
    RESOLVE_LINKS,
)
from links import (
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


def _full_name(message: Message) -> str:
    user = message.from_user
    if user is None:
        return "без имени"
    parts = [user.first_name or "", user.last_name or ""]
    return " ".join(part for part in parts if part).strip() or "без имени"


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
) -> tuple[int, str | None, str]:
    """Сохраняет одну заявку. Возвращает (номер, найденное название, время)."""
    user = message.from_user
    assert user is not None

    created_at = db.now_str()
    resolved_title, resolved_via, link_key = await _resolve_link(url)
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
    )
    return song_id, resolved_title, created_at


async def _save_song(
    message: Message,
    bot: Bot,
    *,
    kind: str,
    title: str | None,
    url: str | None = None,
    file_id: str | None = None,
) -> None:
    user = message.from_user
    if user is None:
        return

    now = time.monotonic()
    last = _last_submission.get(user.id)
    if last is not None and now - last < RATE_LIMIT_SECONDS:
        await message.answer("Слишком быстро 🙂 Подожди пару секунд и пришли ещё раз.")
        return

    if MAX_SONGS_PER_USER > 0:
        sent = await db.count_user_songs(user.id)
        if sent >= MAX_SONGS_PER_USER:
            await message.answer(
                f"Ты уже отправил максимум заявок ({MAX_SONGS_PER_USER}). "
                "Если нужно поменять — напиши организатору."
            )
            return

    _last_submission[user.id] = now
    song_id, resolved_title, created_at = await _create_song(
        message, kind=kind, title=title, url=url, file_id=file_id
    )

    lines = [f"✅ Принято! Заявка №{song_id}."]
    # Если человек прислал только ссылку — показываем, что за трек.
    if resolved_title and not meaningful_text(title or ""):
        lines.append(f"🎵 {html.escape(resolved_title)}")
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
    )


def _part_url(part: str) -> str | None:
    match = URL_RE.search(part)
    return match.group(0).rstrip(".,;:!?)»\"'") if match else None


async def _save_batch(message: Message, bot: Bot, parts: list[str]) -> None:
    """Список песен одним сообщением — каждая часть становится заявкой."""
    user = message.from_user
    if user is None:
        return

    now = time.monotonic()
    last = _last_submission.get(user.id)
    if last is not None and now - last < RATE_LIMIT_SECONDS:
        await message.answer("Слишком быстро 🙂 Подожди пару секунд и пришли ещё раз.")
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

    songs: list[dict] = []
    for part, url, (resolved_title, resolved_via, link_key) in zip(
        allowed, urls, resolved
    ):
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
        )
        songs.append({"id": song_id, "title": part, "resolved": resolved_title})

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
    if len(allowed) < len(parts):
        lines.append(
            f"⚠️ Ещё {len(parts) - len(allowed)} не взял: лимит {MAX_SONGS_PER_USER} заявок."
        )
    lines += ["", "Свои заявки — /my"]
    await message.answer("\n".join(lines))
    await _notify_admin_batch(bot, message=message, songs=songs)


async def _notify_admin_batch(
    bot: Bot, *, message: Message, songs: list[dict]
) -> None:
    if not ADMIN_IDS or not songs:
        return
    user = message.from_user
    if user is None:
        return

    username = f"@{user.username}" if user.username else "без username"
    lines = [
        f"🎵 <b>Новые заявки: {len(songs)}</b>",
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


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    name = html.escape(message.from_user.first_name if message.from_user else "друг")
    lines = [
        f"Привет, {name}!",
        "",
        "Пришли трек: название текстом, ссылку или аудиофайл.",
        "Можно сразу списком — каждая песня с новой строки, я разобью на отдельные заявки.",
        "",
        "Свои заявки — /my · помощь — /help",
    ]

    if message.from_user and message.from_user.id in ADMIN_IDS:
        lines += [
            "",
            "👑 Ты админ. Команды: /list /top /export /stats /played /del /renumber /resolve /enrich",
        ]

    await message.answer("\n".join(lines))


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    lines = [
        "<b>Как отправить заявку</b>",
        "Пришли в этот чат название песни, ссылку на трек или аудиофайл.",
        "Бот сохранит заявку и передаст её организатору.",
        "",
        "Можно сразу список: каждая песня с новой строки (нумерация «1.» и «-» "
        "не мешает) или через «;» — бот разобьёт на отдельные заявки.",
        "",
        "<b>Команды</b>",
        "/start — инструкция",
        "/my — мои заявки",
        "/help — эта справка",
        "",
        "Заявки других людей увидеть нельзя.",
    ]
    await message.answer("\n".join(lines))


@router.message(Command("my"))
async def cmd_my(message: Message) -> None:
    user = message.from_user
    if user is None:
        return

    rows = await db.get_user_songs(user.id)
    if not rows:
        await message.answer(
            "Ты ещё не присылал заявки.\n"
            "Пришли название, ссылку или аудиофайл — и трек попадёт в список."
        )
        return

    lines = [f"<b>Твои заявки</b> ({len(rows)}):", ""]
    for row in rows:
        icon = "✅" if row["status"] == "played" else "🕓"
        title = html.escape(_row_title(row)[:120])
        lines.append(f"{icon} <b>№{row['id']}</b> — {title}")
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

    parts = split_songs(text)
    if len(parts) > 1:
        await _save_batch(message, bot, parts)
        return

    if len(text) > MAX_TEXT_LENGTH:
        await message.answer(
            f"Слишком длинное сообщение. Максимум {MAX_TEXT_LENGTH} символов."
        )
        return

    match = URL_RE.search(text)
    url = match.group(0).rstrip(".,;:!?)»\"'") if match else None
    kind = "link" if url else "text"
    await _save_song(message, bot, kind=kind, title=text, url=url)


@router.message()
async def handle_other(message: Message) -> None:
    await message.answer(
        "Я принимаю только название песни текстом, ссылку на трек или аудиофайл.\n"
        "Например: «Мираж — Музыка нас связала» или ссылку на YouTube."
    )
