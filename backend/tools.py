"""
Tools the assistant can call. To add a new one, write a function with the @tool decorator:
it is automatically exposed to the LLM. Most tools use free APIs that need no keys.
"""

import ast
import math
import operator
import random
import re
import threading
import time
import webbrowser
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

import config

HTTP_TIMEOUT = 8
HEADERS = {"User-Agent": "NovaVoiceAssistant/1.0"}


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
        return f"Unknown tool: {name}"
    try:
        return str(entry["fn"](ctx, **args))
    except Exception as e:
        return f"Tool error: {e}"


def _get(url, **params):
    r = requests.get(url, params=params or None, timeout=HTTP_TIMEOUT, headers=HEADERS)
    r.raise_for_status()
    return r


# ------------------------------------------------------------------ time & weather
@tool("Get the current date and time, optionally in an IANA timezone such as 'America/New_York'.",
      {"timezone": _str("IANA timezone name. Omit for local time.")})
def get_datetime(ctx, timezone=None):
    now = datetime.now(ZoneInfo(timezone)) if timezone else datetime.now().astimezone()
    return now.strftime("%A, %d %B %Y, %I:%M %p %Z")


WMO = {0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy",
       51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain",
       65: "heavy rain", 71: "light snow", 73: "snow", 75: "heavy snow", 80: "rain showers",
       81: "rain showers", 82: "violent rain showers", 95: "thunderstorm", 96: "thunderstorm with hail",
       99: "thunderstorm with hail"}


@tool("Get current weather and a 3-day forecast for a city. Defaults to the user's home city.",
      {"city": _str("City name. Omit to use the home city.")})
def get_weather(ctx, city=None):
    city = city or config.HOME_CITY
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
    try:
        from ddgs import DDGS
    except Exception:
        return "Web search isn't available on this computer."
    results = DDGS().text(query, max_results=4)
    if not results:
        return "No results found."
    return "\n".join(f"{r['title']}: {r['body']}" for r in results)


@tool("Get a short encyclopedia summary of a person, place, concept or event from Wikipedia.",
      {"topic": _str("What to look up")}, ["topic"])
def wikipedia(ctx, topic):
    hits = _get("https://en.wikipedia.org/w/api.php", action="opensearch", search=topic,
                limit=1, format="json").json()
    if not hits[1]:
        return "No Wikipedia article found."
    title = hits[1][0].replace(" ", "_")
    data = _get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote(title)}").json()
    return data.get("extract", "No summary available.")[:900]


@tool("Get the top news headlines (India edition), optionally about a topic.",
      {"topic": _str("Optional topic, e.g. 'cricket' or 'technology'")})
def get_news(ctx, topic=None):
    params = {"hl": "en-IN", "gl": "IN", "ceid": "IN:en"}
    url = "https://news.google.com/rss"
    if topic:
        url, params["q"] = "https://news.google.com/rss/search", topic
    root = ET.fromstring(_get(url, **params).content)
    titles = [i.findtext("title") for i in root.iter("item")][:5]
    return "\n".join(titles) or "No headlines found."


@tool("Look up the dictionary definition of an English word.",
      {"word": _str("The word")}, ["word"])
def define_word(ctx, word):
    r = requests.get(f"https://api.dictionaryapi.dev/api/v2/entries/en/{quote(word)}",
                     timeout=HTTP_TIMEOUT, headers=HEADERS)
    if r.status_code != 200:
        return f"No definition found for {word}."
    m = r.json()[0]["meanings"][0]
    return f"{word} ({m['partOfSpeech']}): {m['definitions'][0]['definition']}"


# ------------------------------------------------------------------ math & money
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv, ast.USub: operator.neg}
_FUNCS = {"sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan, "log": math.log,
          "log10": math.log10, "abs": abs, "round": round}
_CONSTS = {"pi": math.pi, "e": math.e}


def _eval(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("exponent too large")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
        return _FUNCS[node.func.id](*[_eval(a) for a in node.args])
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    raise ValueError("unsupported expression")


@tool("Evaluate a math expression exactly. Supports + - * / ** % sqrt sin cos tan log log10 pi e.",
      {"expression": _str("e.g. '(12.5 * 8) / 3' or 'sqrt(144)'")}, ["expression"])
def calculate(ctx, expression):
    return str(round(_eval(ast.parse(expression, mode="eval").body), 8))


@tool("Convert an amount between currencies using live exchange rates.",
      {"amount": _num("Amount to convert"), "from_currency": _str("3-letter code, e.g. USD"),
       "to_currency": _str("3-letter code, e.g. INR")}, ["amount", "from_currency", "to_currency"])
def convert_currency(ctx, amount, from_currency, to_currency):
    src, dst = from_currency.upper(), to_currency.upper()
    rate = _get("https://api.frankfurter.dev/v1/latest", base=src, symbols=dst).json()["rates"][dst]
    return f"{amount} {src} is about {amount * rate:,.2f} {dst} (rate {rate})."


@tool("Roll dice or flip a coin (a coin is a 2-sided die).",
      {"sides": _num("Number of sides, default 6"), "count": _num("How many dice, default 1")})
def roll_dice(ctx, sides=6, count=1):
    rolls = [random.randint(1, int(sides)) for _ in range(min(int(count), 20))]
    return f"Rolled {rolls}" + (f" (total {sum(rolls)})" if len(rolls) > 1 else "")


# ------------------------------------------------------------------ productivity
@tool("Set a countdown timer. The assistant will speak when it finishes.",
      {"seconds": _num("Duration in seconds"), "label": _str("What the timer is for")}, ["seconds"])
def set_timer(ctx, seconds, label="timer"):
    seconds = float(seconds)
    tid = f"{label}-{len(ctx.timers) + 1}"

    def fire():
        ctx.timers.pop(tid, None)
        ctx.notify(f"Your {label} is done!")

    t = threading.Timer(seconds, fire)
    t.daemon = True
    t.start()
    ctx.timers[tid] = (t, time.time() + seconds, label)
    return f"Timer '{label}' set for {int(seconds)} seconds."


@tool("List active timers or cancel them all.",
      {"action": _enum("What to do", "list", "cancel_all")}, ["action"])
def manage_timers(ctx, action):
    if action == "cancel_all":
        n = len(ctx.timers)
        for t, _, _ in ctx.timers.values():
            t.cancel()
        ctx.timers.clear()
        return f"Cancelled {n} timer(s)."
    if not ctx.timers:
        return "No active timers."
    return "; ".join(f"{label}: {max(0, int(end - time.time()))} seconds left"
                     for _, end, label in ctx.timers.values())


@tool("Add, read, or clear the user's quick notes.",
      {"action": _enum("What to do", "add", "list", "clear"), "text": _str("Note text (for add)")}, ["action"])
def notes(ctx, action, text=""):
    if action == "add":
        ctx.memory.add_note(text)
        return "Note saved."
    if action == "clear":
        ctx.memory.clear_notes()
        return "Notes cleared."
    items = ctx.memory.notes()
    return "\n".join(f"- {n['text']} ({n['time']})" for n in items) or "You have no notes."


@tool("Manage the user's to-do list.",
      {"action": _enum("What to do", "add", "list", "done", "clear_done"),
       "item": _str("Task text (for add) or keyword of the task to complete (for done)")}, ["action"])
def manage_todos(ctx, action, item=""):
    m = ctx.memory
    if action == "add":
        m.todo_add(item)
        return f"Added: {item}"
    if action == "done":
        hit = m.todo_done(item)
        return f"Marked done: {hit}" if hit else "I couldn't find a matching task."
    if action == "clear_done":
        m.todo_clear_done()
        return "Cleared completed tasks."
    items = m.todos()
    return "; ".join(t["text"] for t in items) or "Your to-do list is empty."


@tool("Save a lasting fact or preference about the user (name, likes, routines) for future conversations. "
      "Use when they ask you to remember something or share a stable personal detail.",
      {"fact": _str("The fact, written in third person, e.g. 'Prefers tea over coffee'")}, ["fact"])
def remember_fact(ctx, fact):
    ctx.memory.remember(fact)
    return "Saved."


@tool("Forget remembered facts that contain a keyword.",
      {"keyword": _str("Keyword to match")}, ["keyword"])
def forget_fact(ctx, keyword):
    return f"Forgot {ctx.memory.forget(keyword)} fact(s)."


# ------------------------------------------------------------------ browser & assistant control
SITES = {
    "google": "https://www.google.com/search?q=",
    "youtube": "https://www.youtube.com/results?search_query=",
    "maps": "https://www.google.com/maps/search/",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search=",
    "github": "https://github.com/search?q=",
}


@tool("Open a website in the user's browser.", {"url": _str("Website address")}, ["url"])
def open_website(ctx, url):
    if not re.match(r"https?://", url):
        url = "https://" + url
    webbrowser.open(url)
    return f"Opened {url}"


@tool("Open a search on Google, YouTube, Maps, Wikipedia or GitHub in the browser. "
      "Use for 'play X on YouTube' or 'show me X on maps'.",
      {"site": _enum("Where to search", *SITES), "query": _str("What to search for")}, ["site", "query"])
def search_in_browser(ctx, site, query):
    webbrowser.open(SITES[site] + quote(query))
    return f"Opened {site} results for {query}."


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
        except Exception as e:
            parts.append(f"{label}: unavailable ({e})")
    return "\n".join(parts)
