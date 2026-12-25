"""Hour-by-hour game weather.

Upcoming games use a blend of forecast models, corrected for how those models
have missed at airports near NFL stadiums. Once a US game starts, the airport's
own readings replace the forecast hour by hour.
"""
import calendar
import csv
import datetime as dt
import io
import json
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .http import UpstreamError, cache, get_json, get_text

HOUR = 3600
DAY = 24 * HOUR
GAME_HOURS = 4          # hourly blocks shown and scored, starting at kickoff
FORECAST_DAYS = 15      # Open-Meteo forecasts 16 days, counting today
ARCHIVE_AFTER_DAYS = 80  # the forecast API only looks back about 90 days
WET = 0.01              # inches in an hour that count as rain, as airports report it

CALIBRATION = json.loads((Path(__file__).with_name("calibration.json")).read_text())

# The National Blend of Models is US-only and gets half the weight there; the
# others share the rest, and cover games abroad.
PRIMARY = "ncep_nbm_conus"
OTHERS = ("best_match", "ecmwf_ifs025", "icon_seamless", "gem_seamless")
AVERAGED = ("temperature_2m", "precipitation", "snowfall", "wind_speed_10m", "wind_gusts_10m")
FIRST_ONLY = ("weather_code", "wind_direction_10m", "relative_humidity_2m")


# --- Turning model output into a best estimate -------------------------------

def _mix(primary, others):
    known = [v for v in others if v is not None]
    if not known:
        return primary
    rest = sum(known) / len(known)
    return rest if primary is None else (primary + rest) / 2


def between(table, lead):
    """Linear interpolation in a {days ahead: numbers} table."""
    days = sorted(int(d) for d in table)
    lead = min(max(lead, days[0]), days[-1])
    low = max(d for d in days if d <= lead)
    high = min(d for d in days if d >= lead)
    share = (lead - low) / (high - low) if high > low else 0
    return [a + (b - a) * share for a, b in zip(table[str(low)], table[str(high)])]


def rain_chance(share, lead):
    """Chance of measurable rain in an hour, given the weighted share of
    models that expect it, from how often it then rained."""
    points = CALIBRATION["rainShares"]
    chances = between(CALIBRATION["rainChance"], lead)
    for i in range(1, len(points)):
        if share <= points[i]:
            along = (share - points[i - 1]) / (points[i] - points[i - 1])
            return chances[i - 1] + (chances[i] - chances[i - 1]) * along
    return chances[-1]


def blend(hourly, lead, suffix="", needed=()):
    """One best-estimate series per field from every model's output. Hours
    where a model in `needed` has nothing are left empty, so that forecasts
    from different days are only compared like with like."""
    size = len(hourly["time"])

    def series(field, model):
        return hourly.get(f"{field}{suffix}_{model}") or [None] * size

    result = {"time": hourly["time"]}
    for field in AVERAGED:
        first, rest = series(field, PRIMARY), [series(field, m) for m in OTHERS]
        result[field] = [_mix(first[i], [r[i] for r in rest]) for i in range(size)]
    # Models read sustained wind low. Their average gusts are already right.
    slope, offset = between(CALIBRATION["wind"], lead)
    result["wind_speed_10m"] = [None if v is None else slope * v + offset for v in result["wind_speed_10m"]]
    result["wind_gusts_10m"] = [g if None in (g, w) else max(g, w)
                                for g, w in zip(result["wind_gusts_10m"], result["wind_speed_10m"])]

    first, rest = series("precipitation", PRIMARY), [series("precipitation", m) for m in OTHERS]
    result["chance"] = []
    for i in range(size):
        wet = [None if s[i] is None else float(s[i] >= WET) for s in (first, *rest)]
        share = _mix(wet[0], wet[1:])
        result["chance"].append(None if share is None else rain_chance(share, lead))
    for model in needed:
        for i, value in enumerate(series("wind_speed_10m", model)):
            if value is None:
                result["wind_speed_10m"][i] = None
    for field in FIRST_ONLY:
        result[field] = hourly.get(f"{field}{suffix}_best_match")
    return result


def feels_like(temp, wind, humidity=None):
    """The National Weather Service wind chill and heat index."""
    if temp <= 50 and wind >= 3:
        return 35.74 + 0.6215 * temp - 35.75 * wind ** 0.16 + 0.4275 * temp * wind ** 0.16
    if temp >= 80 and humidity:
        t, h = temp, humidity
        return max(t, -42.379 + 2.04901523 * t + 10.14333127 * h - 0.22475541 * t * h
                   - 0.00683783 * t * t - 0.05481717 * h * h + 0.00122874 * t * t * h
                   + 0.00085282 * t * h * h - 0.00000199 * t * t * h * h)
    return temp


def game_blocks(hourly, kickoff):
    """The hours of play. Models report precipitation and gusts for the hour
    *before* each timestamp, so those come from the following row. Returns
    None if any of the window has no data."""
    first = kickoff - kickoff % HOUR
    index = {t: i for i, t in enumerate(hourly["time"])}
    blocks = []
    for n in range(GAME_HOURS):
        now, after = index.get(first + n * HOUR), index.get(first + (n + 1) * HOUR)
        if now is None or after is None:
            return None

        def value(field, i):
            series = hourly.get(field)
            return series[i] if series else None

        block = {
            "time": first + n * HOUR,
            "temp": value("temperature_2m", now),
            "wind": value("wind_speed_10m", now),
            "windFrom": value("wind_direction_10m", now),
            "gust": value("wind_gusts_10m", after),
            "precip": value("precipitation", after),
            "snow": value("snowfall", after),
            "chance": value("chance", after),
            "code": value("weather_code", after),
            "measured": False,
        }
        if any(block[k] is None for k in ("temp", "wind", "gust", "precip", "snow")):
            return None
        block["feels"] = feels_like(block["temp"], block["wind"], value("relative_humidity_2m", now))
        blocks.append(block)
    return blocks


def summarize(blocks):
    """Totals and averages for a game. rainShare and snowShare are the
    expected parts of the game with rain or snow falling, from 0 to 1.
    unsettled is the part of the game that is still only a forecast, and
    unsettledChance is the average chance of rain or snow during it."""
    windiest = max(blocks, key=lambda b: b["wind"])
    snow = sum(b["snow"] for b in blocks)
    precip = sum(b["precip"] for b in blocks)
    rain_share = snow_share = 0
    for b in blocks:
        falling = float(b["precip"] >= WET) if b["chance"] is None else b["chance"]
        # Models count 7 in of snow as 1 in of water.
        snowy = min(1.0, b["snow"] / 7 / b["precip"]) if b["precip"] > 0 else 0.0
        rain_share += falling * (1 - snowy) / len(blocks)
        snow_share += falling * snowy / len(blocks)
    chances = [b["chance"] for b in blocks if b["chance"] is not None]
    average_chance = sum(chances) / len(chances) if chances else 0
    mean = lambda key: sum(b[key] for b in blocks) / len(blocks)
    return {
        "temp": blocks[0]["temp"],
        "feels": mean("feels"),
        "feelsLow": min(b["feels"] for b in blocks),
        "feelsHigh": max(b["feels"] for b in blocks),
        "wind": mean("wind"),
        "windMax": windiest["wind"],
        "windFrom": windiest["windFrom"],
        "gust": max(b["gust"] for b in blocks),
        "snow": round(snow, 2),
        "rain": round(max(0.0, precip - snow / 7), 2),
        "rainShare": round(rain_share, 3),
        "snowShare": round(snow_share, 3),
        "chance": max(chances) if chances else None,
        "thunder": any((b["code"] or 0) >= 95 for b in blocks),
        "measured": sum(b["measured"] for b in blocks),
        "unsettled": len(chances) / len(blocks),
        "unsettledChance": average_chance,
    }


# --- Open-Meteo ----------------------------------------------------------------

def _request(host, places, start, end, fields, models=()):
    query = urllib.parse.urlencode({
        "latitude": ",".join(str(p[0]) for p in places),
        "longitude": ",".join(str(p[1]) for p in places),
        "hourly": ",".join(fields),
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph",
        "precipitation_unit": "inch", "timeformat": "unixtime",
        **({"models": ",".join(models)} if models else {}),
    }, safe=",")
    data = get_json(f"https://{host}?{query}", "Open-Meteo", timeout=40)
    results = data if isinstance(data, list) else [data]
    if len(results) != len(places):
        raise UpstreamError("Open-Meteo")
    return [r["hourly"] for r in results]


def _utc_date(seconds):
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).date()


def _forecasts(batch, archive):
    """{(lat, lon): raw hourly series} covering every game in the batch."""
    places = sorted({(g[1], g[2]) for g in batch})
    dates = [_utc_date(g[3]) for g in batch]
    start, end = min(dates), max(dates) + dt.timedelta(days=1)
    fields = AVERAGED + FIRST_ONLY
    if archive:
        load = lambda: _request("archive-api.open-meteo.com/v1/archive", places, start, end, fields)
    else:
        load = lambda: _request("api.open-meteo.com/v1/forecast", places, start, end, fields,
                                (PRIMARY, *OTHERS))
    series = cache.get(("weather", archive, tuple(places), start, end), DAY if archive else 30 * 60, load)
    return dict(zip(places, series))


def for_games(games):
    """{game id: (status, blocks)} for games given as (id, lat, lon, kickoff,
    airport or None). Status is "ok", "too_far" (beyond the forecast) or
    "error"."""
    today, now = _utc_date(time.time()), time.time()
    results, batches = {}, {False: [], True: []}
    for game in games:
        day = _utc_date(game[3])
        if day + dt.timedelta(days=1) > today + dt.timedelta(days=FORECAST_DAYS):
            results[game[0]] = ("too_far", None)
        else:
            batches[(today - day).days > ARCHIVE_AFTER_DAYS].append(game)

    with ThreadPoolExecutor(3) as pool:
        readings = pool.submit(_readings, [g for g in games if g[4] and g[3] < now])
        jobs = {archive: pool.submit(_forecasts, batch, archive) for archive, batch in batches.items() if batch}
        readings = readings.result()
    for archive, job in jobs.items():
        try:
            by_place = job.result()
        except UpstreamError:
            by_place = {}
        for game in batches[archive]:
            hourly = by_place.get((game[1], game[2]))
            blocks = None
            if hourly:
                if not archive:
                    hourly = blend(hourly, max(0, game[3] - now) / DAY)
                blocks = game_blocks(hourly, game[3])
            blocks = use_readings(blocks, readings.get(game[4], {}), game[3])
            results[game[0]] = ("ok", blocks) if blocks else ("error", None)
    return results


# --- Airport readings ------------------------------------------------------------

def _number(text):
    try:
        return float(text)
    except ValueError:
        return None


def _parse_readings(text):
    """{station: {time: block}} from the Iowa Environmental Mesonet's CSV."""
    result = {}
    for row in csv.DictReader(io.StringIO(text)):
        temp, knots = _number(row["tmpf"]), _number(row["sknt"])
        if temp is None or knots is None:
            continue
        when = calendar.timegm(time.strptime(row["valid"], "%Y-%m-%d %H:%M"))
        wind, gust = knots * 1.151, (_number(row["gust"]) or 0) * 1.151
        precip = _number(row["p01i"]) or 0.0  # "T" is a trace and "M" is none reported
        snowing = "SN" in row["wxcodes"]
        result.setdefault(row["station"], {})[when] = {
            "temp": temp, "feels": feels_like(temp, wind, _number(row["relh"])),
            "wind": wind, "gust": max(wind, gust), "windFrom": _number(row["drct"]),
            "precip": precip, "snow": precip * 7 if snowing else 0.0, "chance": None,
            "code": 95 if "TS" in row["wxcodes"] else None, "measured": True,
        }
    return result


_mesonet = threading.Lock()


def _fetch_readings(query):
    """The Mesonet turns away requests made close together, so they go one at
    a time and wait a little after a refusal."""
    url = f"https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?{query}"
    with _mesonet:
        for pause in (2, 4, None):
            try:
                return _parse_readings(get_text(url, "Airport weather"))
            except UpstreamError as error:
                if error.status != 429 or pause is None:
                    raise
                time.sleep(pause)


def _readings(games):
    if not games:
        return {}
    stations = sorted({g[4] for g in games})
    start = _utc_date(min(g[3] for g in games))
    end = _utc_date(max(g[3] for g in games)) + dt.timedelta(days=2)
    query = urllib.parse.urlencode(
        [("station", s) for s in stations]
        + [("data", d) for d in ("tmpf", "relh", "drct", "sknt", "gust", "p01i", "wxcodes")]
        + [("year1", start.year), ("month1", start.month), ("day1", start.day),
           ("year2", end.year), ("month2", end.month), ("day2", end.day),
           ("tz", "UTC"), ("format", "onlycomma"), ("report_type", 3)])
    live = time.time() - max(g[3] for g in games) < 8 * HOUR
    try:
        return cache.get(
            ("readings", tuple(stations), start, end), 10 * 60 if live else DAY,
            lambda: _fetch_readings(query))
    except UpstreamError:
        return {}  # the forecast still stands


def use_readings(blocks, readings, kickoff):
    """Replaces each hour with the airport report made at the end of it, which
    is the one that covers that hour's rain."""
    first = kickoff - kickoff % HOUR
    result = []
    for n in range(GAME_HOURS):
        start = first + n * HOUR
        report = max((t for t in readings if start < t <= start + HOUR), default=None)
        if report is not None:
            result.append({"time": start, **readings[report]})
        elif blocks:
            result.append(blocks[n])
        else:
            return None
    return result


# --- Earlier forecasts -------------------------------------------------------------

HISTORY_DAYS = (5, 3, 2, 1)
# The archive of earlier runs is slow, so this skips NBM, the slowest. ECMWF's
# earlier runs lack gusts and snow.
HISTORY_MODELS = ("best_match", "icon_seamless", "gem_seamless")


def _fetch_history(places, start, end, fields):
    """(models that answered, raw series for each place). Each model is
    fetched and cached on its own, so a slow one doesn't lose the others."""
    def one(model):
        try:
            series = cache.get(
                ("history", model, tuple(places), start, end), 2 * HOUR,
                lambda: _request("previous-runs-api.open-meteo.com/v1/forecast", places, start, end,
                                 fields, (model,)))
        except UpstreamError:
            return None
        return [{f"{f}_{model}": h.get(f, h.get(f"{f}_{model}")) for f in fields} | {"time": h["time"]}
                for h in series]
    with ThreadPoolExecutor(len(HISTORY_MODELS)) as pool:
        found = {m: r for m, r in zip(HISTORY_MODELS, pool.map(one, HISTORY_MODELS)) if r}
    return tuple(found), [{k: v for hourly in place for k, v in hourly.items()} for place in zip(*found.values())]


def history(games):
    """{game id: [(days before kickoff, blocks)]}, oldest first: what earlier
    forecasts said about each upcoming game. The last entry, for day 0, is the
    current forecast from the same models, so the two can be compared.
    Open-Meteo's `_previous_dayN` is the forecast made N days before the hour
    it describes, so only the days that have already passed are real. Missing
    history is never an error."""
    now = time.time()
    wanted = {}
    for game in games:
        days = [n for n in HISTORY_DAYS if game[3] - n * DAY < now]
        if game[3] > now and days:
            wanted[game] = days
    if not wanted:
        return {}
    places = sorted({(g[1], g[2]) for g in wanted})
    dates = [_utc_date(g[3]) for g in wanted]
    start, end = min(dates), max(dates) + dt.timedelta(days=1)
    suffixes = {0: "", **{n: f"_previous_day{n}" for n in HISTORY_DAYS}}
    fields = [f + suffix for f in AVERAGED for suffix in suffixes.values()]
    models, series = _fetch_history(places, start, end, fields)
    if not models:
        return {}
    by_place = dict(zip(places, series))
    result = {}
    for game, days in wanted.items():
        hourly = by_place[(game[1], game[2])]
        runs = []
        for n in [*days, 0]:
            lead = n or (game[3] - now) / DAY
            blocks = game_blocks(blend(hourly, lead, suffixes[n], needed=models), game[3])
            if blocks:
                runs.append((n, blocks))
        if len(runs) > 1 and runs[-1][0] == 0:
            result[game[0]] = runs
    return result
