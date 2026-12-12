import os
from pathlib import Path

from dotenv import load_dotenv

# Локально читаем .env; на Bothost переменные приходят из панели.
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent


def _default_data_dir() -> Path:
    # Bothost хранит постоянные данные в /app/data (переживает передеплой).
    if Path("/app/data").is_dir():
        return Path("/app/data")
    return BASE_DIR / "data"


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off", ""}


def _ids_env(name: str) -> tuple[int, ...]:
    # ADMIN_ID допускает несколько ID через запятую или точку с запятой.
    raw = os.getenv(name, "")
    ids: list[int] = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    return tuple(dict.fromkeys(ids))


# Bothost сам подставляет BOT_TOKEN; API_TOKEN/TELEGRAM_BOT_TOKEN — на всякий случай.
BOT_TOKEN = (
    os.getenv("BOT_TOKEN")
    or os.getenv("API_TOKEN")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or ""
).strip()

ADMIN_IDS = _ids_env("ADMIN_ID")
ADMIN_ID = ADMIN_IDS[0] if ADMIN_IDS else 0


def _classes_env(name: str) -> tuple[str, ...]:
    # Список классов через запятую. Пустое значение — список по умолчанию.
    raw = (os.getenv(name) or "").strip() or "10а,10б,11а,11б,11в"
    items: list[str] = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip().lower()
        if part and part not in items:
            items.append(part)
    return tuple(items)


# Классы, которые гость выбирает при первом входе.
CLASSES = _classes_env("CLASSES")

DATA_DIR = Path(os.getenv("DATA_DIR", str(_default_data_dir()))).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.getenv("DB_PATH", str(DATA_DIR / "songs.db"))).resolve()

EVENT_NAME = os.getenv("EVENT_NAME", "Дисс на Святенко").strip() or "Дисс на Святенко"
MAX_SONGS_PER_USER = _int_env("MAX_SONGS_PER_USER", 20)
RATE_LIMIT_SECONDS = _float_env("RATE_LIMIT_SECONDS", 3)
TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow").strip() or "Europe/Moscow"

# Подтягивать название трека по ссылке (YouTube, Spotify, Apple, Deezer, OG-теги).
RESOLVE_LINKS = _bool_env("RESOLVE_LINKS", True)
# Сколько секунд ждём ответ сайта, прежде чем сохранить заявку без названия.
RESOLVE_TIMEOUT = _float_env("RESOLVE_TIMEOUT", 5)

# Яндекс.Музыка недоступна с зарубежного IP (API отдаёт 451). Если бот стоит
# за границей, укажите URL российской функции-прокси (см. deploy/yandex_proxy).
YANDEX_PROXY_URL = os.getenv("YANDEX_PROXY_URL", "").strip()
# Необязательный общий ключ, чтобы функцию не дёргали посторонние.
YANDEX_PROXY_KEY = os.getenv("YANDEX_PROXY_KEY", "").strip()

# Сколько заявок показывать на одной странице /list.
PAGE_SIZE = 10
