"""Phone or Discord alerts when a starter's weather rating gets worse.

This runs on the server so it works with the browser closed. What it needs is
saved in data/alerts.json, readable only by the account running the server.
That includes an ESPN sign-in only if the person asked for it to be kept.
"""
import json
import os
import re
import secrets
import tempfile
import threading
import time
import traceback
from pathlib import Path

from . import fantasy, nfl
from .http import UpstreamError, post_json

PATH = Path(__file__).resolve().parent.parent / "data" / "alerts.json"
INTERVAL = 15 * 60
MAX_SUBSCRIPTIONS = 50
MAX_LEAGUES = 30
LEVELS = ("No impact", "Slight", "Moderate", "High")

NTFY = "https://ntfy.sh/"
TOPIC = re.compile(r"[A-Za-z0-9_-]{8,64}")
WEBHOOK = re.compile(r"https://(?:discord|discordapp)\.com/api/webhooks/\d{5,30}/[A-Za-z0-9_-]{20,120}")

_lock = threading.RLock()


class AlertError(Exception):
    pass


# --- Storage ---------------------------------------------------------------

def _load():
    try:
        return json.loads(PATH.read_text())
    except FileNotFoundError:
        return {}


def _store(subscriptions):
    PATH.parent.mkdir(exist_ok=True)
    # Temporary files are created private, and replacing keeps that mode.
    with tempfile.NamedTemporaryFile("w", dir=PATH.parent, delete=False) as out:
        json.dump(subscriptions, out)
    os.replace(out.name, PATH)


def _find(subscriptions, key):
    if not isinstance(key, str) or key not in subscriptions:
        raise AlertError("Alerts aren't on for this browser.")
    return subscriptions[key]


# --- Settings --------------------------------------------------------------

def _clean_leagues(leagues):
    if not isinstance(leagues, list) or not leagues:
        raise AlertError("Add a fantasy league before turning on alerts.")
    if len(leagues) > MAX_LEAGUES:
        raise AlertError(f"Alerts can watch up to {MAX_LEAGUES} leagues.")
    clean = []
    for league in leagues:
        if not isinstance(league, dict) or league.get("kind") not in ("sleeper", "espn"):
            raise AlertError("One of the leagues isn't valid.")
        member = "userId" if league["kind"] == "sleeper" else "teamId"
        ids = [str(league.get(k, "")) for k in ("leagueId", member)]
        if not all(re.fullmatch(r"\d{1,24}", i) for i in ids):
            raise AlertError("One of the leagues isn't valid.")
        clean.append({"kind": league["kind"], "leagueId": ids[0], member: ids[1],
                      "name": str(league.get("name", ""))[:100]})
        if league["kind"] == "espn" and league.get("copy"):
            try:
                clean[-1]["copy"] = fantasy.trim_league(league["copy"])
            except fantasy.FantasyError as error:
                raise AlertError("One of the pasted leagues isn't valid. Paste it again.") from error
    return clean


def save(settings, auth):
    """Creates or updates a subscription and records today's ratings, so that
    only later changes send an alert."""
    channel, target = settings.get("channel"), str(settings.get("target", "")).strip()
    if channel == "ntfy":
        if not TOPIC.fullmatch(target):
            raise AlertError("An ntfy topic needs 8 to 64 letters, numbers, dashes or underscores.")
    elif channel == "discord":
        if not WEBHOOK.fullmatch(target):
            raise AlertError("That isn't a Discord webhook address.")
    else:
        raise AlertError("Choose where alerts should go.")
    level = settings.get("minLevel")
    if level not in (1, 2, 3):
        raise AlertError("Choose which ratings to alert on.")
    subscription = {
        "channel": channel, "target": target, "minLevel": level,
        "leagues": _clean_leagues(settings.get("leagues")),
        "espnAuth": auth if settings.get("keepEspn") is True else None,
        "revision": secrets.token_hex(8), "lastError": None,
    }
    entries, problems, _ = _ratings(subscription)
    subscription["seen"] = {e["key"]: e["level"] for e in entries}
    subscription["problems"] = problems
    subscription["checked"] = int(time.time())
    with _lock:
        subscriptions = _load()
        key = settings.get("id")
        if not isinstance(key, str) or key not in subscriptions:
            if len(subscriptions) >= MAX_SUBSCRIPTIONS:
                raise AlertError("This server already has as many alerts as it can watch.")
            key = secrets.token_urlsafe(24)
        subscriptions[key] = subscription
        _store(subscriptions)
    return {"id": key, **_describe(subscription)}


def _describe(s):
    return {"on": True, "channel": s["channel"], "target": s["target"], "minLevel": s["minLevel"],
            "keepEspn": bool(s["espnAuth"]), "teams": len(s["leagues"]) - len(s["problems"]),
            "problems": s["problems"], "checked": s["checked"], "lastError": s["lastError"]}


def status(key):
    with _lock:
        subscription = _load().get(key) if isinstance(key, str) else None
    return _describe(subscription) if subscription else {"on": False}


def remove(key):
    with _lock:
        subscriptions = _load()
        if isinstance(key, str) and subscriptions.pop(key, None):
            _store(subscriptions)
    return {"on": False}


def forget_espn(key):
    """Drops a kept ESPN sign-in when the person removes it from the site."""
    with _lock:
        subscriptions = _load()
        if isinstance(key, str) and key in subscriptions and subscriptions[key]["espnAuth"]:
            subscriptions[key].update(espnAuth=None, revision=secrets.token_hex(8))
            _store(subscriptions)


def send_test(key):
    with _lock:
        subscription = _find(_load(), key)
    _send(subscription, "Crosswind test", "Alerts are working. You'll hear from us if a starter's weather gets worse.")
    return {}


# --- Checking --------------------------------------------------------------

def _ratings(subscription):
    """Every starter whose game hasn't kicked off, with their current rating.
    Returns (entries, names of unreadable leagues, ids of this week's games)."""
    view = nfl.week_view()
    if view["selected"]["type"] != nfl.REGULAR:
        return [], [], set()  # fantasy lineups follow the regular season
    week = view["selected"]["week"]
    games = {}
    for game in view["games"]:
        if game["state"] == "pre" and not game["called"] and game["weather"]["status"] in ("ok", "indoor"):
            games[game["home"]["id"]] = games[game["away"]["id"]] = game
    entries, problems = [], []
    for league in subscription["leagues"]:
        try:
            if league["kind"] == "sleeper":
                roster = fantasy.sleeper_roster(league["leagueId"], league["userId"], week, opponent=False)
            elif league.get("copy"):
                roster = fantasy.pasted_roster(league["copy"], league["teamId"], view["season"], week, opponent=False)
            else:
                roster = fantasy.espn_roster(league["leagueId"], league["teamId"], view["season"], week,
                                             subscription["espnAuth"], opponent=False)
        except (fantasy.FantasyError, UpstreamError):
            problems.append(league["name"] or f"League {league['leagueId']}")
            continue
        for player in roster["players"]:
            game = games.get(player["teamId"])
            if player["starter"] and game:
                impact = game["impact"]["positions"].get(player["pos"])
                entries.append({
                    "key": f"{game['id']}:{player['pos']}:{player['name']}", "player": player, "game": game,
                    "level": impact["level"] if impact else 0, "reasons": impact["reasons"] if impact else [],
                    "drop": impact["drop"] if impact else 0, "range": impact.get("range") if impact else None,
                })
    return entries, problems, {g["id"] for g in view["games"]}


def _message(changes):
    lines = []
    for entry, before in changes:
        player, game = entry["player"], entry["game"]
        home = game["home"]["id"] == player["teamId"]
        opponent = f"vs {game['away']['abbr']}" if home else f"at {game['home']['abbr']}"
        kickoff = time.strftime("%a %I:%M %p", time.localtime(game["kickoff"])).replace(" 0", " ")
        was = f" (was {LEVELS[before].lower()})" if before is not None else ""
        likely = f" (likely {entry['range'][0]} to {entry['range'][1]}%)" if entry.get("range") else ""
        lines.append(f"{player['name']}, {player['nfl']} {opponent}, {kickoff}: "
                     f"{LEVELS[entry['level']]}{was}, about {entry['drop']}% fewer points than usual{likely}. "
                     f"{'; '.join(entry['reasons'])}")
    title = f"Weather alert: {changes[0][0]['player']['name']}"
    if len(changes) > 1:
        title = f"Weather alert: {len(changes)} starters"
    return title, "\n\n".join(lines)


def _send(subscription, title, body):
    if subscription["channel"] == "ntfy":
        post_json(NTFY, "ntfy", {"topic": subscription["target"], "title": title,
                                 "message": body[:3500], "tags": ["football"]})
    else:
        post_json(subscription["target"], "Discord", {
            "content": f"**{title}**\n{body}"[:1900], "allowed_mentions": {"parse": []}})


def check(key, subscription):
    """Compares ratings with the worst already reported and sends any that
    rose. Using the worst stops a wobbling forecast from alerting repeatedly."""
    entries, problems, game_ids = _ratings(subscription)
    seen = {k: v for k, v in subscription["seen"].items() if k.split(":")[0] in game_ids}
    changes, error = [], None
    for entry in {e["key"]: e for e in entries}.values():  # one mention per player
        before = seen.get(entry["key"])
        if entry["level"] > (before or 0) and entry["level"] >= subscription["minLevel"]:
            changes.append((entry, before))
    if changes:
        changes.sort(key=lambda c: -c[0]["level"])
        try:
            _send(subscription, *_message(changes))
        except UpstreamError as failure:
            error = str(failure)
    failed = {entry["key"] for entry, _ in changes} if error else set()
    for entry in entries:
        if entry["key"] not in failed:  # a failed send is tried again next time
            seen[entry["key"]] = max(entry["level"], seen.get(entry["key"], 0))
    with _lock:
        subscriptions = _load()
        current = subscriptions.get(key)
        if current and current["revision"] == subscription["revision"]:
            current.update(seen=seen, problems=problems, lastError=error, checked=int(time.time()))
            _store(subscriptions)
    return len(changes)


def check_all():
    with _lock:
        subscriptions = _load()
    for key, subscription in subscriptions.items():
        try:
            check(key, subscription)
        except UpstreamError:
            pass  # a feed is down; the next round will catch up
        except Exception:
            traceback.print_exc()


def watch():
    while True:
        try:
            check_all()
        except Exception:
            traceback.print_exc()
        time.sleep(INTERVAL)


def start():
    threading.Thread(target=watch, daemon=True, name="alerts").start()
