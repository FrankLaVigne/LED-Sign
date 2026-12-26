import asyncio

from aiohttp.test_utils import TestServer
from PIL import Image
from textual.widgets import Checkbox, Input, Static

from led_sign import controller as ctl
from led_sign import tui, web
from tests import fakes


def test_sign_is_drawn_with_half_blocks_and_shrunk_to_fit():
    picture = Image.new("RGB", (144, 24), "black")
    picture.putpixel((0, 0), (255, 0, 0))
    full = tui.sign_text(picture, 200)
    assert full.plain.count("\n") == 11 and len(full.plain.split("\n")[0]) == 144
    assert full.spans[0].style.color.get_truecolor() == (255, 0, 0)
    small = tui.sign_text(picture, 80)
    assert len(small.plain.split("\n")[0]) == 72 and small.plain.count("\n") == 5


def test_scrolling_picture_shows_a_moving_window():
    wide = Image.new("RGB", (300, 24), "black")
    wide.putpixel((10, 0), (0, 255, 0))
    assert tui._window(wide, 144, 0).getpixel((10, 0)) == (0, 255, 0)
    assert tui._window(wide, 144, 4).getpixel((6, 0)) == (0, 255, 0)
    assert tui._window(wide, 144, 300 + tui.SCROLL_GAP).getpixel((10, 0)) == (0, 255, 0)


def test_tui_shows_the_sign_and_sends_a_message():
    async def go():
        fakes.reset()
        controller = ctl.SignController(find_sign=fakes.find_sign, make_sign=fakes.FakeSign)
        server = TestServer(web.create_app(controller, locate_on_start=False))
        await server.start_server()
        try:
            app = tui.SignTui(tui.SignClient(str(server.make_url("")).rstrip("/")))
            async with app.run_test(size=(160, 50)) as pilot:
                await pilot.pause(0.3)
                empty = str(app.query_one("#sign", Static).render())
                app.query_one("#message-text", Input).value = "Hi {red}there"
                await pilot.click("#send-message")
                await pilot.pause(0.5)
                await app.workers.wait_for_complete()
                shown = app.query_one("#sign", Static).render()
                status = str(app.query_one("#status", Static).render())
                weather = app.body(next(form for form in tui.FORMS if form.name == "weather"))
                app.query_one("#pin-enabled", Checkbox).value = False
                pin = app.body(next(form for form in tui.FORMS if form.name == "pin"))
            return empty, shown, status, controller.text, weather, pin
        finally:
            await server.close()

    empty, shown, status, text, weather, pin = asyncio.run(go())
    assert "Nothing has been sent" in empty
    assert text == "Hi {red}there"
    assert shown.plain.count("\u2580") == 144 * 12
    assert "message" in status and "144x24" in status
    assert weather["current"] is True and weather["hourly_hours"] == 12 and "locations" not in weather
    assert pin["enabled"] is False and pin["size"] == "quarter"


def test_tui_says_when_the_web_app_is_not_running():
    async def go():
        app = tui.SignTui(tui.SignClient("http://127.0.0.1:9"))
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.5)
            await app.workers.wait_for_complete()
            return str(app.query_one("#status", Static).render())

    assert "uv run sign-web" in asyncio.run(go())
