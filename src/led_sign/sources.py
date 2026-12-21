"""Live content for the sign: stock quotes and weather.

Both fetchers return plain data, and the ``*_text`` functions turn that data
into the text the renderer draws, with ``{colour}`` markers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp

USER_AGENT = "Mozilla/5.0 (compatible; led-sign)"
TIMEOUT = aiohttp.ClientTimeout(total=15)

# Yahoo Finance's chart endpoint is unofficial but needs no key.
QUOTE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=1d"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

MAX_SYMBOLS = 20
_SYMBOL = re.compile(r"^[A-Z0-9.\-^=]{1,12}$")

UP = "#00ff00"
DOWN = "#ff0000"
FLAT = "#aaaaaa"
COOL = "#55aaff"
WARM = "#ff8800"


class SourceError(Exception):
    """A quote or forecast could not be fetched."""


# --- stocks -----------------------------------------------------------------


@dataclass(frozen=True)
class Quote:
    symbol: str
    price: float
    previous_close: float | None

    @property
    def change_percent(self) -> float | None:
        if not self.previous_close:
            return None
        return (self.price - self.previous_close) / self.previous_close * 100


def parse_symbols(text: str | list[str]) -> list[str]:
    """Turn "aapl, msft nvda" into ["AAPL", "MSFT", "NVDA"]."""
    parts = re.split(r"[\s,;]+", text) if isinstance(text, str) else list(text)
    symbols: list[str] = []
    for part in parts:
        symbol = str(part).strip().upper()
        if not symbol:
            continue
        if not _SYMBOL.match(symbol):
            raise ValueError(f"'{part}' does not look like a ticker symbol.")
        if symbol not in symbols:
            symbols.append(symbol)
    if not symbols:
        raise ValueError("Give at least one ticker symbol.")
    if len(symbols) > MAX_SYMBOLS:
        raise ValueError(f"At most {MAX_SYMBOLS} symbols at a time.")
    return symbols


async def _get_json(session: aiohttp.ClientSession, url: str, **params) -> dict:
    try:
        async with session.get(
            url, params=params or None, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT
        ) as response:
            if response.status == 404:
                raise SourceError("not found")
            if response.status != 200:
                raise SourceError(f"the server answered {response.status}")
            return await response.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        raise SourceError(str(err) or type(err).__name__) from err


async def fetch_quote(session: aiohttp.ClientSession, symbol: str) -> Quote:
    try:
        data = await _get_json(session, QUOTE_URL.format(symbol=quote(symbol, safe="")))
        meta = data["chart"]["result"][0]["meta"]
        price = float(meta["regularMarketPrice"])
    except SourceError as err:
        raise SourceError(f"No quote for {symbol}: {err}.") from err
    except (KeyError, IndexError, TypeError, ValueError) as err:
        raise SourceError(f"No quote for {symbol}.") from err
    previous = meta.get("chartPreviousClose") or meta.get("previousClose")
    return Quote(symbol, price, float(previous) if previous else None)


async def fetch_quotes(
    session: aiohttp.ClientSession, symbols: list[str]
) -> tuple[list[Quote], list[str]]:
    """Fetch every symbol. Return the quotes and the symbols that failed."""
    quotes: list[Quote] = []
    failed: list[str] = []
    for symbol in symbols:
        try:
            quotes.append(await fetch_quote(session, symbol))
        except SourceError:
            failed.append(symbol)
    return quotes, failed


def _price(value: float) -> str:
    return f"{value:,.2f}" if value < 10000 else f"{value:,.0f}"


def ticker_text(quotes: list[Quote]) -> str:
    """One scrolling line: symbol, price, and the day's change in colour."""
    parts = []
    for item in quotes:
        change = item.change_percent
        if change is None:
            parts.append(f"{item.symbol} {_price(item.price)}")
            continue
        if change > 0.005:
            colour, arrow = UP, "\u25b2"
        elif change < -0.005:
            colour, arrow = DOWN, "\u25bc"
        else:
            colour, arrow = FLAT, "\u25ac"
        parts.append(
            f"{item.symbol} {_price(item.price)} {{{colour}}}{arrow}{abs(change):.2f}%{{}}"
        )
    return "    ".join(parts)


# --- weather ----------------------------------------------------------------


@dataclass(frozen=True)
class Place:
    name: str
    latitude: float
    longitude: float
    timezone: str = ""
    label: str = ""  # what the user typed, when that reads better than the name


MAX_PLACES = 8
# Short names people type that the place search does not understand.
PLACE_ALIASES = {
    "dc": "Washington, District of Columbia",
    "washington dc": "Washington, District of Columbia",
    "washington, dc": "Washington, District of Columbia",
    "nyc": "New York, New York",
    "la": "Los Angeles, California",
    "sf": "San Francisco, California",
}


def parse_places(text: str | list[str]) -> list[str]:
    """Split "Baltimore; London; 90210" (or one place per line) into a list."""
    parts = re.split(r"[;\n]+", text) if isinstance(text, str) else list(text)
    places = [" ".join(str(part).split()) for part in parts]
    places = [place for place in places if place]
    if not places:
        raise ValueError("Give at least one place.")
    if len(places) > MAX_PLACES:
        raise ValueError(f"At most {MAX_PLACES} places at a time.")
    return places


@dataclass(frozen=True)
class Weather:
    place: str
    temperature: float
    high: float
    low: float
    code: int
    is_day: bool
    unit: str  # "F" or "C"


# WMO weather codes, as used by Open-Meteo: (description, day emoji, night emoji).
_WEATHER_CODES: dict[int, tuple[str, str, str]] = {
    0: ("Clear", "\u2600\ufe0f", "\U0001F319"),
    1: ("Mostly clear", "\U0001F324\ufe0f", "\U0001F319"),
    2: ("Partly cloudy", "\u26c5", "\u2601\ufe0f"),
    3: ("Cloudy", "\u2601\ufe0f", "\u2601\ufe0f"),
    45: ("Fog", "\U0001F32B\ufe0f", "\U0001F32B\ufe0f"),
    48: ("Fog", "\U0001F32B\ufe0f", "\U0001F32B\ufe0f"),
    51: ("Drizzle", "\U0001F326\ufe0f", "\U0001F327\ufe0f"),
    53: ("Drizzle", "\U0001F326\ufe0f", "\U0001F327\ufe0f"),
    55: ("Drizzle", "\U0001F327\ufe0f", "\U0001F327\ufe0f"),
    56: ("Icy drizzle", "\U0001F327\ufe0f", "\U0001F327\ufe0f"),
    57: ("Icy drizzle", "\U0001F327\ufe0f", "\U0001F327\ufe0f"),
    61: ("Light rain", "\U0001F327\ufe0f", "\U0001F327\ufe0f"),
    63: ("Rain", "\U0001F327\ufe0f", "\U0001F327\ufe0f"),
    65: ("Heavy rain", "\U0001F327\ufe0f", "\U0001F327\ufe0f"),
    66: ("Icy rain", "\U0001F327\ufe0f", "\U0001F327\ufe0f"),
    67: ("Icy rain", "\U0001F327\ufe0f", "\U0001F327\ufe0f"),
    71: ("Light snow", "\U0001F328\ufe0f", "\U0001F328\ufe0f"),
    73: ("Snow", "\U0001F328\ufe0f", "\U0001F328\ufe0f"),
    75: ("Heavy snow", "\u2744\ufe0f", "\u2744\ufe0f"),
    77: ("Snow", "\U0001F328\ufe0f", "\U0001F328\ufe0f"),
    80: ("Showers", "\U0001F326\ufe0f", "\U0001F327\ufe0f"),
    81: ("Showers", "\U0001F327\ufe0f", "\U0001F327\ufe0f"),
    82: ("Heavy showers", "\U0001F327\ufe0f", "\U0001F327\ufe0f"),
    85: ("Snow showers", "\U0001F328\ufe0f", "\U0001F328\ufe0f"),
    86: ("Snow showers", "\U0001F328\ufe0f", "\U0001F328\ufe0f"),
    95: ("Thunderstorm", "\u26c8\ufe0f", "\u26c8\ufe0f"),
    96: ("Thunderstorm", "\u26c8\ufe0f", "\u26c8\ufe0f"),
    99: ("Thunderstorm", "\u26c8\ufe0f", "\u26c8\ufe0f"),
}


def describe_weather(code: int, is_day: bool = True) -> tuple[str, str]:
    """Return (description, emoji) for a WMO weather code."""
    description, day, night = _WEATHER_CODES.get(code, ("", "", ""))
    return description, day if is_day else night


async def find_place(session: aiohttp.ClientSession, query: str) -> Place:
    """Look up a town or a postal code. "Paris, Texas" narrows by region."""
    typed = " ".join(query.split())
    if not typed:
        raise ValueError("Give a place name or postal code.")
    alias = PLACE_ALIASES.get(typed.lower())
    query = alias or typed
    name, _, region = (part.strip() for part in query.partition(","))
    try:
        data = await _get_json(
            session, GEOCODE_URL, name=name, count=10, language="en", format="json"
        )
    except SourceError as err:
        raise SourceError(f"Could not look up '{query}': {err}.") from err
    results = data.get("results") or []
    if region:
        wanted = region.lower()
        narrowed = [
            item
            for item in results
            if wanted
            in (
                str(item.get("admin1", "")).lower(),
                str(item.get("country", "")).lower(),
                str(item.get("country_code", "")).lower(),
            )
            or wanted in str(item.get("admin1", "")).lower()
        ]
        results = narrowed or results
    if not results:
        raise SourceError(f"Could not find a place called '{query}'.")
    best = results[0]
    return Place(
        name=str(best["name"]),
        latitude=float(best["latitude"]),
        longitude=float(best["longitude"]),
        timezone=str(best.get("timezone") or ""),
        label=typed if alias else "",
    )


async def fetch_weather(
    session: aiohttp.ClientSession, place: Place, unit: str = "F"
) -> Weather:
    unit = unit.upper()
    if unit not in ("F", "C"):
        raise ValueError("The temperature unit must be F or C.")
    try:
        data = await _get_json(
            session,
            FORECAST_URL,
            latitude=f"{place.latitude:.4f}",
            longitude=f"{place.longitude:.4f}",
            current="temperature_2m,weather_code,is_day",
            daily="temperature_2m_max,temperature_2m_min",
            temperature_unit="fahrenheit" if unit == "F" else "celsius",
            timezone="auto",
            forecast_days="1",
        )
        current = data["current"]
        daily = data["daily"]
        return Weather(
            place=place.label or place.name,
            temperature=float(current["temperature_2m"]),
            high=float(daily["temperature_2m_max"][0]),
            low=float(daily["temperature_2m_min"][0]),
            code=int(current["weather_code"]),
            is_day=bool(current.get("is_day", 1)),
            unit=unit,
        )
    except SourceError as err:
        raise SourceError(f"Could not get the weather for {place.name}: {err}.") from err
    except (KeyError, IndexError, TypeError, ValueError) as err:
        raise SourceError(f"Could not read the weather for {place.name}.") from err


@dataclass(frozen=True)
class DayOutlook:
    day: date
    high: float
    low: float
    code: int


@dataclass(frozen=True)
class Forecast:
    """The next 24 hours as one summary, and the days after today."""

    place: str
    unit: str
    high: float  # over the next 24 hours
    low: float
    code: int  # the roughest weather expected in the next 24 hours
    wet_chance: int | None  # highest chance of rain or snow, in percent
    days: tuple[DayOutlook, ...]


OUTLOOK_DAYS = 3
# From this chance up, the 24-hour page names the chance instead of the sky.
WET_CHANCE_SHOWN = 20


def _roughness(code: int) -> tuple[int, int]:
    """Order weather codes so that the one most worth warning about is highest."""
    if code >= 95:
        rank = 5  # thunderstorm
    elif 71 <= code <= 77 or code in (85, 86):
        rank = 4  # snow
    elif 51 <= code <= 67 or 80 <= code <= 82:
        rank = 3  # rain
    elif code in (45, 48):
        rank = 2  # fog
    else:
        rank = 1
    return rank, code


async def fetch_forecast(
    session: aiohttp.ClientSession, place: Place, unit: str = "F"
) -> Forecast:
    unit = unit.upper()
    if unit not in ("F", "C"):
        raise ValueError("The temperature unit must be F or C.")
    try:
        data = await _get_json(
            session,
            FORECAST_URL,
            latitude=f"{place.latitude:.4f}",
            longitude=f"{place.longitude:.4f}",
            hourly="temperature_2m,weather_code,precipitation_probability",
            forecast_hours="24",
            daily="weather_code,temperature_2m_max,temperature_2m_min",
            forecast_days=str(OUTLOOK_DAYS + 1),
            temperature_unit="fahrenheit" if unit == "F" else "celsius",
            timezone="auto",
        )
        hourly = data["hourly"]
        temperatures = [float(value) for value in hourly["temperature_2m"] if value is not None]
        codes = [int(value) for value in hourly["weather_code"] if value is not None]
        chances = [
            int(value)
            for value in hourly.get("precipitation_probability") or []
            if value is not None
        ]
        daily = data["daily"]
        # The first day is today, which the other pages already cover.
        days = tuple(
            DayOutlook(
                day=date.fromisoformat(daily["time"][index]),
                high=float(daily["temperature_2m_max"][index]),
                low=float(daily["temperature_2m_min"][index]),
                code=int(daily["weather_code"][index]),
            )
            for index in range(1, len(daily["time"]))
        )[:OUTLOOK_DAYS]
        if not days:
            raise ValueError("no days")
        return Forecast(
            place=place.label or place.name,
            unit=unit,
            high=max(temperatures),
            low=min(temperatures),
            code=max(codes, key=_roughness),
            wet_chance=max(chances) if chances else None,
            days=days,
        )
    except SourceError as err:
        raise SourceError(f"Could not get the forecast for {place.name}: {err}.") from err
    except (KeyError, IndexError, TypeError, ValueError) as err:
        raise SourceError(f"Could not read the forecast for {place.name}.") from err


def next_day_text(forecast: Forecast) -> str:
    """The next 24 hours: a large icon, the place, then the range and the sky."""
    description, emoji = describe_weather(forecast.code)
    rank = _roughness(forecast.code)[0]
    if forecast.wet_chance is not None and forecast.wet_chance >= WET_CHANCE_SHOWN:
        kind = {5: "Storm", 4: "Snow"}.get(rank, "Rain")
        description = f"{kind} {forecast.wet_chance}%"
    top = f"{forecast.place} 24h"
    if emoji:
        top = f"{{icon:{emoji}}}{top}"
    bottom = (
        f"{{{WARM}}}H{round(forecast.high)}\u00b0{{}} "
        f"{{{COOL}}}L{round(forecast.low)}\u00b0{{}} {description}"
    ).strip()
    return f"{top}\n{bottom}"


def outlook_text(forecast: Forecast) -> str:
    """The days after today, one column each: day and icon, then high and low."""
    columns = []
    for day in forecast.days:
        emoji = describe_weather(day.code)[1]
        columns.append(
            f"{day.day:%a} {emoji}".strip()
            + f"\n{{{WARM}}}{round(day.high)}\u00b0{{}} {{{COOL}}}{round(day.low)}\u00b0{{}}"
        )
    return "{col}".join(columns)


def weather_text(weather: Weather) -> str:
    """A large icon, then two lines: place and temperature, conditions and range."""
    description, emoji = describe_weather(weather.code, weather.is_day)
    top = f"{weather.place} {round(weather.temperature)}\u00b0{weather.unit}"
    if emoji:
        top = f"{{icon:{emoji}}}{top}"
    bottom = (
        f"{description} {{{WARM}}}H{round(weather.high)}\u00b0{{}} "
        f"{{{COOL}}}L{round(weather.low)}\u00b0{{}}"
    ).strip()
    return f"{top}\n{bottom}"


# --- world clock --------------------------------------------------------------


@dataclass(frozen=True)
class ClockPlace:
    label: str
    timezone: str


async def find_clock_place(session: aiohttp.ClientSession, query: str) -> ClockPlace:
    """Resolve a city, a postal code or a zone name like Europe/London."""
    typed = " ".join(query.split())
    if typed.upper() in ("UTC", "GMT", "Z", "ZULU"):
        return ClockPlace(typed.upper() if typed.upper() != "Z" else "UTC", "UTC")
    if "/" in typed:
        try:
            ZoneInfo(typed)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise SourceError(f"'{typed}' is not a known time zone.") from None
        return ClockPlace(typed.rsplit("/", 1)[-1].replace("_", " "), typed)
    place = await find_place(session, typed)
    try:
        ZoneInfo(place.timezone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise SourceError(f"Could not work out the time zone for '{typed}'.") from None
    # Show what was typed unless it was a postal code.
    label = place.name if any(ch.isdigit() for ch in typed) else typed.split(",")[0]
    return ClockPlace(label, place.timezone)


def world_clock_text(places: list[ClockPlace], now: datetime) -> str:
    """One scrolling line: each place in colour, then its local time."""
    parts = []
    for place in places:
        local = now.astimezone(ZoneInfo(place.timezone))
        time = f"{local.hour % 12 or 12}:{local:%M} {local:%p}"
        parts.append(f"{{{COOL}}}{place.label}{{}} {time}")
    return "    ".join(parts)
