"""Прокси Яндекс.Музыки для бота: Yandex Cloud Functions (российский IP).

Зачем: с зарубежного сервера `api.music.yandex.net` отвечает 451, а страницы
`music.yandex.ru` — заглушкой «недоступно в вашем регионе». Эта функция
запускается в России, поэтому API доступен.

Точка входа: `index.handler`
Переменные окружения:
    PROXY_KEY — необязательный общий секрет (если задан, бот должен прислать его).

Запрос:  GET ?id=<track_id>&key=<secret>
Ответ:   {"title": "Нежная", "artists": ["Диана Гурцкая"]}
"""

import json
import os
import urllib.error
import urllib.request

API = "https://api.music.yandex.net/tracks/"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


def _reply(status: int, payload: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json; charset=utf-8",
            "Access-Control-Allow-Origin": "*",
        },
        "body": json.dumps(payload, ensure_ascii=False),
        "isBase64Encoded": False,
    }


def handler(event, context):
    params = (event or {}).get("queryStringParameters") or {}

    expected = os.getenv("PROXY_KEY", "").strip()
    if expected and params.get("key") != expected:
        return _reply(403, {"error": "forbidden"})

    track_id = str(params.get("id") or "").strip()
    if not track_id.isdigit():
        return _reply(400, {"error": "bad id"})

    request = urllib.request.Request(
        API + track_id,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        return _reply(502, {"error": f"yandex {error.code}"})
    except Exception as error:  # noqa: BLE001 — наружу отдаём только тип
        return _reply(502, {"error": type(error).__name__})

    tracks = data.get("result") or []
    if not tracks or not isinstance(tracks[0], dict):
        return _reply(404, {"error": "not found"})

    track = tracks[0]
    artists = [
        artist.get("name")
        for artist in track.get("artists") or []
        if isinstance(artist, dict) and artist.get("name")
    ]
    return _reply(
        200,
        {"title": track.get("title") or "", "artists": artists},
    )
