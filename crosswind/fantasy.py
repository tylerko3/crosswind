"""Read-only Sleeper and ESPN fantasy connectors.

Both return the same shape: a team name plus players as
{id, name, pos, teamId, nfl, slot, starter, injury, proj, points}, and the
week's opponent likewise. teamId is ESPN's NFL team id, which is what schedule
games are keyed by. proj is the service's own projection for the league's
scoring; it is not adjusted for weather here.
"""
import json
import os
import re
import tempfile
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .http import UpstreamError, cache, get_json

# Vercel only allows writing to the temporary folder.
CACHE_DIR = (Path(tempfile.gettempdir()) / "crosswind" if os.environ.get("VERCEL")
             else Path(__file__).resolve().parent.parent / ".cache")

TEAM_IDS = {
    "ATL": 1, "BUF": 2, "CHI": 3, "CIN": 4, "CLE": 5, "DAL": 6, "DEN": 7, "DET": 8, "GB": 9,
    "TEN": 10, "IND": 11, "KC": 12, "LV": 13, "LAR": 14, "MIA": 15, "MIN": 16, "NE": 17,
    "NO": 18, "NYG": 19, "NYJ": 20, "PHI": 21, "ARI": 22, "PIT": 23, "LAC": 24, "SF": 25,
    "SEA": 26, "TB": 27, "WSH": 28, "CAR": 29, "JAX": 30, "BAL": 33, "HOU": 34,
}
TEAM_ABBRS = {number: abbr for abbr, number in TEAM_IDS.items()}
ALIASES = {"WAS": "WSH", "OAK": "LV", "JAC": "JAX", "LA": "LAR"}

INJURIES = {
    "QUESTIONABLE": "Questionable", "DOUBTFUL": "Doubtful", "OUT": "Out", "IR": "IR",
    "INJURY_RESERVE": "IR", "PUP": "PUP", "SUS": "Suspended", "SUSPENSION": "Suspended",
    "DAY_TO_DAY": "Day to day",
}


class FantasyError(Exception):
    """Something the user can act on. The message is shown as is."""

    def __init__(self, message, status=404, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


def _injury(value):
    return INJURIES.get(str(value or "").upper())


# --- Sleeper ---------------------------------------------------------------

SLEEPER = "https://api.sleeper.app/v1"
SLEEPER_SLOTS = {"SUPER_FLEX": "SFLX", "REC_FLEX": "FLEX", "WRRB_FLEX": "FLEX", "DEF": "D/ST"}
_players_lock = threading.Lock()
_players = {"time": 0, "data": None}


def _sleeper(path):
    return get_json(f"{SLEEPER}/{path}", "Sleeper")


def _slim_player(p):
    position = p.get("position") or (p.get("fantasy_positions") or [None])[0]
    return {
        "name": p.get("full_name") or f"{p.get('first_name', '')} {p.get('last_name', '')}".strip(),
        "pos": "DST" if position == "DEF" else position,
        "team": p.get("team"), "injury": _injury(p.get("injury_status")),
    }


def sleeper_players():
    """Sleeper's full player list. It is about 15 MB and Sleeper asks apps to
    fetch it at most daily, so a trimmed copy is kept on disk."""
    path = CACHE_DIR / "sleeper_players.json"
    with _players_lock:
        if _players["data"] and time.time() - _players["time"] < 86400:
            return _players["data"]
        try:
            if time.time() - path.stat().st_mtime < 86400:
                _players.update(time=path.stat().st_mtime, data=json.loads(path.read_text()))
                return _players["data"]
        except (OSError, ValueError):
            pass
        try:
            raw = get_json(f"{SLEEPER}/players/nfl", "Sleeper", timeout=60)
        except UpstreamError:
            if _players["data"]:
                return _players["data"]
            raise
        data = {pid: _slim_player(p) for pid, p in raw.items()}
        _players.update(time=time.time(), data=data)
        try:
            CACHE_DIR.mkdir(exist_ok=True)
            with tempfile.NamedTemporaryFile("w", dir=CACHE_DIR, delete=False) as out:
                json.dump(data, out)
            os.replace(out.name, path)
        except OSError:
            pass  # the in-memory copy still works
        return data


def sleeper_leagues(username, season):
    if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", username):
        raise FantasyError("That doesn't look like a Sleeper username.", 400)
    try:
        user = _sleeper(f"user/{urllib.parse.quote(username)}")
    except UpstreamError as error:
        if error.status != 404:
            raise
        user = None
    if not user:
        raise FantasyError(f"Sleeper has no user named “{username}”.")
    leagues = _sleeper(f"user/{user['user_id']}/leagues/nfl/{season}") or []
    return {
        "userId": user["user_id"], "username": user.get("display_name") or username,
        "leagues": [{"leagueId": l["league_id"], "name": l["name"]} for l in leagues],
    }


def sleeper_points(stats, scoring):
    """Projected points under a league's own scoring rules."""
    if not stats or not stats.get("gp"):
        return None
    return round(sum(value * scoring[name] for name, value in stats.items()
                     if scoring.get(name) and isinstance(value, (int, float))), 2)


def _sleeper_league(league_id, week):
    """Everything about a league for one week, fetched together."""
    if not league_id.isdigit():
        raise FantasyError("Invalid Sleeper league.", 400)
    paths = {"league": f"league/{league_id}", "rosters": f"league/{league_id}/rosters",
             "users": f"league/{league_id}/users"}
    if week:
        paths["matchups"] = f"league/{league_id}/matchups/{week}"
    with ThreadPoolExecutor(6) as pool:
        jobs = {name: pool.submit(cache.get, ("sleeper", path), 60, lambda path=path: _sleeper(path))
                for name, path in paths.items()}
        jobs["directory"] = pool.submit(sleeper_players)
        data = {name: job.result() for name, job in jobs.items()}
    if not data["league"]:
        raise FantasyError("Sleeper no longer has this league.")
    data["projections"] = _sleeper_projections(data["league"].get("season"), week) if week else {}
    return data


def _sleeper_projections(season, week):
    path = f"projections/nfl/regular/{season}/{week}"
    try:
        return cache.get(("sleeper", path), 15 * 60, lambda: _sleeper(path)) or {}
    except UpstreamError:
        return {}  # rosters are still useful without projections


def _sleeper_player(data, pid):
    info = data["directory"].get(pid, {"name": f"Player {pid}", "pos": None, "team": None, "injury": None})
    abbr = ALIASES.get(info["team"], info["team"])
    return {
        "id": pid, "name": info["name"], "pos": info["pos"], "teamId": TEAM_IDS.get(abbr),
        "nfl": abbr, "injury": info["injury"],
        "proj": sleeper_points(data["projections"].get(pid), data["league"].get("scoring_settings") or {}),
    }


def _sleeper_team(data, roster):
    # The weekly matchup has that week's lineup; the roster only has today's.
    lineup = next((m for m in data.get("matchups") or []
                   if m.get("roster_id") == roster["roster_id"] and m.get("players")), roster)
    users = {u["user_id"]: u for u in data["users"] or []}
    owners = [roster.get("owner_id"), *(roster.get("co_owners") or [])]
    owner = next((users[o] for o in owners if o in users), {})
    starters = lineup.get("starters") or []
    slots = [s for s in data["league"].get("roster_positions") or [] if s not in ("BN", "IR", "TAXI")]
    parked = {pid: "IR" for pid in roster.get("reserve") or []}
    parked.update({pid: "Taxi" for pid in roster.get("taxi") or []})
    scored = lineup.get("players_points") or {}
    players = []

    def add(pid, slot, starter):
        players.append({**_sleeper_player(data, pid), "slot": slot, "starter": starter,
                        "points": scored.get(pid)})

    for i, pid in enumerate(starters):
        if pid != "0":  # "0" is an empty lineup spot
            slot = slots[i] if i < len(slots) else "FLEX"
            add(pid, SLEEPER_SLOTS.get(slot, slot), True)
    for pid in lineup.get("players") or []:
        if pid not in starters:
            add(pid, parked.get(pid, "Bench"), False)
    name = (owner.get("metadata") or {}).get("team_name") or owner.get("display_name")
    return {"team": name or f"Team {roster['roster_id']}", "players": players}


def sleeper_roster(league_id, user_id, week, opponent=True):
    data = _sleeper_league(league_id, week)
    rosters = data["rosters"] or []
    roster = next((r for r in rosters
                   if r.get("owner_id") == user_id or user_id in (r.get("co_owners") or [])), None)
    if not roster:
        raise FantasyError("You don't have a team in this Sleeper league.")
    result = {"league": data["league"]["name"], **_sleeper_team(data, roster), "opponent": None}
    if opponent:
        pairing = {m["roster_id"]: m.get("matchup_id") for m in data.get("matchups") or []}
        mine = pairing.get(roster["roster_id"])
        rival = next((r for r in rosters if mine is not None and r["roster_id"] != roster["roster_id"]
                      and pairing.get(r["roster_id"]) == mine), None)
        result["opponent"] = _sleeper_team(data, rival) if rival else None
    return result


def sleeper_waivers(league_id, week):
    """Unrostered kickers and defenses with a projection this week."""
    data = _sleeper_league(league_id, week)
    slots = data["league"].get("roster_positions") or []
    wanted = [pos for pos, slot in (("K", "K"), ("DST", "DEF")) if slot in slots]
    taken = {pid for r in data["rosters"] or [] for pid in r.get("players") or []}
    players = [_sleeper_player(data, pid) for pid, info in data["directory"].items()
               if info["pos"] in wanted and info["team"] and pid not in taken]
    return _waiver_list(wanted, players)


def _waiver_list(positions, players):
    players = [p for p in players if p["proj"] is not None and p["teamId"]]
    players.sort(key=lambda p: -p["proj"])
    return {"positions": positions, "players": players}


# --- ESPN ------------------------------------------------------------------

ESPN = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons"
ESPN_FANS = "https://fan.api.espn.com/apis/v2/fans"
ESPN_POSITIONS = {1: "QB", 2: "RB", 3: "WR", 4: "TE", 5: "K", 16: "DST"}
ESPN_SLOTS = {
    0: "QB", 1: "QB", 2: "RB", 3: "FLEX", 4: "WR", 5: "FLEX", 6: "TE", 7: "SFLX", 16: "D/ST",
    17: "K", 18: "P", 19: "HC", 20: "Bench", 21: "IR", 23: "FLEX",
}


def espn_credentials(swid, s2):
    """Checks and normalizes the two ESPN cookies, which end up in a request
    header, so anything outside the expected characters is refused."""
    swid = urllib.parse.unquote(swid).strip().strip('"{}').upper()
    s2 = s2.strip().strip('"')
    if not re.fullmatch(r"[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}", swid):
        raise FantasyError("SWID should look like {XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX}.", 400)
    if "%" not in s2:
        s2 = urllib.parse.quote(s2, safe="")
    if not re.fullmatch(r"[A-Za-z0-9%_.~+/=\-]{20,2000}", s2):
        raise FantasyError("That espn_s2 value doesn't look complete. Copy the whole cookie value.", 400)
    return {"swid": f"{{{swid}}}", "s2": s2}


def _espn(url, auth, headers=None):
    signed = {"Cookie": f"SWID={auth['swid']}; espn_s2={auth['s2']}"} if auth else {}
    return get_json(url, "ESPN", {**signed, **(headers or {})})


def _espn_league(league_id, season, auth, query, headers=None):
    if not re.fullmatch(r"\d{1,12}", league_id):
        raise FantasyError("An ESPN league ID is a number. It's in your league's web address.", 400)
    try:
        return _espn(f"{ESPN}/{season}/segments/0/leagues/{league_id}?{query}", auth, headers)
    except UpstreamError as error:
        if error.status in (401, 403):
            if auth:
                raise FantasyError("ESPN won't open this league with your saved sign-in. "
                                   "It may have expired; connect ESPN again.", 401, "espn_auth") from error
            raise FantasyError("This league is private.",
                               401, "espn_auth") from error
        if error.status == 404:
            raise FantasyError(f"ESPN has no {season} league with ID {league_id}.") from error
        raise


def _team_name(team):
    joined = f"{team.get('location') or ''} {team.get('nickname') or ''}".strip()
    return team.get("name") or joined or team.get("abbrev") or f"Team {team['id']}"


def espn_league(league_id, season, auth):
    """League name and teams; `mine` marks the signed-in user's team."""
    data = _espn_league(league_id, season, auth, "view=mTeam&view=mSettings")
    swid = auth["swid"].upper() if auth else None
    teams = [{
        "teamId": str(t["id"]), "name": _team_name(t),
        "mine": bool(swid) and swid in [str(o).upper() for o in t.get("owners") or []],
    } for t in data.get("teams", [])]
    return {"leagueId": league_id, "name": data["settings"]["name"], "teams": teams}


def parse_fan_leagues(fan, season):
    found = {}
    for preference in fan.get("preferences") or []:
        entry = ((preference.get("metaData") or {}).get("entry")) or {}
        if entry.get("gameId") != 1 or entry.get("seasonId") != season:  # 1 is football
            continue
        for group in entry.get("groups") or []:
            if group.get("groupId"):
                found[str(group["groupId"])] = {
                    "leagueId": str(group["groupId"]), "teamId": str(entry.get("entryId")),
                    "name": group.get("groupName") or f"League {group['groupId']}",
                }
    return list(found.values())


def espn_my_leagues(auth, season):
    fan = _espn(f"{ESPN_FANS}/{urllib.parse.quote(auth['swid'])}", auth)
    leagues = parse_fan_leagues(fan, season)
    if leagues:  # opening one proves the sign-in works
        espn_league(leagues[0]["leagueId"], season, auth)
    return leagues


def _espn_stat(player, week, source):
    """This week's points from ESPN, already scored with the league's rules.
    Source 0 is what happened and 1 is the projection."""
    for stat in player.get("stats") or []:
        if (stat.get("statSourceId") == source and stat.get("statSplitTypeId") == 1
                and stat.get("scoringPeriodId") == week and stat.get("appliedTotal") is not None):
            return round(stat["appliedTotal"], 2)
    return None


def _espn_player(player_id, player, week):
    number = player.get("proTeamId")
    return {
        "id": str(player_id), "name": player.get("fullName", "Unknown player"),
        "pos": ESPN_POSITIONS.get(player.get("defaultPositionId"), "IDP"),
        "teamId": number if number in TEAM_ABBRS else None, "nfl": TEAM_ABBRS.get(number),
        "injury": _injury(player.get("injuryStatus")),
        "proj": _espn_stat(player, week, 1) if week else None,
    }


def _espn_opponent_id(league, team_id, week):
    """The other team in this week's matchup, or None. Playoff matchups can
    span two NFL weeks, so the week has to be looked up."""
    periods = (league["settings"].get("scheduleSettings") or {}).get("matchupPeriods") or {}
    period = next((int(p) for p, weeks in periods.items() if week in weeks), None)
    for match in league.get("schedule") or []:
        if match.get("matchupPeriodId") != period:
            continue
        sides = [str(match[s]["teamId"]) for s in ("home", "away") if match.get(s)]
        if team_id in sides:
            return next((t for t in sides if t != team_id), None)
    return None


def _espn_team(league, team_id, season, week, auth):
    period = f"&scoringPeriodId={week}" if week else ""
    data = _espn_league(league["id"], season, auth, f"view=mRoster&rosterForTeamId={team_id}{period}")
    entries = next((t.get("roster", {}).get("entries", []) for t in data["teams"]
                    if str(t["id"]) == team_id), [])
    return _espn_lineup(league, team_id, week, [
        (e["playerId"], e["lineupSlotId"], e["playerPoolEntry"]["player"]) for e in entries])


def _espn_lineup(league, team_id, week, entries):
    """A team from its (player id, slot, player) entries."""
    # ESPN's slot numbers run QB to TE, but put D/ST and K ahead of FLEX.
    rank = {23: 6.5, 7: 6.6}
    team = next(t for t in league["teams"] if str(t["id"]) == team_id)
    return {"team": _team_name(team), "players": [{
        **_espn_player(player_id, player, week),
        "slot": ESPN_SLOTS.get(slot, "IDP"), "starter": slot not in (20, 21),
        "points": _espn_stat(player, week, 0) if week else None,
    } for player_id, slot, player in sorted(entries, key=lambda e: rank.get(e[1], e[1]))]}


def espn_roster(league_id, team_id, season, week, auth, opponent=True):
    if not re.fullmatch(r"\d{1,6}", team_id):
        raise FantasyError("Invalid ESPN team.", 400)
    league = _espn_league(league_id, season, auth, "view=mTeam&view=mSettings&view=mMatchupScoreLite")
    league["id"] = league_id
    if not any(str(t["id"]) == team_id for t in league["teams"]):
        raise FantasyError("That team is no longer in this ESPN league.")
    rival = _espn_opponent_id(league, team_id, week) if opponent and week else None
    with ThreadPoolExecutor(2) as pool:
        teams = list(pool.map(lambda t: _espn_team(league, t, season, week, auth),
                              [t for t in (team_id, rival) if t]))
    return {"league": league["settings"]["name"], **teams[0],
            "opponent": teams[1] if rival else None}


def _streaming_slots(counts):
    return {pos: slot for pos, slot in (("K", 17), ("DST", 16)) if counts.get(str(slot))}


def espn_waivers(league_id, season, week, auth):
    """Available kickers and defenses with a projection this week."""
    settings = _espn_league(league_id, season, auth, "view=mSettings")["settings"]
    counts = (settings.get("rosterSettings") or {}).get("lineupSlotCounts") or {}
    slots = _streaming_slots(counts)
    if not slots:
        return _waiver_list([], [])
    query = {"players": {
        "filterStatus": {"value": ["FREEAGENT", "WAIVERS"]},
        "filterSlotIds": {"value": list(slots.values())}, "limit": 80,
        "sortPercOwned": {"sortPriority": 1, "sortAsc": False},
    }}
    data = _espn_league(league_id, season, auth, f"view=kona_player_info&scoringPeriodId={week}",
                        {"X-Fantasy-Filter": json.dumps(query)})
    return _waiver_list(list(slots), [
        _espn_player(p["id"], p["player"], week) for p in data.get("players") or []])


# --- ESPN leagues pasted by hand ---------------------------------------------
#
# A private league opens in any browser that is signed in to ESPN, so its data
# can be copied over without this app ever seeing the sign-in. Only rosters,
# matchups and scoring rules are kept from it. Projections, injuries and points
# come from ESPN's public player feed and are scored here with those rules, so
# they stay current. Changes to a lineup need a new paste.

PASTE_HELP = "Open the link again, select everything on the page, and copy it."
OVERRIDE_SLOTS = {1: "0", 2: "2", 3: "4", 4: "6", 5: "17", 16: "16"}  # position to the slot its scoring is under


def trim_league(data):
    """The parts of ESPN's league data used here, in the same layout, so a
    trimmed copy trims to itself. Browsers keep this copy and send it back,
    which is why every value is converted or checked."""
    def side(match, name):
        team = match.get(name)
        if not team:
            return {}
        kept = {"teamId": int(team["teamId"])}
        entries = (team.get("rosterForCurrentScoringPeriod") or {}).get("entries")
        if entries:
            kept["rosterForCurrentScoringPeriod"] = {"entries": [
                {"playerId": int(e["playerId"]), "lineupSlotId": int(e["lineupSlotId"])} for e in entries[:60]]}
        return {name: kept}

    try:
        settings = data["settings"]
        if int(data.get("gameId", 1)) != 1:
            raise FantasyError("That isn't a fantasy football league.", 400)
        return {
            "id": int(data["id"]), "seasonId": int(data["seasonId"]), "scoringPeriodId": int(data["scoringPeriodId"]),
            "teams": [{"id": int(t["id"]), "name": _team_name(t)[:100]} for t in data["teams"][:40]],
            "schedule": [{"matchupPeriodId": int(m["matchupPeriodId"]), **side(m, "home"), **side(m, "away")}
                         for m in data["schedule"][:800]],
            "settings": {
                "name": str(settings["name"])[:100],
                "scheduleSettings": {"matchupPeriods": {
                    str(int(p)): [int(w) for w in weeks]
                    for p, weeks in settings["scheduleSettings"]["matchupPeriods"].items()}},
                "rosterSettings": {"lineupSlotCounts": {
                    str(int(s)): int(n) for s, n in settings["rosterSettings"]["lineupSlotCounts"].items()}},
                "scoringSettings": {"scoringItems": [{
                    "statId": int(i["statId"]), "points": float(i.get("points") or 0),
                    "pointsOverrides": {str(int(s)): float(p) for s, p in (i.get("pointsOverrides") or {}).items()},
                } for i in settings["scoringSettings"]["scoringItems"][:400]]},
            },
        }
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise FantasyError(f"That's missing part of the league. {PASTE_HELP}", 400) from error


def _pasted_entries(league):
    """Team id to roster entries. ESPN lists a lineup only for teams that have
    a matchup in the week that was copied."""
    return {str(match[s]["teamId"]): match[s]["rosterForCurrentScoringPeriod"]["entries"]
            for match in league["schedule"] for s in ("home", "away")
            if "rosterForCurrentScoringPeriod" in match.get(s, {})}


def espn_paste(text, season, expected=None):
    """Reads ESPN's league page as copied from a browser. Returns the copy to
    keep, and the teams to choose from."""
    start, end = text.find("{"), text.rfind("}")  # browsers can add words around the data
    try:
        data = json.loads(text[start:end + 1]) if start >= 0 else None
    except (ValueError, RecursionError):
        raise FantasyError(f"Part of the page is missing. {PASTE_HELP}", 400) from None
    if not isinstance(data, dict):
        raise FantasyError(f"That isn't ESPN's league data. {PASTE_HELP}", 400)
    if "teams" not in data and data.get("messages"):
        if "not authorized" in str(data["messages"]).lower():
            raise FantasyError("ESPN didn't open the league. In the same browser, sign in at "
                               "espn.com with the account that's in this league, then open the link again.", 400)
        raise FantasyError("ESPN couldn't find that league. Check the league ID.", 400)
    league = trim_league(data)
    if expected and str(league["id"]) != expected:
        raise FantasyError(f"That's a different league, {league['settings']['name']}. "
                           "Use the link shown here.", 400)
    if league["seasonId"] != season:
        raise FantasyError(f"That's the {league['seasonId']} season. Use the link shown here.", 400)
    lineups = _pasted_entries(league)
    if not lineups:
        raise FantasyError("ESPN's page has no lineups in it. Use the link shown here. "
                           "If you did, the league may not have a matchup this week.", 400)
    return {"copy": league, "leagueId": str(league["id"]), "name": league["settings"]["name"],
            "teams": [{"teamId": str(t["id"]), "name": t["name"], "mine": False}
                      for t in league["teams"] if str(t["id"]) in lineups]}


def _public_players(query, season):
    """Player id to player from ESPN's public feed, without league scoring."""
    def load():
        data = get_json(f"{ESPN}/{season}/segments/0/leaguedefaults/3?view=kona_player_info", "ESPN", {
            "X-Fantasy-Filter": json.dumps({"players": {
                **query, "sortPercOwned": {"sortPriority": 1, "sortAsc": False}}})})
        return {p["id"]: {
            **{k: p["player"].get(k) for k in ("fullName", "defaultPositionId", "proTeamId", "injuryStatus")},
            "stats": [s for s in p["player"].get("stats") or []
                      if s.get("statSplitTypeId") == 1 and s.get("seasonId") == season],
        } for p in data.get("players") or []}
    return cache.get(("espn players", json.dumps(query), season), 60, load)


def _score_player(player, league):
    """The player with every week's points worked out under the league's rules."""
    slot = OVERRIDE_SLOTS.get(player["defaultPositionId"])
    rules = [(str(i["statId"]), i["pointsOverrides"].get(slot, i["points"]))
             for i in league["settings"]["scoringSettings"]["scoringItems"]]
    return {**player, "stats": [
        {**s, "appliedTotal": sum((s.get("stats") or {}).get(stat, 0) * worth for stat, worth in rules)}
        for s in player["stats"]]}


def _this_season(copy, season):
    league = trim_league(copy)
    if league["seasonId"] != season:
        raise FantasyError("This league was copied last season. Paste it again.", 409, "espn_paste")
    return league


def pasted_roster(copy, team_id, season, week, opponent=True):
    league = _this_season(copy, season)
    lineups = _pasted_entries(league)
    if team_id not in lineups:
        raise FantasyError("Your team had no lineup in the copied page. Paste it again.", 409, "espn_paste")
    rival = _espn_opponent_id(league, team_id, week) if opponent and week else None
    chosen = [t for t in (team_id, rival) if t in lineups]
    ids = sorted({e["playerId"] for t in chosen for e in lineups[t]})
    public = _public_players({"filterIds": {"value": ids}, "limit": len(ids)}, season)
    unknown = {"defaultPositionId": None, "stats": []}
    teams = [_espn_lineup(league, t, week, [
        (e["playerId"], e["lineupSlotId"], _score_player(public.get(e["playerId"], unknown), league))
        for e in lineups[t]]) for t in chosen]
    return {"league": league["settings"]["name"], **teams[0], "opponent": teams[1] if len(teams) > 1 else None}


def pasted_waivers(copy, season, week):
    """Kickers and defenses that were on nobody's roster when it was copied."""
    league = _this_season(copy, season)
    slots = _streaming_slots(league["settings"]["rosterSettings"]["lineupSlotCounts"])
    if not slots:
        return _waiver_list([], [])
    lineups = _pasted_entries(league)
    if len(lineups) < len(league["teams"]):
        raise FantasyError("ESPN's page left out teams with no matchup this week, so there's no telling "
                           "who is available.", 409)
    taken = {e["playerId"] for entries in lineups.values() for e in entries}
    public = _public_players({"filterSlotIds": {"value": list(slots.values())}, "limit": 90}, season)
    return _waiver_list(list(slots), [
        _espn_player(i, _score_player(p, league), week) for i, p in public.items() if i not in taken])
