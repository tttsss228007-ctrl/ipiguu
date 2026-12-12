from __future__ import annotations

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
    EVENT_NAME,
    MAX_SONGS_PER_USER,
    RATE_LIMIT_SECONDS,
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

# user_id -> monotonic timestamp последней принятой заявки
_last_submission: dict[int, float] = {}


def _full_name(message: Message) -> str:
    user = message.from_user
    if user is None:
        return "без имени"
    parts = [user.first_name or "", user.last_name or ""]
    return " ".join(part for part in parts if part).strip() or "без имени"


async def _notify_admin(
    bot: Bot,
    *,
    song_id: int,
    message: Message,
    kind: str,
    title: str | None,
    url: str | None,
    created_at: str,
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
    created_at = db.now_str()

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
    )

    await message.answer(
        f"✅ Принято! Заявка №{song_id}.\n"
        "Хочешь добавить ещё — просто пришли следующий трек.\n"
        "Свои заявки можно посмотреть командой /my"
    )
    await _notify_admin(
        bot,
        song_id=song_id,
        message=message,
        kind=kind,
        title=title,
        url=url,
        created_at=created_at,
    )


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    name = html.escape(message.from_user.first_name if message.from_user else "друг")
    lines = [
        f"Привет, {name}!",
        "",
        f"Это бот дискотеки «{html.escape(EVENT_NAME)}».",
        "Пришли трек, который хочешь услышать:",
        "• название текстом;",
        "• ссылку (YouTube, Spotify, Яндекс Музыка и т.п.);",
        "• аудиофайл.",
        "",
        "Твою заявку видит только организатор. Чужие заявки недоступны.",
    ]
    if MAX_SONGS_PER_USER > 0:
        lines.append(f"Лимит: {MAX_SONGS_PER_USER} треков с человека.")
    lines += ["", "Свои заявки — /my · помощь — /help"]

    if message.from_user and message.from_user.id in ADMIN_IDS:
        lines += ["", "👑 Ты админ. Команды: /list /export /stats /played /del"]

    await message.answer("\n".join(lines))


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    lines = [
        "<b>Как отправить заявку</b>",
        "Пришли в этот чат название песни, ссылку на трек или аудиофайл.",
        "Бот сохранит заявку и передаст её организатору.",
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
        title = html.escape((row["title"] or row["url"] or "аудиофайл")[:120])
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
    parts = [audio.performer, audio.title]
    title = " — ".join(part for part in parts if part).strip()
    if not title:
        title = audio.file_name or "Аудиофайл"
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

    title = document.file_name or "Аудиофайл"
    await _save_song(message, bot, kind="audio", title=title, file_id=document.file_id)


@router.message(F.text)
async def handle_text(message: Message, bot: Bot) -> None:
    text = (message.text or "").strip()
    if not text or text.startswith("/"):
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
