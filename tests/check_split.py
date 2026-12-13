import os
import sys

os.environ.setdefault("DB_PATH", os.path.join(os.environ["TEMP"], "split_test.db"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from handlers.user import MAX_TEXT_LENGTH, split_songs  # noqa: E402

ok = True


def check(name, got, expected):
    global ok
    if got != expected:
        ok = False
        print(f"FAIL {name}:\n  got={got!r}\n  exp={expected!r}")
    else:
        print(f"ok   {name}")


check(
    "две строки",
    split_songs("Мираж - Музыка нас связала\nРуки Вверх - Крошка моя"),
    ["Мираж - Музыка нас связала", "Руки Вверх - Крошка моя"],
)
check(
    "нумерация 1.",
    split_songs("1. Мираж - Музыка нас связала\n2. Руки Вверх - Крошка моя"),
    ["Мираж - Музыка нас связала", "Руки Вверх - Крошка моя"],
)
check(
    "нумерация 1)",
    split_songs("1) Мираж - Музыка\n2) Руки Вверх - Крошка\n3) Земфира - Искала"),
    ["Мираж - Музыка", "Руки Вверх - Крошка", "Земфира - Искала"],
)
check(
    "маркеры",
    split_songs("— Мираж - Музыка\n- Руки Вверх - Крошка\n• Земфира - Искала"),
    ["Мираж - Музыка", "Руки Вверх - Крошка", "Земфира - Искала"],
)
check(
    "через ;",
    split_songs("Мираж - Музыка; Руки Вверх - Крошка; Земфира - Искала"),
    ["Мираж - Музыка", "Руки Вверх - Крошка", "Земфира - Искала"],
)
check("одна песня", split_songs("Мираж - Музыка нас связала"), ["Мираж - Музыка нас связала"])
check(
    "подпись списка",
    split_songs("Список:\nМираж - Музыка\nРуки Вверх - Крошка"),
    ["Мираж - Музыка", "Руки Вверх - Крошка"],
)
check(
    "дубли",
    split_songs("Мираж - Музыка\nМираж - Музыка\nМираж - Музыка"),
    ["Мираж - Музыка"],
)
check(
    "ссылки",
    split_songs("https://youtu.be/aaaaaaaaaaa\nhttps://youtu.be/bbbbbbbbbbb"),
    ["https://youtu.be/aaaaaaaaaaa", "https://youtu.be/bbbbbbbbbbb"],
)
check("пустой", split_songs("вот трек"), [])
check(
    "пустые строки",
    split_songs("\n\nМираж - Музыка\n\n\nРуки Вверх - Крошка\n"),
    ["Мираж - Музыка", "Руки Вверх - Крошка"],
)
long_line = "x" * (MAX_TEXT_LENGTH + 1)
check("длинная строка", split_songs(long_line + "\nРуки Вверх - Крошка"), ["Руки Вверх - Крошка"])
check(
    "смешанно",
    split_songs("1. https://open.spotify.com/track/abc\n2. Мираж - Музыка; 3. Руки Вверх - Крошка"),
    ["https://open.spotify.com/track/abc", "Мираж - Музыка", "Руки Вверх - Крошка"],
)

print("RESULT:", "OK" if ok else "FAIL")
