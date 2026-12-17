"""Web tools. They use free services and need no API keys."""

import html
import ipaddress
import re
import socket
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from typing import Annotated, Literal
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import Field

from ..registry import Context, ToolError, tool

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; Deskhand/1.0)"}
MAX_BYTES = 3_000_000


def _json(url: str, **params):
    try:
        r = httpx.get(url, params=params or None, headers=HEADERS, timeout=12, follow_redirects=True)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise ToolError(f"{urlsplit(url).hostname} did not answer: {type(e).__name__}") from None


# ------------------------------------------------------------------ search and pages


@tool(toolset="web", untrusted=True, egress=True,
      keywords="search google look up online internet latest current who is find out information website")
def web_search(query: str, ctx: Context,
               num_results: Annotated[int, Field(description="1-10, default 5", ge=1, le=10)] = 5):
    """Search the web."""
    from ddgs import DDGS
    from ddgs.exceptions import DDGSException
    hits = []
    for backend in ("bing", "google", "auto"):  # engines come and go, so fall through to the rest
        try:
            if hits := DDGS(timeout=10).text(query, max_results=num_results, backend=backend):
                break
        except DDGSException:
            continue
    if not hits:
        raise ToolError("the search engines returned nothing. Try different words.")
    results = [{"title": h["title"], "url": h["href"], "snippet": h["body"][:300]} for h in hits]
    ctx.known_urls.update(r["url"] for r in results)
    return {"results": results}


class _Text(HTMLParser):
    SKIP = {"script", "style", "nav", "footer", "header", "noscript", "svg", "form", "aside", "template"}
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr", "section", "article", "pre", "blockquote"}

    def __init__(self):
        super().__init__()
        self.out, self.depth, self.title, self.in_title = [], 0, "", False

    def handle_starttag(self, tag, attrs):
        self.depth += tag in self.SKIP
        self.in_title = tag == "title"
        if tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.depth:
            self.depth -= 1
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.depth:
            self.out.append(data)


def html_to_text(page: str) -> tuple[str, str]:
    p = _Text()
    p.feed(page)
    lines = (re.sub(r"\s+", " ", x).strip() for x in "".join(p.out).split("\n"))
    return p.title.strip(), "\n".join(x for x in lines if x)


def check_public(url: str) -> None:
    """Refuse addresses on this Mac or the local network, such as router admin pages."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ToolError("only http and https pages can be opened")
    try:
        found = {i[4][0] for i in socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)}
    except (socket.gaierror, ValueError):
        raise ToolError(f"cannot find {parts.hostname}") from None
    if not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in found):
        raise ToolError("that address is on a private network")


def _unknown_url(args: dict, ctx: Context) -> str | None:
    # A URL the model made up could carry private data in its path, so only known ones are automatic.
    if args.get("url") in ctx.known_urls:
        return None
    return "This web address did not come from you or from a search result."


@tool(toolset="web", untrusted=True, egress=True, check=_unknown_url,
      keywords="open read website page article link url http www summarize")
def fetch_webpage(url: str):
    """Read the text of a web page."""
    with httpx.Client(headers=HEADERS, timeout=15) as client:
        for _ in range(6):
            check_public(url)
            try:
                with client.stream("GET", url) as r:
                    if r.is_redirect:
                        url = urljoin(url, r.headers.get("location", ""))
                        continue
                    r.raise_for_status()
                    kind = r.headers.get("content-type", "")
                    if not re.search(r"text|json|xml", kind):
                        raise ToolError(f"not a text page ({kind or 'unknown type'})")
                    body = b""
                    for chunk in r.iter_bytes():
                        body += chunk
                        if len(body) > MAX_BYTES:
                            break
                    page = body.decode(r.encoding or "utf-8", errors="replace")
            except httpx.HTTPError as e:
                raise ToolError(f"could not open the page: {type(e).__name__}") from None
            title, text = html_to_text(page) if "html" in kind else ("", page)
            return {"url": url, "title": title, "text": text[:6000], "truncated": len(text) > 6000}
    raise ToolError("too many redirects")


@tool(toolset="web", untrusted=True, egress=True, keywords="news headlines today stories happening")
def get_news_headlines(
    ctx: Context,
    topic: Literal["world", "business", "technology", "science", "sports", "health", "entertainment"] = "world",
    country: Annotated[str, Field(description="ISO 3166 alpha-2 code, e.g. 'us'", pattern="^[A-Za-z]{2}$")] = "us",
    limit: Annotated[int, Field(ge=1, le=15)] = 5,
):
    """Get current news headlines."""
    region = country.upper()
    try:
        r = httpx.get(f"https://news.google.com/rss/headlines/section/topic/{topic.upper()}",
                      params={"hl": "en", "gl": region, "ceid": f"{region}:en"}, headers=HEADERS, timeout=12,
                      follow_redirects=True)
        r.raise_for_status()
        items = ET.fromstring(r.content).findall(".//item")[:limit]  # noqa: S314  (expat limits entity expansion)
    except (httpx.HTTPError, ET.ParseError) as e:
        raise ToolError(f"news is unavailable: {type(e).__name__}") from None
    out = [{"title": i.findtext("title"), "published": i.findtext("pubDate"), "url": i.findtext("link")} for i in items]
    ctx.known_urls.update(o["url"] for o in out if o["url"])
    return {"topic": topic, "headlines": out}


# ------------------------------------------------------------------ weather, money, words

_WMO = {0: "clear", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "icy fog",
        51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
        66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
        80: "light showers", 81: "showers", 82: "violent showers", 85: "snow showers", 86: "snow showers",
        95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with hail"}
Place = Annotated[str, Field(description="City and region/country, e.g. 'Paris, France'")]
Unit = Annotated[Literal["celsius", "fahrenheit"], Field(description="Temperature unit. Defaults to celsius.")]


def _geocode(location: str) -> dict:
    city, *rest = [p.strip() for p in location.split(",")]
    data = _json("https://geocoding-api.open-meteo.com/v1/search", name=city, count=10) or {}
    results = data.get("results")
    if not results:
        raise ToolError(f"place not found: {location}")
    for g in results:  # "Paris, Texas" must not become Paris, France
        names = {str(g.get(k, "")).lower() for k in ("admin1", "country", "country_code")}
        if rest and any(r.lower() in names for r in rest):
            return g
    return results[0]


def _forecast(g: dict, **params) -> dict:
    return _json("https://api.open-meteo.com/v1/forecast", latitude=g["latitude"], longitude=g["longitude"],
                 timezone="auto", **params) or {}


def _label(g: dict) -> str:
    return ", ".join(x for x in (g["name"], g.get("admin1"), g.get("country")) if x)


@tool(toolset="web", egress=True, keywords="weather temperature hot cold raining outside right now")
def get_current_weather(location: Place, unit: Unit = "celsius"):
    """Get the current weather for a place."""
    g = _geocode(location)
    cur = _forecast(g, temperature_unit=unit,
                    current="temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code")["current"]
    return {"location": _label(g), "temperature": cur["temperature_2m"], "feels_like": cur["apparent_temperature"],
            "unit": unit, "condition": _WMO.get(cur["weather_code"], "unknown"),
            "humidity": cur["relative_humidity_2m"], "wind_kph": cur["wind_speed_10m"]}


@tool(toolset="web", egress=True, keywords="weather forecast tomorrow week weekend rain umbrella")
def get_weather_forecast(location: Place, days: Annotated[int, Field(description="1-14", ge=1, le=14)] = 3,
                         unit: Unit = "celsius"):
    """Get the daily weather forecast for a place."""
    g = _geocode(location)
    d = _forecast(g, temperature_unit=unit, forecast_days=days,
                  daily="weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max")["daily"]
    return {"location": _label(g), "unit": unit, "days": [
        {"date": day, "condition": _WMO.get(code, "unknown"), "high": hi, "low": lo, "rain_chance": rain}
        for day, code, hi, lo, rain in zip(d["time"], d["weather_code"], d["temperature_2m_max"],
                                           d["temperature_2m_min"], d["precipitation_probability_max"], strict=True)]}


Currency = Annotated[str, Field(description="ISO 4217 code, e.g. 'USD'", pattern="^[A-Za-z]{3}$")]


@tool(toolset="web", egress=True, keywords="currency exchange rate money usd eur gbp dollars euros pounds yen $ € £ worth")
def convert_currency(amount: float, from_currency: Currency, to_currency: Currency):
    """Convert money between currencies at the latest European Central Bank rate."""
    a, b = from_currency.upper(), to_currency.upper()
    if a == b:
        return {"amount": amount, "from": a, "to": b, "result": amount, "rate": 1}
    data = _json("https://api.frankfurter.dev/v1/latest", base=a, symbols=b)
    if not data or b not in data.get("rates", {}):
        raise ToolError(f"no rate for {a} to {b}")
    rate = data["rates"][b]
    return {"amount": amount, "from": a, "to": b, "rate": rate, "result": round(amount * rate, 2), "date": data["date"]}


@tool(toolset="web", egress=True, keywords="define definition meaning of word dictionary mean")
def get_definition(word: Annotated[str, Field(pattern=r"^[A-Za-z' -]{1,50}$")]):
    """Look up the dictionary definition of an English word."""
    data = _json(f"https://api.dictionaryapi.dev/api/v2/entries/en/{word.strip().lower()}")
    if not data:
        raise ToolError(f"no definition found for '{word}'")
    return {"word": word, "meanings": [{"part_of_speech": m["partOfSpeech"],
                                        "definition": html.unescape(m["definitions"][0]["definition"])}
                                       for m in data[0]["meanings"][:4]]}
