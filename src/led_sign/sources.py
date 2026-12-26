"""Live content for the sign: stock quotes, weather and news headlines.

Both fetchers return plain data, and the ``*_text`` functions turn that data
into the text the renderer draws, with ``{colour}`` markers.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
import math
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp

USER_AGENT = "Mozilla/5.0 (compatible; led-sign)"
TIMEOUT = aiohttp.ClientTimeout(total=15)

# Yahoo Finance's chart endpoint is unofficial but needs no key.
QUOTE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=1d"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ZIP_URL = "https://api.zippopotam.us/us"
ALERTS_URL = "https://api.weather.gov/alerts/active"  # United States only
US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee",
    "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}

MAX_SYMBOLS = 20
_SYMBOL = re.compile(r"^[A-Z0-9.\-^=]{1,12}$")

UP = "#00ff00"
DOWN = "#ff0000"
FLAT = "#aaaaaa"
UNCHANGED = "#ffdd00"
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


def stock_tile_texts(quote: Quote) -> list[str]:
    """Two short lines for a small area, widest first: the caller uses the first that fits.

    The symbol, green when the stock is up on the day, red when down and
    yellow when unchanged, over the change in percent.
    """
    change = quote.change_percent
    if change is None:
        return [f"{quote.symbol}\n{_price(quote.price)}", quote.symbol]
    colour = UP if change > 0.005 else DOWN if change < -0.005 else UNCHANGED
    top = f"{{{colour}}}{quote.symbol}{{}}"
    return [f"{top}\n{change:+.2f}%", f"{top}\n{change:+.1f}%", f"{top}\n{change:+.0f}%"]


# --- pictures ---------------------------------------------------------------


async def fetch_picture(session: aiohttp.ClientSession, url: str, limit: int) -> bytes:
    """Download a picture from a web address, up to ``limit`` bytes."""
    url = url.strip()
    if not re.match(r"(?i)https?://", url) or not urlsplit(url).hostname or re.search(r"\s", url):
        raise ValueError("The image's address must start with http:// or https://.")
    try:
        async with session.get(
            url, headers={"User-Agent": USER_AGENT, "Accept": "image/*,*/*"}, timeout=TIMEOUT
        ) as response:
            if response.status != 200:
                raise SourceError(f"Could not get the image: the server answered {response.status}.")
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.content.iter_chunked(65536):
                size += len(chunk)
                if size > limit:
                    raise SourceError("Could not get the image: the file is too large.")
                chunks.append(chunk)
            return b"".join(chunks)
    except (aiohttp.ClientError, TimeoutError) as err:
        raise SourceError(f"Could not get the image: {str(err) or type(err).__name__}.") from err


# --- quote of the day -------------------------------------------------------

ZENQUOTES_URL = "https://zenquotes.io/api/today"
FAVQS_URL = "https://favqs.com/api/qotd"
MAX_QUOTE_LENGTH = 300


@dataclass(frozen=True)
class DailyQuote:
    text: str
    author: str


def _daily_quote(text, author) -> DailyQuote:
    text = _clean(str(text or "")).strip("\"\u201c\u201d ")
    if not text:
        raise SourceError("the answer had no quote in it")
    return DailyQuote(_shorten(text, MAX_QUOTE_LENGTH), _clean(str(author or "")))


async def fetch_daily_quote(session: aiohttp.ClientSession) -> DailyQuote:
    """Today's quote from ZenQuotes, or from FavQs if that fails."""
    try:
        data = await _get_json(session, ZENQUOTES_URL)
        return _daily_quote(data[0]["q"], data[0].get("a"))
    except (SourceError, KeyError, IndexError, TypeError, AttributeError):
        pass
    try:
        data = await _get_json(session, FAVQS_URL)
        return _daily_quote(data["quote"]["body"], data["quote"].get("author"))
    except SourceError as err:
        raise SourceError(f"No quote of the day: {err}.") from err
    except (KeyError, IndexError, TypeError, AttributeError) as err:
        raise SourceError("No quote of the day could be fetched.") from err


def quote_author_text(item: DailyQuote) -> str:
    """Who said it, in colour; empty when the quote names nobody."""
    return f"{{{WARM}}}- {item.author}{{}}" if item.author else ""


def quote_text(item: DailyQuote) -> str:
    """The quote in quotation marks, then who said it in colour."""
    return f'"{item.text}" {quote_author_text(item)}'.rstrip()


# --- holidays ---------------------------------------------------------------

# (month, day) -> emoji, for holidays that fall on the same date every year.
_FIXED_HOLIDAYS = {
    (1, 1): "\U0001f386",  # New Year's Day: fireworks
    (2, 14): "\u2764\ufe0f",  # Valentine's Day: heart
    (3, 17): "\u2618\ufe0f",  # St Patrick's Day: shamrock
    (7, 4): "\U0001f1fa\U0001f1f8",  # Independence Day: United States flag
    (10, 31): "\U0001f383",  # Halloween: jack-o'-lantern
    (12, 24): "\U0001f385",  # Christmas Eve: Santa
    (12, 25): "\U0001f384",  # Christmas: tree
    (12, 31): "\U0001f389",  # New Year's Eve: party popper
}


def _easter(year: int) -> date:
    """Easter Sunday in the Gregorian calendar (the "anonymous" algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (b - (b + 8) // 25 + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


def _thanksgiving(year: int) -> date:
    """The fourth Thursday of November (United States)."""
    first = date(year, 11, 1)
    return first + timedelta(days=(3 - first.weekday()) % 7 + 21)


def holiday_emoji(day: date) -> str:
    """The emoji for a holiday that falls on this day, or "" on other days."""
    found = _FIXED_HOLIDAYS.get((day.month, day.day))
    if found:
        return found
    if day == _easter(day.year):
        return "\U0001f423"  # hatching chick
    if day == _thanksgiving(day.year):
        return "\U0001f983"  # turkey
    return ""


# --- news -------------------------------------------------------------------

# Feeds that can be asked for by name. All answered without a key when added.
NEWS_FEEDS = {
    "BBC": "https://feeds.bbci.co.uk/news/rss.xml",
    "BBC World": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "BBC Tech": "https://feeds.bbci.co.uk/news/technology/rss.xml",
    "NPR": "https://feeds.npr.org/1001/rss.xml",
    "NYT": "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml",
    "CNBC": "https://www.cnbc.com/id/100003114/device/rss/rss.html",
    "ESPN": "https://www.espn.com/espn/rss/news",
    "Hacker News": "https://news.ycombinator.com/rss",
    "Ars Technica": "https://feeds.arstechnica.com/arstechnica/index",
    "The Verge": "https://www.theverge.com/rss/index.xml",
    "TechCrunch": "https://techcrunch.com/feed/",
}
MAX_FEEDS = 6
MAX_HEADLINES = 12
DEFAULT_HEADLINES = 5
MAX_HEADLINE_LENGTH = 140
MAX_SOURCE_LENGTH = 20
MAX_FILTER_WORDS = 20
MAX_FEED_BYTES = 2_000_000
NEWS_GAP = "     "  # between headlines that scroll past on one line
_FEED_ACCEPT = "application/rss+xml, application/atom+xml, application/xml, text/xml, */*"
_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Feed:
    name: str  # what the sign calls it; empty means "use the feed's own title"
    url: str


@dataclass(frozen=True)
class Headline:
    source: str
    title: str


def _feed_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


_FEEDS_BY_KEY = {_feed_key(name): Feed(name, url) for name, url in NEWS_FEEDS.items()}


def parse_feeds(text: str | list[str]) -> list[Feed]:
    """Turn "BBC, NPR" or lines of feed addresses into feeds.

    Each entry is the name of a feed in ``NEWS_FEEDS`` or the http(s) address
    of any RSS or Atom feed. Entries go on separate lines or are separated by
    semicolons; names can also be separated by commas.
    """
    entries = re.split(r"[;\n]+", text) if isinstance(text, str) else [str(x) for x in text]
    feeds: list[Feed] = []
    for entry in entries:
        entry = entry.strip()
        if re.match(r"(?i)https?://", entry):
            parts = urlsplit(entry)
            if not parts.hostname or re.search(r"\s", entry):
                raise ValueError(f"'{entry}' is not a web address.")
            found = [Feed("", entry)]
        elif "://" in entry:
            raise ValueError("A feed's address must start with http:// or https://.")
        else:
            found = []
            for name in entry.split(","):
                if not name.strip():
                    continue
                feed = _FEEDS_BY_KEY.get(_feed_key(name))
                if feed is None:
                    raise ValueError(
                        f"'{name.strip()}' is not a feed I know. Give the feed's web "
                        f"address, or one of: {', '.join(NEWS_FEEDS)}."
                    )
                found.append(feed)
        for feed in found:
            if all(feed.url != other.url for other in feeds):
                feeds.append(feed)
    if not feeds:
        raise ValueError("Give at least one news feed.")
    if len(feeds) > MAX_FEEDS:
        raise ValueError(f"At most {MAX_FEEDS} feeds at a time.")
    return feeds


def parse_words(text: str | list[str] | None) -> list[str]:
    """Turn "Ravens, city council" into the words and phrases to look for."""
    if not text:
        return []
    parts = re.split(r"[,;\n]+", text) if isinstance(text, str) else [str(x) for x in text]
    words: list[str] = []
    for part in parts:
        word = " ".join(part.lower().split())
        if word and word not in words:
            words.append(word)
    if len(words) > MAX_FILTER_WORDS:
        raise ValueError(f"At most {MAX_FILTER_WORDS} words to filter by.")
    return words


def _mentions(title: str, words: list[str]) -> bool:
    """Whether the title has any of the words, as whole words, in any case."""
    return any(
        re.search(rf"(?<!\w){re.escape(word)}(?!\w)", title, re.IGNORECASE) for word in words
    )


def _local(tag) -> str:
    """An XML tag's name without its namespace."""
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _child_text(element, name: str) -> str:
    for child in element:
        if _local(child.tag) == name:
            return "".join(child.itertext())
    return ""


def _shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 3]
    if " " in cut[limit // 2 :]:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip(" ,;:-") + "..."


def _clean(text: str) -> str:
    """Feed text as plain words: no HTML, no line breaks, no markup braces."""
    text = _TAG.sub(" ", html.unescape(text))
    # Braces would be read as colour markers by the renderer.
    text = text.replace("{", "(").replace("}", ")")
    return " ".join(text.split())


def parse_feed(data: bytes) -> tuple[str, list[str]]:
    """Return an RSS or Atom feed's title and its headlines, newest first."""
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as err:
        raise SourceError("it is not an RSS or Atom feed") from err
    kind = _local(root.tag)
    if kind not in ("rss", "rdf", "feed"):
        raise SourceError("it is not an RSS or Atom feed")
    channel = root
    if kind != "feed":
        channel = next((child for child in root if _local(child.tag) == "channel"), root)
    titles: list[str] = []
    for element in root.iter():
        if _local(element.tag) in ("item", "entry"):
            title = _shorten(_clean(_child_text(element, "title")), MAX_HEADLINE_LENGTH)
            if title and title not in titles:
                titles.append(title)
    return _clean(_child_text(channel, "title")), titles


async def fetch_feed(session: aiohttp.ClientSession, feed: Feed) -> list[Headline]:
    """Fetch one feed's headlines, in the feed's order."""
    host = urlsplit(feed.url).hostname or feed.url
    try:
        async with session.get(
            feed.url,
            headers={"User-Agent": USER_AGENT, "Accept": _FEED_ACCEPT},
            timeout=TIMEOUT,
        ) as response:
            if response.status != 200:
                raise SourceError(f"the server answered {response.status}")
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.content.iter_chunked(65536):
                size += len(chunk)
                if size > MAX_FEED_BYTES:
                    raise SourceError("the feed is too large")
                chunks.append(chunk)
        title, titles = parse_feed(b"".join(chunks))
    except SourceError as err:
        raise SourceError(f"No headlines from {feed.name or host}: {err}.") from err
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        raise SourceError(
            f"No headlines from {feed.name or host}: {str(err) or type(err).__name__}."
        ) from err
    source = feed.name or _shorten(title or host.removeprefix("www."), MAX_SOURCE_LENGTH)
    return [Headline(source, title) for title in titles]


async def fetch_headlines(
    session: aiohttp.ClientSession,
    feeds: list[Feed],
    count: int = DEFAULT_HEADLINES,
    only: list[str] | None = None,
    skip: list[str] | None = None,
) -> list[Headline]:
    """The newest ``count`` headlines, taking turns between the feeds.

    ``only`` keeps headlines that mention any of its words; ``skip`` drops
    those that mention any of its words. A feed that fails is left out as
    long as another one works.
    """
    per_feed: list[list[Headline]] = []
    errors: list[str] = []
    for feed in feeds:
        try:
            found = await fetch_feed(session, feed)
        except SourceError as err:
            errors.append(str(err))
            continue
        per_feed.append(
            [
                item
                for item in found
                if (not only or _mentions(item.title, only))
                and not (skip and _mentions(item.title, skip))
            ]
        )
    if not per_feed:
        raise SourceError(" ".join(errors))
    chosen: list[Headline] = []
    for row in range(max(len(items) for items in per_feed)):
        for items in per_feed:
            if row < len(items) and len(chosen) < count:
                if all(items[row].title != other.title for other in chosen):
                    chosen.append(items[row])
    if not chosen:
        if only or skip:
            raise SourceError("No headline matches the words you filtered by.")
        raise SourceError("The feeds have no headlines right now.")
    return chosen


def headline_text(item: Headline, show_source: bool = True) -> str:
    """One headline, with where it is from in colour in front."""
    if show_source and item.source:
        return f"{{{WARM}}}{item.source}{{}} {item.title}"
    return item.title


def news_ticker_text(items: list[Headline], show_source: bool = True) -> str:
    """Every headline on one line, to scroll past."""
    if show_source:
        return NEWS_GAP.join(headline_text(item) for item in items)
    return f"{NEWS_GAP}{{{WARM}}}*{{}}{NEWS_GAP}".join(item.title for item in items)


# --- weather ----------------------------------------------------------------


@dataclass(frozen=True)
class Place:
    name: str
    latitude: float
    longitude: float
    timezone: str = ""
    label: str = ""  # what the user typed, when that reads better than the name


MAX_PLACES = 8
MAX_CLOCK_PLACES = 15
# Short names people type that the place search does not understand.
PLACE_ALIASES = {
    "dc": "Washington, District of Columbia",
    "washington dc": "Washington, District of Columbia",
    "washington, dc": "Washington, District of Columbia",
    "nyc": "New York, New York",
    "la": "Los Angeles, California",
    "sf": "San Francisco, California",
}


def parse_places(text: str | list[str], limit: int = 0) -> list[str]:
    """Split "Baltimore; London; 90210" (or one place per line) into a list."""
    parts = re.split(r"[;\n]+", text) if isinstance(text, str) else list(text)
    places = [" ".join(str(part).split()) for part in parts]
    places = [place for place in places if place]
    if not places:
        raise ValueError("Give at least one place.")
    limit = limit or MAX_PLACES
    if len(places) > limit:
        raise ValueError(f"At most {limit} places at a time.")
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
    wind: float = 0.0  # miles an hour
    gusts: float = 0.0  # miles an hour
    wind_from: float | None = None  # degrees; 0 is from the north

    @property
    def wind_chill(self) -> float | None:
        """How cold the wind makes it feel, in this weather's unit.

        The US National Weather Service formula, which applies at 50°F or
        colder with a wind of at least 3 miles an hour; otherwise None.
        """
        fahrenheit = self.temperature if self.unit == "F" else self.temperature * 9 / 5 + 32
        if fahrenheit > 50 or self.wind < 3:
            return None
        blow = self.wind**0.16
        chill = 35.74 + 0.6215 * fahrenheit - 35.75 * blow + 0.4275 * fahrenheit * blow
        chill = min(chill, fahrenheit)
        return chill if self.unit == "F" else (chill - 32) * 5 / 9


COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def wind_text(weather: Weather) -> str:
    """The wind's speed and where it blows from, then gusts and the wind chill."""
    metric = weather.unit == "C"
    scale, name = (1.609344, "km/h") if metric else (1.0, "mph")
    speed = round(weather.wind * scale)
    if speed < 1:
        top = "Wind calm"
    else:
        top = f"Wind {speed} {name}"
        if weather.wind_from is not None:
            top += f" {COMPASS[round(weather.wind_from / 45) % 8]}"
    parts = []
    gusts = round(weather.gusts * scale)
    if gusts > speed:
        parts.append(f"Gusts {gusts}")
    chill = weather.wind_chill
    if chill is not None:
        parts.append(f"{{{COOL}}}Feels {round(chill)}\u00b0{{}}")
    text = f"{{icon:\U0001F4A8}}{top}"
    return f"{text}\n{' '.join(parts)}" if parts else text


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
    if re.fullmatch(r"\d{5}", query):
        found = await _find_zip(session, query)
        if found:
            return found
    name, _, region = (part.strip() for part in query.partition(","))
    region = US_STATES.get(region.upper(), region)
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
        # A region that matches nothing is a miss, not "any place of that name".
        results = narrowed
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


async def _find_zip(session: aiohttp.ClientSession, code: str) -> Place | None:
    """Look up a United States ZIP code, which the place search often lacks."""
    try:
        data = await _get_json(session, f"{ZIP_URL}/{code}")
        spot = data["places"][0]
        return Place(
            name=str(spot["place name"]),
            latitude=float(spot["latitude"]),
            longitude=float(spot["longitude"]),
            timezone="",
        )
    except (SourceError, KeyError, IndexError, TypeError, ValueError):
        return None


@dataclass(frozen=True)
class DayTemperatures:
    """Today's temperature at a place, hour by hour from midnight."""

    place: str
    unit: str
    hours: tuple[float, ...]
    now: int  # which of the hours is the current one

    @property
    def high(self) -> float:
        return max(self.hours)

    @property
    def low(self) -> float:
        return min(self.hours)


async def fetch_day_temperatures(
    session: aiohttp.ClientSession, place: Place, unit: str = "F"
) -> DayTemperatures:
    """Today's hourly temperatures: measured for the hours gone, forecast for the rest."""
    unit = unit.upper()
    if unit not in ("F", "C"):
        raise ValueError("The temperature unit must be F or C.")
    try:
        data = await _get_json(
            session,
            FORECAST_URL,
            latitude=f"{place.latitude:.4f}",
            longitude=f"{place.longitude:.4f}",
            current="temperature_2m",
            hourly="temperature_2m",
            temperature_unit="fahrenheit" if unit == "F" else "celsius",
            timezone="auto",
            forecast_days="1",
        )
        hours = tuple(
            float(value) for value in data["hourly"]["temperature_2m"][:24] if value is not None
        )
        now = datetime.fromisoformat(data["current"]["time"]).hour
    except (KeyError, IndexError, TypeError, ValueError) as err:
        raise SourceError(f"The weather service sent an answer I could not read: {err}") from err
    if len(hours) < 2:
        raise SourceError(f"There are no hourly temperatures for {place.name} today.")
    return DayTemperatures(place.label or place.name, unit, hours, min(now, len(hours) - 1))


def temperature_graph_key(day: DayTemperatures) -> str:
    """Text that changes when the graph would: used to tell whether to send it again."""
    return f"graph {day.place} {day.now} " + " ".join(str(round(hour)) for hour in day.hours)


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
            current="temperature_2m,weather_code,is_day,wind_speed_10m,wind_gusts_10m,wind_direction_10m",
            wind_speed_unit="mph",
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
            wind=float(current.get("wind_speed_10m") or 0),
            gusts=float(current.get("wind_gusts_10m") or 0),
            wind_from=(
                float(current["wind_direction_10m"])
                if current.get("wind_direction_10m") is not None
                else None
            ),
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
class HourOutlook:
    time: datetime  # local to the place, without a zone
    temperature: float
    code: int
    is_day: bool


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
    hours: tuple[HourOutlook, ...] = ()  # the next HOURLY_HOURS, hour by hour


OUTLOOK_DAYS = 3
SUMMARY_HOURS = 24
HOURLY_HOURS = 36
HOURLY_STEPS = (1, 2, 3)
HOURLY_SPANS = (12, 24, 36)
HOURS_PER_PAGE = 4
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
            hourly="temperature_2m,weather_code,precipitation_probability,is_day",
            forecast_hours=str(HOURLY_HOURS),
            daily="weather_code,temperature_2m_max,temperature_2m_min",
            forecast_days=str(OUTLOOK_DAYS + 1),
            temperature_unit="fahrenheit" if unit == "F" else "celsius",
            timezone="auto",
        )
        hourly = data["hourly"]
        day_flags = hourly.get("is_day") or []
        hours = tuple(
            HourOutlook(
                time=datetime.fromisoformat(moment),
                temperature=float(temperature),
                code=int(code),
                is_day=bool(day_flags[index]) if index < len(day_flags) else True,
            )
            for index, (moment, temperature, code) in enumerate(
                zip(hourly["time"], hourly["temperature_2m"], hourly["weather_code"])
            )
            if temperature is not None and code is not None
        )[:HOURLY_HOURS]
        # The summary page covers only the first day of those hours.
        temperatures = [hour.temperature for hour in hours[:SUMMARY_HOURS]]
        codes = [hour.code for hour in hours[:SUMMARY_HOURS]]
        chances = [
            int(value)
            for value in (hourly.get("precipitation_probability") or [])[:SUMMARY_HOURS]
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
            hours=hours,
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


def _hour_label(moment: datetime) -> str:
    return f"{moment.hour % 12 or 12}{'AM' if moment.hour < 12 else 'PM'}"


def hourly_texts(
    forecast: Forecast, step: int = 1, hours: int = HOURLY_HOURS, per_page: int = HOURS_PER_PAGE
) -> list[str]:
    """The coming hours, a few to a page: the hour, then an icon and the temperature.

    ``step`` is how many hours apart the columns are, ``hours`` how far ahead
    to go and ``per_page`` how many columns share a page.
    """
    if step not in HOURLY_STEPS:
        raise ValueError(f"The hours can be {', '.join(map(str, HOURLY_STEPS))} apart.")
    if hours not in HOURLY_SPANS:
        raise ValueError(f"The hourly forecast can cover {', '.join(map(str, HOURLY_SPANS))} hours.")
    columns = []
    for hour in forecast.hours[:hours:step]:
        emoji = describe_weather(hour.code, hour.is_day)[1]
        columns.append(
            f"{_hour_label(hour.time)}\n{emoji}{{{WARM}}}{round(hour.temperature)}\u00b0{{}}"
        )
    return [
        "{col}".join(columns[index : index + per_page])
        for index in range(0, len(columns), per_page)
    ]


@dataclass(frozen=True)
class Alert:
    """A weather alert in force, such as "Winter Storm Warning"."""

    event: str
    ends: datetime | None  # in the place's own time


async def fetch_alerts(session: aiohttp.ClientSession, place: Place) -> list[Alert]:
    """The weather alerts in force at a place, from the US National Weather Service.

    The service lists an alert from when it is issued until it ends or is
    cancelled. It covers the United States only.
    """
    try:
        data = await _get_json(
            session, ALERTS_URL, point=f"{place.latitude:.4f},{place.longitude:.4f}"
        )
    except SourceError as err:
        raise SourceError(
            f"Could not get weather alerts for {place.name} (United States only): {err}."
        ) from err
    alerts: list[Alert] = []
    try:
        for feature in data.get("features") or []:
            details = feature["properties"]
            event = _clean(str(details.get("event") or ""))
            if not event or any(alert.event == event for alert in alerts):
                continue
            ends = None
            stamp = details.get("ends") or details.get("expires")
            if stamp:
                ends = datetime.fromisoformat(str(stamp)).replace(tzinfo=None)
            alerts.append(Alert(event, ends))
    except (KeyError, TypeError, ValueError, AttributeError) as err:
        raise SourceError(f"Could not read the weather alerts for {place.name}.") from err
    return alerts


def alert_text(alert: Alert, now: datetime | None = None) -> str:
    """A warning sign, the alert in red, and when it ends."""
    text = f"{{icon:\u26a0\ufe0f}}{{{DOWN}}}{alert.event}{{}}"
    if alert.ends is None:
        return text
    today = (now or datetime.now()).date()
    day = "" if alert.ends.date() == today else f"{alert.ends:%a} "
    return f"{text}\nuntil {day}{_clock_label(alert.ends)}"


def _clock_label(when: datetime) -> str:
    """7 PM, or 7:30 PM when not on the hour."""
    hour = when.hour % 12 or 12
    half = "AM" if when.hour < 12 else "PM"
    return f"{hour} {half}" if when.minute == 0 else f"{hour}:{when.minute:02d} {half}"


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


def _short_time(moment: datetime) -> str:
    """A time narrow enough to put two on a line: "7:22a", "10:30p"."""
    return f"{moment.hour % 12 or 12}:{moment:%M}{'a' if moment.hour < 12 else 'p'}"


# --- sunrise and sunset ---


@dataclass(frozen=True)
class Sun:
    place: str
    sunrise: datetime  # local time at the place
    sunset: datetime
    daylight: tuple[float, ...] = ()  # seconds of daylight today, then tomorrow


async def fetch_sun(session: aiohttp.ClientSession, place: Place) -> Sun:
    try:
        data = await _get_json(
            session,
            FORECAST_URL,
            latitude=f"{place.latitude:.4f}",
            longitude=f"{place.longitude:.4f}",
            daily="sunrise,sunset,daylight_duration",
            timezone="auto",
            forecast_days="2",
        )
        daily = data["daily"]
        return Sun(
            place=place.label or place.name,
            sunrise=datetime.fromisoformat(daily["sunrise"][0]),
            sunset=datetime.fromisoformat(daily["sunset"][0]),
            daylight=tuple(
                float(value)
                for value in (daily.get("daylight_duration") or [])[:2]
                if value is not None
            ),
        )
    except SourceError as err:
        raise SourceError(f"Could not get the sunrise for {place.name}: {err}.") from err
    except (KeyError, IndexError, TypeError, ValueError) as err:
        # Near the poles there are days with no sunrise or sunset at all.
        raise SourceError(f"There is no sunrise and sunset for {place.name} today.") from err


def sun_text(sun: Sun) -> str:
    """Today's sunrise and sunset at a place."""
    return (
        f"{{icon:\U0001F305}}{sun.place} sun\n"
        f"{{{WARM}}}{_short_time(sun.sunrise)}{{}} - "
        f"{{{COOL}}}{_short_time(sun.sunset)}{{}}"
    )


def _hours_minutes(seconds: float) -> tuple[int, int]:
    return divmod(round(seconds / 60), 60)


def daylight_text(sun: Sun) -> str:
    """How long the sun is up today and tomorrow, and how much that changes."""
    if not sun.daylight:
        raise SourceError(f"There is no length of day for {sun.place}.")
    hours, minutes = _hours_minutes(sun.daylight[0])
    text = f"{{icon:\u2600\ufe0f}}Today {hours}h {minutes}m"
    if len(sun.daylight) > 1:
        next_hours, next_minutes = _hours_minutes(sun.daylight[1])
        text += f"\nTmw {next_hours}h {next_minutes}m"
        change = (next_hours * 60 + next_minutes) - (hours * 60 + minutes)
        if change:
            text += f" {{{WARM if change > 0 else COOL}}}{change:+d}m{{}}"
    return text


# --- moon ---

SYNODIC_MONTH = 29.530588853  # days from one new moon to the next, on average
_KNOWN_NEW_MOON = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)
_MOON_PHASES = (  # (the cycle fraction it ends at, name, emoji)
    (0.03, "New moon", "\U0001F311"),
    (0.22, "Waxing crescent", "\U0001F312"),
    (0.28, "First quarter", "\U0001F313"),
    (0.47, "Waxing gibbous", "\U0001F314"),
    (0.53, "Full moon", "\U0001F315"),
    (0.72, "Waning gibbous", "\U0001F316"),
    (0.78, "Last quarter", "\U0001F317"),
    (0.97, "Waning crescent", "\U0001F318"),
    (1.01, "New moon", "\U0001F311"),
)


@dataclass(frozen=True)
class Moon:
    name: str
    emoji: str
    lit: int  # percent of the disc that is lit
    next_name: str  # "Full" or "New", whichever comes first
    next_date: date


def moon_phase(now: datetime) -> Moon:
    """The moon's phase, from the average length of its cycle.

    This needs no network. The real moon runs up to about half a day ahead of
    or behind the average, so the date of the next full or new moon can be a
    day out.
    """
    days = (now.astimezone(timezone.utc) - _KNOWN_NEW_MOON).total_seconds() / 86400
    fraction = (days % SYNODIC_MONTH) / SYNODIC_MONTH
    name, emoji = next((n, e) for end, n, e in _MOON_PHASES if fraction < end)
    lit = round((1 - math.cos(2 * math.pi * fraction)) / 2 * 100)
    to_full = ((0.5 - fraction) % 1) * SYNODIC_MONTH
    to_new = ((1 - fraction) % 1) * SYNODIC_MONTH
    # While the moon is full (or new), the next thing to wait for is the other one.
    if name == "Full moon" or (name != "New moon" and to_new < to_full):
        next_name, wait = "New", to_new
    else:
        next_name, wait = "Full", to_full
    return Moon(name, emoji, lit, next_name, (now + timedelta(days=wait)).date())


def moon_text(moon: Moon) -> str:
    return (
        f"{{icon:{moon.emoji}}}{moon.name}\n"
        f"{moon.lit}% {{{COOL}}}{moon.next_name} {moon.next_date:%b} {moon.next_date.day}{{}}"
    )


# --- tides (NOAA, United States only) ---

TIDE_STATIONS_URL = "https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations.json"
TIDE_URL = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
MAX_TIDE_STATION_KM = 80.0
_tide_stations: list["TideStation"] = []


@dataclass(frozen=True)
class TideStation:
    id: str
    name: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class Tide:
    time: datetime  # local time at the station
    high: bool


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (lat1, lon1, lat2, lon2))
    a = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(a))


async def find_tide_station(session: aiohttp.ClientSession, place: Place) -> TideStation:
    """The NOAA tide station nearest a place. NOAA covers United States coasts."""
    global _tide_stations
    if not _tide_stations:
        try:
            data = await _get_json(session, TIDE_STATIONS_URL, type="tidepredictions")
            _tide_stations = [
                TideStation(str(s["id"]), str(s["name"]), float(s["lat"]), float(s["lng"]))
                for s in data["stations"]
            ]
        except SourceError as err:
            raise SourceError(f"Could not get the list of tide stations: {err}.") from err
        except (KeyError, TypeError, ValueError) as err:
            raise SourceError("Could not read the list of tide stations.") from err
    if not _tide_stations:
        raise SourceError("The list of tide stations is empty.")
    nearest = min(
        _tide_stations,
        key=lambda s: _distance_km(place.latitude, place.longitude, s.latitude, s.longitude),
    )
    away = _distance_km(place.latitude, place.longitude, nearest.latitude, nearest.longitude)
    if away > MAX_TIDE_STATION_KM:
        raise SourceError(
            f"There is no tide station near {place.label or place.name}. "
            "Tides are available for places on United States coasts."
        )
    return nearest


async def fetch_tides(
    session: aiohttp.ClientSession, station: TideStation, start: date
) -> list[Tide]:
    """High and low tides at a station for ``start`` and the two days after."""
    try:
        data = await _get_json(
            session,
            TIDE_URL,
            product="predictions",
            interval="hilo",
            datum="MLLW",
            station=station.id,
            time_zone="lst_ldt",
            units="english",
            format="json",
            begin_date=f"{start:%Y%m%d}",
            range="72",
        )
        if "predictions" not in data:
            raise SourceError(str((data.get("error") or {}).get("message", "no data")).strip())
        return [
            Tide(datetime.strptime(item["t"], "%Y-%m-%d %H:%M"), item["type"] == "H")
            for item in data["predictions"]
        ]
    except SourceError as err:
        raise SourceError(f"Could not get the tides at {station.name}: {err}.") from err
    except (KeyError, TypeError, ValueError, AttributeError) as err:
        raise SourceError(f"Could not read the tides at {station.name}.") from err


def tide_text(place: str, tides: list[Tide], now: datetime) -> str:
    """The next high and the next low tide after ``now`` (station local time)."""
    coming = [tide for tide in tides if tide.time >= now]
    upcoming = [
        tide
        for kind in (True, False)
        if (tide := next((t for t in coming if t.high is kind), None))
    ]
    if not upcoming:
        raise SourceError(f"There are no tide times for {place}.")
    upcoming.sort(key=lambda tide: tide.time)
    bottom = " ".join(
        f"{{{WARM if tide.high else COOL}}}{'H' if tide.high else 'L'} {_short_time(tide.time)}{{}}"
        for tide in upcoming
    )
    return f"{{icon:\U0001F30A}}{place} tide\n{bottom}"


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


# --- traffic (Maryland) -------------------------------------------------------

# Maryland's CHART programme publishes these without a key. Maryland only.
CHART_URL = "https://chartexp1.sha.maryland.gov/CHARTExportClientService"
TRAVEL_TIMES_URL = f"{CHART_URL}/getTravelRouteDataJSON.do"
INCIDENTS_URL = f"{CHART_URL}/getEventMapDataJSON.do"
DEFAULT_TRAFFIC_START = "21771"
DEFAULT_TRAFFIC_END = "Gaithersburg, MD"
DEFAULT_TRAFFIC_ROADS = "I-270; I-70; MD 27"
DEFAULT_TRAFFIC_ROUTES = "I-270 South, I-70 to I-370"
DEFAULT_TRAFFIC_MILES = 15.0
MAX_TRAFFIC_ROUTES = 4
MAX_TRAFFIC_INCIDENTS = 5
_ROAD = re.compile(r"\b(I|US|MD)[- ]?(\d{1,3})\b", re.IGNORECASE)
_KEEP_UPPER = {"MM", "MD", "US", "NB", "SB", "EB", "WB"}


def road_name(prefix: str, number: str) -> str:
    """ "I-270", "US 40" or "MD 27"."""
    prefix = prefix.upper()
    return f"I-{number}" if prefix == "I" else f"{prefix} {number}"


def parse_roads(text: str | list[str]) -> list[str]:
    """Turn "i270, md 27; US-40" into ["I-270", "MD 27", "US 40"]."""
    joined = text if isinstance(text, str) else "; ".join(map(str, text))
    roads: list[str] = []
    for part in re.split(r"[;,\n]+", joined):
        part = part.strip()
        if not part:
            continue
        match = _ROAD.fullmatch(part)
        if not match:
            raise ValueError(f"'{part}' is not a road like I-270, US 40 or MD 27.")
        name = road_name(*match.groups())
        if name not in roads:
            roads.append(name)
    return roads


def parse_routes(text: str | list[str]) -> list[str]:
    """Route names, one per line or separated by semicolons (they contain commas)."""
    parts = re.split(r"[;\n]+", text) if isinstance(text, str) else list(text)
    routes = [" ".join(str(part).split()) for part in parts]
    routes = [route for route in routes if route]
    if len(routes) > MAX_TRAFFIC_ROUTES:
        raise ValueError(f"At most {MAX_TRAFFIC_ROUTES} travel time routes at a time.")
    return routes


@dataclass(frozen=True)
class TravelTime:
    """A stretch of road the state times, for example "I-270 South, I-70 to I-370"."""

    name: str
    minutes: int
    speed: int  # miles an hour
    miles: float

    @property
    def road(self) -> str:
        match = _ROAD.search(self.name)
        return road_name(*match.groups()) if match else ""


@dataclass(frozen=True)
class Incident:
    kind: str  # "Collision", "Disabled Vehicle", ...
    road: str  # "I-270", or "" when it is on a road without a number
    where: str  # "South at MM 22.0"
    lanes: str  # "1 of 4 lanes closed", or ""
    latitude: float
    longitude: float


async def fetch_travel_times(session: aiohttp.ClientSession) -> list[TravelTime]:
    """Every stretch of road Maryland currently has a travel time for."""
    try:
        data = await _get_json(session, TRAVEL_TIMES_URL)
        return [
            TravelTime(
                name=" ".join(str(item["name"]).split()),
                minutes=max(1, round(float(item["travelTimeSecs"]) / 60)),
                speed=round(float(item.get("speed") or 0)),
                miles=float(item.get("length") or 0),
            )
            for item in data["data"]
            if item.get("statsState") == "DATA_OK" and float(item.get("travelTimeSecs") or 0) > 0
        ]
    except SourceError as err:
        raise SourceError(f"Could not get Maryland travel times: {err}.") from err
    except (KeyError, TypeError, ValueError) as err:
        raise SourceError("Could not read Maryland's travel times.") from err


def pick_travel_times(times: list[TravelTime], wanted: list[str]) -> list[TravelTime]:
    """The routes asked for, by name or part of a name, in the order asked."""
    picked = []
    for name in wanted:
        folded = name.casefold()
        match = next(
            (item for item in times if item.name.casefold() == folded), None
        ) or next((item for item in times if folded in item.name.casefold()), None)
        if match is None:
            raise SourceError(f"Maryland has no travel time for a route called '{name}'.")
        if match not in picked:
            picked.append(match)
    return picked


def _tidy_place(text: str) -> str:
    """ "WEST AT MM 49.0 (X)" becomes "West at MM 49.0"."""
    text = re.sub(r"\([^)]*\)", " ", text)
    words = []
    for word in text.split():
        if word in _KEEP_UPPER or any(char.isdigit() for char in word):
            words.append(word)
        elif word in ("AT", "TO", "OF", "AND", "FROM", "PAST", "PRIOR", "BETWEEN"):
            words.append(word.lower())
        else:
            words.append(word.capitalize())
    return _shorten(" ".join(words), 60)


def _lanes(status: str) -> str:
    """Boil the feed's lane list down to a few words."""
    status = status.strip()
    if not status or status.lower() == "all lanes open":
        return ""
    count = re.match(r"(\d+)/(\d+)", status)
    if count and "Traffic Lane" in status:
        closed, total = int(count.group(1)), int(count.group(2))
        if closed >= total:
            return "all lanes closed"
        return f"{closed} of {total} lanes closed"
    if "Traffic Lane" in status:
        return "lane closed"
    if "Shoulder" in status:
        return "shoulder closed"
    return ""


async def fetch_incidents(session: aiohttp.ClientSession) -> list[Incident]:
    """Crashes, breakdowns and other incidents on Maryland roads right now.

    The feed also carries weather notices and safety messages; those are left
    out unless they close a traffic lane.
    """
    try:
        data = await _get_json(session, INCIDENTS_URL)
        found = []
        for item in data["data"]:
            lanes_status = str(item.get("lanesStatus") or "")
            kind = str(item.get("incidentType") or "Other")
            blocks = "Traffic Lane" in lanes_status and "closed" in lanes_status
            if kind == "Other" and not blocks and not item.get("closed"):
                continue
            _, _, spot = str(item.get("name") or "").partition("@")
            spot = spot.strip()
            road = _ROAD.match(spot)
            found.append(
                Incident(
                    kind="Incident" if kind == "Other" else _clean(kind),
                    road=road_name(*road.groups()) if road else "",
                    where=_tidy_place(spot[road.end() :] if road else spot),
                    lanes="road closed" if item.get("closed") else _lanes(lanes_status),
                    latitude=float(item["lat"]),
                    longitude=float(item["lon"]),
                )
            )
        return found
    except SourceError as err:
        raise SourceError(f"Could not get Maryland traffic incidents: {err}.") from err
    except (KeyError, TypeError, ValueError) as err:
        raise SourceError("Could not read Maryland's traffic incidents.") from err


def incidents_between(
    incidents: list[Incident], start: Place, end: Place, roads: list[str], miles: float
) -> list[Incident]:
    """Incidents on the given roads (any road, if none given) around a trip.

    "Around" is the box with the two places at its corners, widened by
    ``miles`` on every side: roads rarely follow the straight line.
    """
    lat_pad = miles / 69.0
    lon_pad = miles / (69.0 * max(0.2, math.cos(math.radians((start.latitude + end.latitude) / 2))))
    south = min(start.latitude, end.latitude) - lat_pad
    north = max(start.latitude, end.latitude) + lat_pad
    west = min(start.longitude, end.longitude) - lon_pad
    east = max(start.longitude, end.longitude) + lon_pad
    return [
        incident
        for incident in incidents
        if south <= incident.latitude <= north
        and west <= incident.longitude <= east
        and (not roads or incident.road in roads)
    ][:MAX_TRAFFIC_INCIDENTS]


def travel_time_text(item: TravelTime) -> str:
    """The road's marker, where the stretch runs, the minutes and the speed."""
    road = item.road
    heading, _, span = item.name.partition(",")
    direction = heading.replace(road, "").replace(road.replace(" ", "-"), "").strip()
    end = span.rpartition(" to ")[2].strip()
    top = f"{direction} to {end}".strip() if end else direction or item.name
    colour = UP if item.speed >= 50 else UNCHANGED if item.speed >= 30 else DOWN
    icon = f"{{icon:{road}}}" if road else ""
    return f"{icon}{top}\n{{{colour}}}{item.minutes} min{{}} {item.speed} mph"


def incident_text(incident: Incident) -> str:
    icon = f"{{icon:{incident.road}}}" if incident.road else "{icon:\u26a0\ufe0f}"
    where = incident.where
    if incident.lanes:
        where = f"{where}, {incident.lanes}" if where else incident.lanes
    top = f"{icon}{{{DOWN}}}{incident.kind}{{}}"
    return f"{top}\n{where}" if where else top


def no_incidents_text(roads: list[str]) -> str:
    where = " ".join(roads) if roads else "on your way"
    return f"{{icon:\u2705}}{{{UP}}}No incidents{{}}\n{where}"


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


def _clock_time(place: ClockPlace, now: datetime) -> str:
    local = now.astimezone(ZoneInfo(place.timezone))
    return f"{local.hour % 12 or 12}:{local:%M} {local:%p}"


def short_place_names(label: str) -> list[str]:
    """Shorter and shorter ways to write a place, for a narrow column."""
    names = [label]
    head = re.split(r",| am | an der | upon | de ", label)[0].strip()
    if head:
        names.append(head)
    words = head.split()
    if len(words) > 1:
        names.append("".join(word[0] for word in words).upper())  # San Francisco -> SF
    names.append(head[:6].strip() + ".")
    return list(dict.fromkeys(names))


def share_out(items: list, per_page: int = 3) -> list[list]:
    """Split items into pages of at most ``per_page``, as evenly as possible.

    Seven items make pages of 3, 2 and 2, not 3, 3 and 1, so that no page is
    left with a single item unless there is only one.
    """
    if not items:
        return []
    page_count = -(-len(items) // per_page)
    pages, start = [], 0
    for index in range(page_count):
        size = len(items) // page_count + (1 if index < len(items) % page_count else 0)
        pages.append(items[start : start + size])
        start += size
    return pages


def parse_place_groups(text: str | list[str], per_page: int = 3) -> list[list[str]]:
    """Read which places share a screen: one screen per line.

    "DC\\nLondon; Tokyo" is two screens, DC by itself and then the other two.
    Text on a single line is shared out evenly instead. A line with more
    than ``per_page`` places is shared out over several screens.
    """
    lines = text.splitlines() if isinstance(text, str) else [str(item) for item in text]
    lines = [line for line in lines if line.strip(" ;")]
    everything = parse_places(";".join(lines), MAX_CLOCK_PLACES)
    if len(lines) == 1:
        return share_out(everything, per_page)
    groups: list[list[str]] = []
    for line in lines:
        groups.extend(share_out(parse_places(line, MAX_CLOCK_PLACES), per_page))
    return groups


def world_clock_columns(pages: list[list[ClockPlace]], now: datetime) -> list[str]:
    """One text per page. Places that share a page get a column each, with
    the place in colour and its time below; a place by itself also gets its date."""
    texts = []
    for places in pages:
        if len(places) == 1:
            place = places[0]
            local = now.astimezone(ZoneInfo(place.timezone))
            holiday = holiday_emoji(local.date())
            texts.append(
                f"{{{COOL}}}{place.label}{{}} {_clock_time(place, now)}\n"
                + (f"{holiday} " if holiday else "")
                + f"{local:%a %b} {local.day}"
            )
        else:
            texts.append(
                "{col}".join(
                    f"{{{COOL}}}{place.label}{{}}\n{_clock_time(place, now)}" for place in places
                )
            )
    return texts


def world_clock_text(places: list[ClockPlace], now: datetime) -> str:
    """One scrolling line: each place in colour, then its local time."""
    parts = []
    for place in places:
        parts.append(f"{{{COOL}}}{place.label}{{}} {_clock_time(place, now)}")
    return "    ".join(parts)
