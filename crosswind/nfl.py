"""NFL schedule from ESPN's public scoreboard, joined with weather."""
import datetime as dt
import time
import urllib.parse

from . import impact, weather
from .http import UpstreamError, cache, get_json
from .stadiums import AIRPORTS, CANOPY, DOME, OPEN, RETRACTABLE, STADIUMS

SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard"
REGULAR, POSTSEASON = 2, 3


class BadRequest(Exception):
    pass


def _scoreboard(**params):
    query = urllib.parse.urlencode(params)
    return cache.get(("scoreboard", query), 60, lambda: get_json(f"{SCOREBOARD}?{query}", "ESPN"))


def season():
    return _scoreboard()["season"]["year"]


def _weeks(board):
    weeks = []
    for part in board["leagues"][0].get("calendar", []):
        if not isinstance(part, dict) or int(part["value"]) not in (REGULAR, POSTSEASON):
            continue
        for entry in part.get("entries", []):
            if "pro bowl" not in entry["label"].lower():
                weeks.append({"type": int(part["value"]), "week": int(entry["value"]),
                              "label": entry["label"], "detail": entry.get("detail", "")})
    return weeks


def _geocode(city, country):
    """Coordinates for a venue missing from the stadium table."""
    query = urllib.parse.urlencode({"name": city, "count": 10})
    found = cache.get(
        ("geocode", city), 7 * 86400,
        lambda: get_json(f"https://geocoding-api.open-meteo.com/v1/search?{query}", "Open-Meteo"),
    ).get("results", [])
    names = {"USA": "United States", "England": "United Kingdom"}
    wanted = names.get(country, country)
    match = next((r for r in found if r.get("country") == wanted), None)
    return (match["latitude"], match["longitude"]) if match else None


def _place(venue):
    """(lat, lon, roof), with lat None if the location can't be worked out."""
    known = STADIUMS.get(str(venue.get("id")))
    if known:
        return known
    roof = DOME if venue.get("indoor") else OPEN
    address = venue.get("address", {})
    if roof == OPEN and address.get("city"):
        try:
            spot = _geocode(address["city"], address.get("country", "USA"))
        except UpstreamError:
            spot = None
        if spot:
            return (*spot, roof)
    return (None, None, roof)


def _team(competitor, state):
    team = competitor["team"]
    return {
        "id": int(team["id"]), "abbr": team.get("abbreviation", "TBD"),
        "name": team.get("displayName", "TBD"), "color": team.get("color"),
        "score": competitor.get("score") if state != "pre" else None,
    }


def _game(event):
    contest = event["competitions"][0]
    status = event["status"]["type"]
    sides = {c["homeAway"]: _team(c, status["state"]) for c in contest["competitors"]}
    venue = contest.get("venue", {})
    lat, lon, roof = _place(venue)
    address = venue.get("address", {})
    abroad = address.get("country") not in (None, "USA")
    region = address.get("country") if abroad else address.get("state")
    kickoff = int(dt.datetime.fromisoformat(event["date"]).timestamp())
    return {
        "id": event["id"], "kickoff": kickoff, "timeTbd": contest.get("timeValid") is False,
        "state": status["state"], "status": status.get("shortDetail", ""),
        "called": status.get("name") in ("STATUS_POSTPONED", "STATUS_CANCELED"),
        "home": sides["home"], "away": sides["away"], "neutral": bool(contest.get("neutralSite")),
        "venue": venue.get("fullName", "Venue to be announced"),
        "city": ", ".join(p for p in (address.get("city"), region) if p), "roof": roof,
        "airport": AIRPORTS.get(str(venue.get("id"))),
    }, lat, lon


def _pick_week(season_type, week):
    """(scoreboard for the chosen week, season, all weeks, chosen week, current week)"""
    current = _scoreboard()
    year = current["season"]["year"]
    weeks = _weeks(current)
    now = {"type": current["season"]["type"], "week": current["week"]["number"]}
    if season_type is None or week is None:
        chosen = now
    else:
        chosen = {"type": season_type, "week": week}
    known = {(w["type"], w["week"]) for w in weeks}
    if (chosen["type"], chosen["week"]) not in known:
        if chosen is not now:
            raise BadRequest("That week isn't on the schedule.")
        # Preseason, Pro Bowl week or the off-season: show the next real week.
        chosen = {"type": REGULAR, "week": 1}
        if now["type"] == POSTSEASON:
            chosen = {"type": weeks[-1]["type"], "week": weeks[-1]["week"]}
    board = current if chosen == now else _scoreboard(
        seasontype=chosen["type"], week=chosen["week"], dates=year)

    return board, year, weeks, chosen, now


def trends(season_type=None, week=None):
    """{game id: how its forecast has moved} for upcoming outdoor games.
    Separate from week_view because the feed behind it can be slow."""
    board, *_ = _pick_week(season_type, week)
    places = []
    for event in board.get("events", []):
        game, lat, lon = _game(event)
        if game["roof"] == OPEN and game["state"] == "pre" and lat is not None:
            places.append((game["id"], lat, lon, game["kickoff"], None))
    kickoffs = {p[0]: p[3] for p in places}
    now = int(time.time())
    return {game_id: impact.trend([(n, weather.summarize(b)) for n, b in runs], kickoffs[game_id], now)
            for game_id, runs in weather.history(places).items()}


def week_view(season_type=None, week=None):
    board, year, weeks, chosen, now = _pick_week(season_type, week)
    games, need_weather = [], []
    for event in board.get("events", []):
        game, lat, lon = _game(event)
        games.append(game)
        if game["roof"] == DOME:
            game["weather"] = {"status": "indoor"}
        elif lat is None:
            game["weather"] = {"status": "error"}
        else:
            need_weather.append((game["id"], lat, lon, game["kickoff"], game["airport"]))

    reports = weather.for_games(need_weather)
    for game in games:
        game["impact"] = {"level": 0, "levelIfOpen": 0, "outlook": "", "positions": impact.neutral()}
        if game["id"] not in reports:
            continue
        status, blocks = reports[game["id"]]
        game["weather"] = {"status": status}
        if blocks:
            summary = weather.summarize(blocks)
            game["weather"].update(hours=blocks, summary=summary)
            lead = None if game["state"] == "post" else max(0, game["kickoff"] - time.time()) / 86400
            game["impact"] = impact.assess(summary, game["roof"] in (RETRACTABLE, CANOPY), lead)

    games.sort(key=lambda g: (g["kickoff"], g["id"]))
    return {
        "season": year, "selected": chosen, "current": now, "weeks": weeks, "games": games,
        "updated": int(dt.datetime.now(dt.timezone.utc).timestamp()),
    }
