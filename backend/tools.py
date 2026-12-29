"""
Tools the assistant can call. Hardened against SSRF, XXE, DoS, injection, and unsafe browser launches.
"""

import ast
import ipaddress
import math
import operator
import random
import re
import socket
import threading
import time
import webbrowser
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

import requests

import config
from security import sanitize_text

HTTP_TIMEOUT = 8
MAX_HTTP_BYTES = 2 * 1024 * 1024  # 2 MB cap on upstream responses
MAX_TIMERS = 10
MAX_EXPR_LEN = 200
MAX_AST_NODES = 50
MAX_ABS_VALUE = 1e18
HEADERS = {"User-Agent": "NovaVoiceAssistant/2.0"}
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
UNSAFE_XML_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


@dataclass
class ToolContext:
    memory: object
    notify: Callable[[str], None]        # speak/print an alert (used by timers)
    set_persona: Callable[[str], str]    # switch voice + personality
    timers: dict = field(default_factory=dict)


REGISTRY = {}


def _str(desc):
    return {"type": "string", "description": desc}


def _num(desc):
    return {"type": "number", "description": desc}


def _enum(desc, *values):
    return {"type": "string", "enum": list(values), "description": desc}


def tool(description, props=None, required=()):
    def deco(fn):
        REGISTRY[fn.__name__] = {
            "fn": fn,
            "schema": {
                "name": fn.__name__,
                "description": description,
                "input_schema": {"type": "object", "properties": props or {}, "required": list(required)},
            },
        }
        return fn
    return deco


def schemas():
    return [t["schema"] for t in REGISTRY.values()]


def run_tool(name, args, ctx):
    entry = REGISTRY.get(name)
    if not entry:
        return f"Unknown tool: {sanitize_text(str(name), 60, allow_newlines=False)}"
    if not isinstance(args, dict):
        return "Tool error: arguments must be an object."
    allowed_keys = set(entry["schema"]["input_schema"]["properties"].keys())
    unexpected = set(args.keys()) - allowed_keys
    if unexpected:
        return "Tool error: unexpected argument(s)."
    try:
        return str(entry["fn"](ctx, **args))
    except ValueError as e:
        return f"Tool error: {sanitize_text(str(e), 200, allow_newlines=False)}"
    except Exception:
        return "Tool error: unable to complete the request."


def _is_public_hostname(hostname: str) -> bool:
    if not hostname:
        return False
    lower = hostname.lower().rstrip(".")
    if lower in ("localhost", "localhost.localdomain") or lower.endswith(".local"):
        return False
    try:
        addr = ipaddress.ip_address(lower)
        return not (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_reserved)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(lower, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False
    if not infos:
        return False
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
            if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_reserved:
                return False
        except ValueError:
            return False
    return True


def _validate_safe_external_url(url: str) -> str:
    clean = sanitize_text(url, 500, allow_newlines=False)
    if not clean or any(c.isspace() for c in clean):
        raise ValueError("Invalid URL.")
    if not re.match(r"^https?://", clean, re.IGNORECASE):
        if "://" in clean:
            raise ValueError("Only http and https URLs are allowed.")
        clean = "https://" + clean
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Invalid URL.")
    if parsed.username or parsed.password:
        raise ValueError("Embedded credentials in URLs are not allowed.")
    if not _is_public_hostname(parsed.hostname):
        raise ValueError("Local or private network URLs are not allowed.")
    return clean


def _get(url, **params):
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Only HTTPS upstream requests are allowed.")
    with requests.get(
        url,
        params=params or None,
        timeout=HTTP_TIMEOUT,
        headers=HEADERS,
        stream=True,
        allow_redirects=False,
    ) as r:
        r.raise_for_status()
        chunks = []
        total = 0
        for chunk in r.iter_content(chunk_size=16384):
            total += len(chunk)
            if total > MAX_HTTP_BYTES:
                raise ValueError("Upstream response exceeded maximum allowed size.")
            chunks.append(chunk)
        r._content = b"".join(chunks)
        return r


# ------------------------------------------------------------------ time & weather
@tool("Get the current date and time, optionally in an IANA timezone such as 'America/New_York'.",
      {"timezone": _str("IANA timezone name. Omit for local time.")})
def get_datetime(ctx, timezone=None):
    if timezone:
        tz_name = sanitize_text(timezone, 64, allow_newlines=False)
        try:
            now = datetime.now(ZoneInfo(tz_name))
        except Exception:
            raise ValueError("Unknown timezone name.")
    else:
        now = datetime.now().astimezone()
    return now.strftime("%A, %d %B %Y, %I:%M %p %Z")


WMO = {0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy",
       51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain",
       65: "heavy rain", 71: "light snow", 73: "snow", 75: "heavy snow", 80: "rain showers",
       81: "rain showers", 82: "violent rain showers", 95: "thunderstorm", 96: "thunderstorm with hail",
       99: "thunderstorm with hail"}


@tool("Get current weather and a 3-day forecast for a city. Defaults to the user's home city.",
      {"city": _str("City name. Omit to use the home city.")})
def get_weather(ctx, city=None):
    city = sanitize_text(city or config.HOME_CITY, 80, allow_newlines=False) or config.HOME_CITY
    geo = _get("https://geocoding-api.open-meteo.com/v1/search", name=city, count=1).json()
    if not geo.get("results"):
        return f"I couldn't find a place called {city}."
    g = geo["results"][0]
    w = _get(
        "https://api.open-meteo.com/v1/forecast",
        latitude=g["latitude"], longitude=g["longitude"], timezone="auto", forecast_days=3,
        current="temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
        daily="temperature_2m_max,temperature_2m_min,precipitation_probability_max",
    ).json()
    c, d = w["current"], w["daily"]
    out = (f"{g['name']}: {WMO.get(c['weather_code'], 'unknown conditions')}, {c['temperature_2m']} C "
           f"(feels like {c['apparent_temperature']}), humidity {c['relative_humidity_2m']}%, "
           f"wind {c['wind_speed_10m']} km/h. ")
    for i, label in enumerate(["Today", "Tomorrow", "Day after"]):
        out += (f"{label}: {d['temperature_2m_min'][i]} to {d['temperature_2m_max'][i]} C, "
                f"{d['precipitation_probability_max'][i]}% chance of rain. ")
    return out


# ------------------------------------------------------------------ knowledge
@tool("Search the web for current information, facts, or recent events.",
      {"query": _str("Search query")}, ["query"])
def web_search(ctx, query):
    return "Web search isn't available on this computer."


@tool("Get a short encyclopedia summary of a person, place, concept or event from Wikipedia.",
      {"topic": _str("What to look up")}, ["topic"])
def wikipedia(ctx, topic):
    clean = sanitize_text(topic, 120, allow_newlines=False)
    if not clean:
        raise ValueError("Search topic cannot be empty.")
    hits = _get("https://en.wikipedia.org/w/api.php", action="opensearch", search=clean,
                limit=1, format="json").json()
    if not hits or len(hits) < 2 or not hits[1]:
        return "No Wikipedia article found."
    title = hits[1][0].replace(" ", "_")
    data = _get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote(title, safe='')}").json()
    return data.get("extract", "No summary available.")[:900]


@tool("Get the top news headlines (India edition), optionally about a topic.",
      {"topic": _str("Optional topic, e.g. 'cricket' or 'technology'")})
def get_news(ctx, topic=None):
    params = {"hl": "en-IN", "gl": "IN", "ceid": "IN:en"}
    url = "https://news.google.com/rss"
    if topic:
        clean_topic = sanitize_text(topic, 100, allow_newlines=False)
        if clean_topic:
            url, params["q"] = "https://news.google.com/rss/search", clean_topic
    content = _get(url, **params).content
    if UNSAFE_XML_RE.search(content):
        raise ValueError("Refused unsafe XML payload.")
    root = ET.fromstring(content)
    titles = [i.findtext("title") for i in root.iter("item") if i.findtext("title")][:5]
    return "\n".join(sanitize_text(t, 200, allow_newlines=False) for t in titles) or "No headlines found."


@tool("Look up the dictionary definition of an English word.",
      {"word": _str("The word")}, ["word"])
def define_word(ctx, word):
    clean = sanitize_text(word, 60, allow_newlines=False)
    if not clean or not re.fullmatch(r"[A-Za-z'-]{1,60}", clean):
        raise ValueError("Please provide a valid English word.")
    try:
        r = _get(f"https://api.dictionaryapi.dev/api/v2/entries/en/{quote(clean, safe='')}")
    except requests.HTTPError:
        return f"No definition found for {clean}."
    data = r.json()
    if not isinstance(data, list) or not data:
        return f"No definition found for {clean}."
    m = data[0]["meanings"][0]
    return f"{clean} ({m['partOfSpeech']}): {m['definitions'][0]['definition']}"


# ------------------------------------------------------------------ math & money
_BIN_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
            ast.Pow: operator.pow, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv}
_UNARY_OPS = {ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan, "log": math.log,
          "log10": math.log10, "abs": abs, "round": round}
_CONSTS = {"pi": math.pi, "e": math.e}


def _check_num(val):
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        raise ValueError("unsupported value")
    if math.isnan(val) or math.isinf(val) or abs(val) > MAX_ABS_VALUE:
        raise ValueError("value out of safe range")
    return val


def _eval(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return _check_num(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(right) > 100 or abs(left) > 1e6:
                raise ValueError("exponent or base too large")
        result = _BIN_OPS[type(node.op)](left, right)
        return _check_num(result)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _check_num(_UNARY_OPS[type(node.op)](_eval(node.operand)))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
        if node.keywords or len(node.args) > 2:
            raise ValueError("unsupported function call")
        eval_args = [_eval(a) for a in node.args]
        if node.func.id == "round" and len(eval_args) == 2:
            ndigits = int(eval_args[1])
            if ndigits < -10 or ndigits > 10:
                raise ValueError("round precision out of range")
            eval_args[1] = ndigits
        return _check_num(_FUNCS[node.func.id](*eval_args))
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    raise ValueError("unsupported expression")


@tool("Evaluate a math expression exactly. Supports + - * / ** % sqrt sin cos tan log log10 pi e.",
      {"expression": _str("e.g. '(12.5 * 8) / 3' or 'sqrt(144)'")}, ["expression"])
def calculate(ctx, expression):
    expr = sanitize_text(expression, MAX_EXPR_LEN, allow_newlines=False)
    if not expr:
        raise ValueError("Expression cannot be empty.")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        raise ValueError("unsupported expression")
    if sum(1 for _ in ast.walk(tree)) > MAX_AST_NODES:
        raise ValueError("expression too complex")
    return str(round(_eval(tree.body), 8))


@tool("Convert an amount between currencies using live exchange rates.",
      {"amount": _num("Amount to convert"), "from_currency": _str("3-letter code, e.g. USD"),
       "to_currency": _str("3-letter code, e.g. INR")}, ["amount", "from_currency", "to_currency"])
def convert_currency(ctx, amount, from_currency, to_currency):
    amt = float(amount)
    if math.isnan(amt) or math.isinf(amt) or amt < 0 or amt > 1e12:
        raise ValueError("Amount out of valid range.")
    src = sanitize_text(from_currency, 3, allow_newlines=False).upper()
    dst = sanitize_text(to_currency, 3, allow_newlines=False).upper()
    if not CURRENCY_RE.fullmatch(src) or not CURRENCY_RE.fullmatch(dst):
        raise ValueError("Currency codes must be 3-letter ISO codes.")
    rate = _get("https://api.frankfurter.dev/v1/latest", base=src, symbols=dst).json()["rates"][dst]
    return f"{amt} {src} is about {amt * rate:,.2f} {dst} (rate {rate})."


@tool("Roll dice or flip a coin (a coin is a 2-sided die).",
      {"sides": _num("Number of sides, default 6"), "count": _num("How many dice, default 1")})
def roll_dice(ctx, sides=6, count=1):
    s = int(sides)
    c = int(count)
    if s < 1 or s > 1000:
        raise ValueError("Sides must be between 1 and 1000.")
    if c < 1 or c > 20:
        raise ValueError("Count must be between 1 and 20.")
    rolls = [random.randint(1, s) for _ in range(c)]
    return f"Rolled {rolls}" + (f" (total {sum(rolls)})" if len(rolls) > 1 else "")


# ------------------------------------------------------------------ productivity
@tool("Set a countdown timer. The assistant will speak when it finishes.",
      {"seconds": _num("Duration in seconds"), "label": _str("What the timer is for")}, ["seconds"])
def set_timer(ctx, seconds, label="timer"):
    secs = float(seconds)
    if math.isnan(secs) or math.isinf(secs) or secs < 1 or secs > 86400:
        raise ValueError("Timer duration must be between 1 and 86400 seconds.")
    if len(ctx.timers) >= MAX_TIMERS:
        raise ValueError("Too many active timers. Cancel existing timers first.")
    clean_label = sanitize_text(label or "timer", 80, allow_newlines=False) or "timer"
    tid = f"{clean_label}-{len(ctx.timers) + 1}-{int(time.time() * 1000) % 10000}"

    def fire():
        ctx.timers.pop(tid, None)
        ctx.notify(f"Your {clean_label} is done!")

    t = threading.Timer(secs, fire)
    t.daemon = True
    t.start()
    ctx.timers[tid] = (t, time.time() + secs, clean_label)
    return f"Timer '{clean_label}' set for {int(secs)} seconds."


@tool("List active timers or cancel them all.",
      {"action": _enum("What to do", "list", "cancel_all")}, ["action"])
def manage_timers(ctx, action):
    if action == "cancel_all":
        n = len(ctx.timers)
        for t, _, _ in list(ctx.timers.values()):
            t.cancel()
        ctx.timers.clear()
        return f"Cancelled {n} timer(s)."
    if action != "list":
        raise ValueError("Invalid timer action.")
    if not ctx.timers:
        return "No active timers."
    return "; ".join(f"{label}: {max(0, int(end - time.time()))} seconds left"
                     for _, end, label in list(ctx.timers.values()))


@tool("Add, read, or clear the user's quick notes.",
      {"action": _enum("What to do", "add", "list", "clear"), "text": _str("Note text (for add)")}, ["action"])
def notes(ctx, action, text=""):
    if action == "add":
        clean = sanitize_text(text, 1000, allow_newlines=True)
        if not clean:
            raise ValueError("Note text cannot be empty.")
        ctx.memory.add_note(clean)
        return "Note saved."
    if action == "clear":
        ctx.memory.clear_notes()
        return "Notes cleared."
    if action != "list":
        raise ValueError("Invalid notes action.")
    items = ctx.memory.notes()
    return "\n".join(f"- {n['text']} ({n['time']})" for n in items) or "You have no notes."


@tool("Manage the user's to-do list.",
      {"action": _enum("What to do", "add", "list", "done", "clear_done"),
       "item": _str("Task text (for add) or keyword of the task to complete (for done)")}, ["action"])
def manage_todos(ctx, action, item=""):
    m = ctx.memory
    if action == "add":
        clean = sanitize_text(item, 500, allow_newlines=False)
        if not clean:
            raise ValueError("Task text cannot be empty.")
        m.todo_add(clean)
        return f"Added: {clean}"
    if action == "done":
        clean = sanitize_text(item, 100, allow_newlines=False)
        hit = m.todo_done(clean)
        return f"Marked done: {hit}" if hit else "I couldn't find a matching task."
    if action == "clear_done":
        m.todo_clear_done()
        return "Cleared completed tasks."
    if action != "list":
        raise ValueError("Invalid to-do action.")
    items = m.todos()
    return "; ".join(t["text"] for t in items) or "Your to-do list is empty."


@tool("Save a lasting fact or preference about the user (name, likes, routines) for future conversations. "
      "Use when they ask you to remember something or share a stable personal detail.",
      {"fact": _str("The fact, written in third person, e.g. 'Prefers tea over coffee'")}, ["fact"])
def remember_fact(ctx, fact):
    clean = sanitize_text(fact, 500, allow_newlines=False)
    if not clean:
        raise ValueError("Fact cannot be empty.")
    ctx.memory.remember(clean)
    return "Saved."


@tool("Forget remembered facts that contain a keyword.",
      {"keyword": _str("Keyword to match")}, ["keyword"])
def forget_fact(ctx, keyword):
    clean = sanitize_text(keyword, 100, allow_newlines=False)
    if not clean:
        raise ValueError("Keyword cannot be empty.")
    return f"Forgot {ctx.memory.forget(clean)} fact(s)."


# ------------------------------------------------------------------ browser & assistant control
SITES = {
    "google": "https://www.google.com/search?q=",
    "youtube": "https://www.youtube.com/results?search_query=",
    "maps": "https://www.google.com/maps/search/",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search=",
    "github": "https://github.com/search?q=",
}


@tool("Open a website in the user's browser (only when ENABLE_BROWSER_TOOLS=true).",
      {"url": _str("Website address")}, ["url"])
def open_website(ctx, url):
    if not config.ENABLE_BROWSER_TOOLS:
        return "Opening websites on the server is disabled for security."
    safe_url = _validate_safe_external_url(url)
    webbrowser.open(safe_url)
    return f"Opened {safe_url}"


@tool("Open a search on Google, YouTube, Maps, Wikipedia or GitHub in the browser (only when ENABLE_BROWSER_TOOLS=true).",
      {"site": _enum("Where to search", *SITES), "query": _str("What to search for")}, ["site", "query"])
def search_in_browser(ctx, site, query):
    if not config.ENABLE_BROWSER_TOOLS:
        return "Opening browser searches on the server is disabled for security."
    if site not in SITES:
        raise ValueError("Unsupported site.")
    clean_query = sanitize_text(query, 200, allow_newlines=False)
    if not clean_query:
        raise ValueError("Query cannot be empty.")
    webbrowser.open(SITES[site] + quote(clean_query, safe=""))
    return f"Opened {site} results for {clean_query}."


@tool("Switch the assistant's voice and personality. Options: " + ", ".join(config.PERSONAS) + ".",
      {"name": _enum("Persona", *config.PERSONAS)}, ["name"])
def set_persona(ctx, name):
    return ctx.set_persona(name)


@tool("Give a morning briefing: date/time, weather, top headlines and the user's open to-dos.")
def daily_briefing(ctx):
    parts = []
    for label, fn in [("Now", get_datetime), ("Weather", get_weather), ("Headlines", get_news),
                      ("To-dos", lambda c: manage_todos(c, "list"))]:
        try:
            parts.append(f"{label}: {fn(ctx)}")
        except Exception:
            parts.append(f"{label}: unavailable")
    return "\n".join(parts)
