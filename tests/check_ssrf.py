import asyncio
import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_ssrf_"))
os.environ["DB_PATH"] = str(TMP / "ssrf.db")
os.environ["ADMIN_ID"] = "999"
os.environ["RESOLVE_LINKS"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiohttp import web  # noqa: E402

import links  # noqa: E402


async def start_server(routes):
    app = web.Application()
    for path, handler in routes.items():
        app.router.add_get(path, handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, port


async def check_dns():
    mapping = {
        "ok.example": ["93.184.216.34"],
        "evil.example": ["127.0.0.1"],
        "mixed.example": ["93.184.216.34", "10.0.0.1"],
    }

    async def fake_resolve(host, port):
        return mapping[host]

    original = links._resolve_host
    links._resolve_host = fake_resolve
    try:
        assert await links._is_safe_url("https://ok.example/track")
        assert not await links._is_safe_url("http://evil.example/track")
        assert not await links._is_safe_url("http://mixed.example/track")
    finally:
        links._resolve_host = original

    assert not await links._is_safe_url("http://127.0.0.1/")
    assert not await links._is_safe_url("http://localhost/")
    assert not await links._is_safe_url("http://[::1]/")
    assert not await links._is_safe_url("http://[::1")
    assert not await links._is_safe_url("file:///etc/passwd")
    assert not await links._is_safe_url("ftp://example.com/track")
    assert not await links._is_safe_url("javascript:alert(1)")
    assert await links.resolve_title("http://127.0.0.1/") is None
    assert await links.resolve_title("file:///etc/passwd") is None


async def check_redirects():
    hits = []

    async def start(request):
        hits.append("/start")
        raise web.HTTPFound("/secret")

    async def secret(request):
        hits.append("/secret")
        return web.Response(text="secret")

    runner, port = await start_server({"/start": start, "/secret": secret})
    first = f"http://127.0.0.1:{port}/start"

    async def allow_first(url):
        return url == first

    original = links._is_safe_url
    links._is_safe_url = allow_first
    try:
        async with links._session() as session:
            result = await links._get_text(session, first)
        assert result is None, result
        assert hits == ["/start"], hits
    finally:
        links._is_safe_url = original
        await runner.cleanup()


async def check_hops():
    hits = []

    async def hop_a(request):
        hits.append("/a")
        raise web.HTTPFound("/b")

    async def hop_b(request):
        hits.append("/b")
        raise web.HTTPFound("/c")

    async def hop_c(request):
        hits.append("/c")
        raise web.HTTPFound("/ok")

    async def ok(request):
        hits.append("/ok")
        return web.Response(text="ok")

    runner, port = await start_server(
        {"/a": hop_a, "/b": hop_b, "/c": hop_c, "/ok": ok}
    )
    first = f"http://127.0.0.1:{port}/a"

    async def allow_all(url):
        return True

    original = links._is_safe_url
    links._is_safe_url = allow_all
    try:
        async with links._session() as session:
            result = await links._get_text(session, first)
        assert result is None, result
        assert hits == ["/a", "/b", "/c"], hits
    finally:
        links._is_safe_url = original
        await runner.cleanup()


async def main():
    await check_dns()
    await check_redirects()
    await check_hops()
    print("SSRF OK")


asyncio.run(main())
