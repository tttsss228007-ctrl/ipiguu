import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_proxy_"))
os.environ["DB_PATH"] = str(TMP / "proxy.db")
os.environ["ADMIN_ID"] = "999"
os.environ["RESOLVE_LINKS"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiohttp import web  # noqa: E402

import links  # noqa: E402


def check(name, got, expected):
    if got != expected:
        print(f"FAIL {name}: got {got!r}, expected {expected!r}")
        raise SystemExit(1)
    print(f"ok   {name}")


async def main():
    # Заглушки и ID — не названия.
    for junk in [
        "122757592",
        "Яндекс Музыка — собираем музыку для вас",
        "Yandex Music — We collect music for you",
        "Yandex Music is currently not available in your region",
        "недоступно в вашем регионе",
        "Яндекс Музыка",
        "",
    ]:
        check(f"junk {junk[:30]!r}", links._is_junk_title(junk), True)

    for good in [
        "Нежная",
        "Диана Гурцкая — Нежная",
        "Мираж - Музыка нас связала",
        "505",
        "911",
    ]:
        check(f"good {good[:30]!r}", links._is_junk_title(good), False)

    # Функция-прокси: отдаёт название и артистов.
    async def fake_track(request):
        check("proxy id", request.query.get("id"), "122757592")
        check("proxy key", request.query.get("key"), "secret")
        return web.json_response(
            {"title": "Нежная", "artists": ["Диана Гурцкая"]}
        )

    app = web.Application()
    app.router.add_get("/", fake_track)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    links.YANDEX_PROXY_URL = f"http://127.0.0.1:{port}/"
    links.YANDEX_PROXY_KEY = "secret"
    async with links._session() as session:
        title = await links._yandex_proxy(session, "122757592")
    check("proxy title", title, "Диана Гурцкая — Нежная")

    # Прокси сломан — не падаем, возвращаем None.
    links.YANDEX_PROXY_URL = "http://127.0.0.1:1/"
    async with links._session() as session:
        title = await links._yandex_proxy(session, "122757592")
    check("proxy down", title, None)

    await runner.cleanup()

    # Кеш: удача живёт вечно, неудача — только CACHE_FAIL_TTL.
    links.RESOLVE_LINKS = True
    url = "https://example.com/song"
    key = links.url_key(url)
    calls = {"n": 0}

    async def fake_resolve(session, value):
        calls["n"] += 1
        return ("Песня", "test")

    links._resolve = fake_resolve
    links._CACHE.clear()
    links._CACHE[key] = (time.monotonic() - links.CACHE_FAIL_TTL - 1, None)
    title = await links.resolve_title(url)
    check("fail retried", title, ("Песня", "test"))
    check("fail retried calls", calls["n"], 1)

    title = await links.resolve_title(url)
    check("success cached", title, ("Песня", "test"))
    check("success cached calls", calls["n"], 1)

    print("PROXY OK")


asyncio.run(main())
