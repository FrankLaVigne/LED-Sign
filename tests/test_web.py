import asyncio

from aiohttp.test_utils import TestClient, TestServer

from led_sign import controller as ctl
from led_sign import web
from tests import fakes


def with_client(test):
    async def go():
        fakes.reset()
        controller = ctl.SignController(find_sign=fakes.find_sign, make_sign=fakes.FakeSign)
        app = web.create_app(controller, locate_on_start=False)
        async with TestClient(TestServer(app)) as client:
            return await test(client)

    return asyncio.run(go())


def test_index_and_status():
    async def test(client):
        page = await client.get("/")
        status = await client.get("/api/status")
        return page.status, await page.text(), await status.json()

    code, html, status = with_client(test)
    assert code == 200
    assert "LED Sign" in html
    assert status["mode"] == "idle"
    assert status["sign"] is None


def test_message_is_sent():
    async def test(client):
        res = await client.post("/api/message", json={"text": "Hi", "color": "#ff0000"})
        return res.status, await res.json()

    code, body = with_client(test)
    assert code == 200
    assert body["mode"] == "message"
    assert body["text"] == "Hi"
    assert body["style"]["color"] == "#ff0000"
    assert len(fakes.FakeSign.sent) == 1


def test_bad_requests_get_a_reason():
    async def test(client):
        results = []
        for path, kwargs in [
            ("/api/message", {"json": {"text": "  "}}),
            ("/api/message", {"json": {"text": "Hi", "color": "nope"}}),
            ("/api/message", {"json": {"text": "Hi", "speed": "fast"}}),
            ("/api/message", {"json": {}}),
            ("/api/message", {"data": "text=Hi"}),  # a form post, as another site could send
            ("/api/message", {"data": "{not json", "headers": {"Content-Type": "application/json"}}),
            ("/api/countdown", {"json": {"date": "tomorrow"}}),
            ("/api/stocks", {"json": {"symbols": "!!"}}),
            ("/api/stop", {"data": ""}),
        ]:
            res = await client.post(path, **kwargs)
            results.append((res.status, (await res.json()).get("error")))
        return results

    for code, error in with_client(test):
        assert code == 400
        assert error
    assert fakes.FakeSign.sent == []


def test_preview_returns_a_picture():
    async def test(client):
        still = await client.get("/api/preview", params={"text": "Hi"})
        moving = await client.get("/api/preview", params={"text": "Hi", "layout": "scroll"})
        clock = await client.get("/api/preview", params={"clock": "1"})
        count = await client.get("/api/preview", params={"countdown": "2999-01-01", "label": "Later"})
        empty = await client.get("/api/preview", params={"text": ""})
        return [(r.status, await r.json()) for r in (still, moving, clock, count, empty)]

    still, moving, clock, count, empty = with_client(test)
    assert still[0] == 200 and still[1]["image"].startswith("data:image/png;base64,")
    assert (still[1]["width"], still[1]["height"], still[1]["scroll"]) == (144, 24, False)
    assert moving[1]["scroll"] is True
    assert clock[0] == 200 and count[0] == 200
    assert empty[0] == 400


def test_countdown_then_stop():
    async def test(client):
        started = await client.post("/api/countdown", json={"date": "2999-01-01", "label": "Later"})
        stopped = await client.post("/api/stop", json={})
        return await started.json(), await stopped.json()

    started, stopped = with_client(test)
    assert started["mode"] == "countdown"
    assert "days until\nLater" in started["text"]
    assert stopped["mode"] == "idle"


def test_emoji_list():
    async def test(client):
        res = await client.get("/api/emoji")
        return res.status, await res.json()

    code, body = with_client(test)
    assert code == 200
    assert "Unicode" in body["license"]
    for group in body["groups"]:
        assert group["name"] and group["emoji"]


def test_news_api(monkeypatch):
    from led_sign import sources

    async def fetch_headlines(_session, _feeds, count, _only, _skip):
        return [sources.Headline("BBC", f"Story {n}") for n in range(count)]

    monkeypatch.setattr(sources, "fetch_headlines", fetch_headlines)

    async def test(client):
        names = await (await client.get("/api/news/feeds")).json()
        good = await client.post("/api/news", json={"feeds": "BBC", "count": "3", "seconds": "30"})
        body = await good.json()
        bad = [
            (await client.post("/api/news", json=payload)).status
            for payload in ({}, {"feeds": "nope"}, {"feeds": "BBC", "count": "lots"}, {"feeds": "BBC", "only": 5})
        ]
        return names, good.status, body, bad

    names, code, body, bad = with_client(test)
    assert "BBC" in names["feeds"]
    assert code == 200 and body["mode"] == "news" and body["pages"] == 3
    assert bad == [400, 400, 400, 400]


def test_image_api_previews_sends_and_reports():
    import base64
    from io import BytesIO
    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (300, 50), (0, 255, 0)).save(buffer, format="PNG")
    encoded = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()

    async def test(client):
        none = await client.get("/api/image/current")
        shown = await client.post("/api/image/preview", json={"image": encoded, "fit": "scroll"})
        sent = await client.post("/api/image", json={"image": encoded, "fit": "fill"})
        now = await client.get("/api/image/current")
        bad = [
            (await client.post("/api/image", json=body)).status
            for body in ({}, {"image": "!!!"}, {"image": "aGVsbG8="}, {"image": encoded, "fit": "x"}, {"url": "ftp://x/y.png"})
        ]
        await client.post("/api/stop", json={})
        return none.status, await shown.json(), await sent.json(), await now.json(), bad, await (await client.get("/api/status")).json()

    none, shown, sent, now, bad, after = with_client(test)
    assert none == 404
    assert shown["scroll"] is False and shown["width"] == 144
    assert sent["mode"] == "image" and sent["detail"] == "fill" and sent["text"] == ""
    assert now["width"] == 144 and len(fakes.FakeSign.sent) == 1
    assert bad == [400, 400, 400, 400, 400]
    assert after["mode"] == "image"  # stopping does not forget a still picture


def test_pin_api_sets_and_clears_and_shows_in_the_preview():
    async def go():
        from aiohttp.test_utils import TestClient, TestServer

        fakes.reset()
        controller = ctl.SignController(find_sign=fakes.find_sign, make_sign=fakes.FakeSign)
        async with TestClient(TestServer(web.create_app(controller, locate_on_start=False))) as client:
            on = await (await client.post("/api/pin", json={"side": "right", "size": "quarter"})).json()
            shown = await (await client.get("/api/preview", params={"text": "Hi"})).json()
            bad = await client.post("/api/pin", json={"side": "up"})
            off = await (await client.post("/api/pin", json={"enabled": False})).json()
            plain = await (await client.get("/api/preview", params={"text": "Hi"})).json()
            return on, shown, bad.status, off, plain

    on, shown, bad, off, plain = asyncio.run(go())
    assert on["pin"] == {
        "side": "right", "size": "quarter", "place": "", "unit": "F", "symbols": "",
        "edge": "line", "shade": "#001133",
    }
    assert shown["pins"][0]["width"] == 36 and shown["pins"][0]["side"] == "right" and shown["width"] == 108 and shown["sign_width"] == 144
    assert bad == 400
    assert off["pin"] is None and plain["pins"] == [] and plain["width"] == 144
