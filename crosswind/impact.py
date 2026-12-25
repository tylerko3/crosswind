"""Turns game weather into the drop in fantasy points to expect.

The effects in calibration.json come from about 2,900 open-air games, 2010 to
2025, with weather measured at the nearest airport. Each team's PPR points at
a position were compared with what it scored in its other games that season,
adjusted for opponent, home field and time of year. README.md has the results.
"""
import math

from .weather import CALIBRATION, between

NONE, SLIGHT, MODERATE, HIGH = range(4)
THRESHOLDS = (5, 9, 14)  # percent fewer points for Slight, Moderate and High

# Running backs and defenses showed no effect that held up from season to
# season, so they are listed but never marked.
POSITIONS = ("QB", "RB", "WR", "TE", "K", "DST")
EFFECTS = CALIBRATION["effects"]
CALM_WIND = 5    # mph; wind counts above this
BITTER_COLD = 20  # °F; wind chill counts below this


def _step(value, *thresholds):
    return sum(value >= t for t in thresholds)


def amounts(s):
    """The weather in the units the effects were measured in."""
    return {
        "wind": max(0, s["wind"] - CALM_WIND) / 10,
        "rain": s["rainShare"],
        "snow": s["snowShare"],
        "cold": max(0, BITTER_COLD - s["feels"]) / 10,
    }


def _share(share, measured):
    if share >= 0.85:
        return "the whole game"
    if share >= 0.6:
        return "most of the game"
    if share >= 0.35:
        return "about half the game"
    return "part of the game" if measured else "part of the game possible"


def describe(s):
    """{kind: words} for each kind of weather."""
    measured = s["measured"] >= 4
    rain = f", {s['rain']:.2f} in" if s["rain"] >= 0.01 else ""
    snow = f", {s['snow']:.1f} in" if s["snow"] >= 0.1 else ""
    return {
        "wind": f"Wind averaging {s['wind']:.0f} mph, gusts to {s['gust']:.0f}",
        "rain": f"Rain for {_share(s['rainShare'], measured)}{rain}",
        "snow": f"Snow for {_share(s['snowShare'], measured)}{snow}",
        "cold": f"Feels like {s['feels']:.0f}°F",
    }


def by_position(s):
    """{position: {level, drop, reasons}}. drop is in percent."""
    amount, words, result = amounts(s), describe(s), {}
    for position in POSITIONS:
        parts = {kind: EFFECTS.get(position, {}).get(kind, 0) * n for kind, n in amount.items()}
        drop = round(sum(parts.values()))
        level = _step(drop, *THRESHOLDS)
        # Mention what matters: at least 2 points, or the single main cause.
        causes = sorted((k for k in parts if parts[k] > 0), key=lambda k: -parts[k])
        causes = [k for i, k in enumerate(causes) if parts[k] >= 2 or i == 0]
        result[position] = {"level": level, "drop": drop if level else 0,
                            "reasons": [words[k] for k in causes] if level else []}
    return result


def _row_between(rows, bins, x):
    """The row for x, interpolated between the bins the rows are listed for."""
    x = min(max(x, bins[0]), bins[-1])
    i = max(1, next(i for i, b in enumerate(bins) if x <= b))
    along = (x - bins[i - 1]) / (bins[i] - bins[i - 1])
    return [a + (b - a) * along for a, b in zip(rows[i - 1], rows[i])]


def likely_range(position, s, lead):
    """(low, high) drop in percent that should hold about 8 times in 10, from
    how far the weather has strayed from forecasts made this many days ahead.
    It covers the weather only, not how any one player performs. None once the
    whole game has been measured."""
    open_part = s["unsettled"]
    effects = EFFECTS.get(position)
    if not open_part or not effects:
        return None
    tables = CALIBRATION["range"]

    def table(pick):
        return between({day: pick(t) for day, t in tables.items()}, lead)

    base, growth = table(lambda t: t["spread"])
    spread = open_part * (base + growth * s["wind"])
    winds = [max(0, s["wind"] + q * spread - CALM_WIND) / 10 * effects["wind"]
             for q in table(lambda t: t["wind"])]
    # Odds that none, a quarter, half, three quarters or all of it is wet.
    odds = _row_between([table(lambda t, i=i: t["rain"][i]) for i in range(len(CALIBRATION["rainBins"]))],
                        CALIBRATION["rainBins"], s["unsettledChance"])
    falling = s["rainShare"] + s["snowShare"]
    snowy = s["snowShare"] / falling if falling else 0
    per_game = effects["rain"] * (1 - snowy) + effects["snow"] * snowy
    settled = max(0, falling - open_part * s["unsettledChance"])
    cold = amounts(s)["cold"] * effects["cold"]
    outcomes = sorted(
        (wind + per_game * (settled + open_part * i / 4) + cold, chance / len(winds))
        for wind in winds for i, chance in enumerate(odds))
    ends, total = [], 0
    for drop, chance in outcomes:
        total += chance
        while len(ends) < 2 and total >= (0.1, 0.9)[len(ends)] - 1e-9:
            ends.append(drop)
    return math.floor(ends[0]), math.ceil(ends[-1])


def neutral():
    return {p: {"level": NONE, "drop": 0, "reasons": []} for p in POSITIONS}


def assess(summary, sheltered, lead=None):
    """The full read for one game. Under a roof the outside weather is still
    described, but nobody is marked as affected. lead is how many days off
    kickoff is, or None when there is nothing left to forecast."""
    exposed = by_position(summary)
    for position, result in exposed.items():
        ends = likely_range(position, summary, lead) if lead is not None else None
        # Without a rating, a range only matters if it could get to Moderate,
        # and further out almost any game could.
        if ends and (result["level"] or (ends[1] >= THRESHOLDS[1] and lead <= 5)):
            low, high = min(ends[0], result["drop"] or ends[0]), max(ends[1], result["drop"])
            result["range"] = [low, high]
    worst = max(exposed.values(), key=lambda p: p["drop"])
    return {
        "level": NONE if sheltered else worst["level"], "levelIfOpen": worst["level"],
        "outlook": "; ".join(worst["reasons"]), "positions": neutral() if sheltered else exposed,
    }


# --- Forecast changes ----------------------------------------------------------

def _worst_drop(summary):
    return max(p["drop"] for p in by_position(summary).values())


def _changes(old, new):
    """Phrases for the differences big enough to mention, and whether, on
    balance, they are for the worse (positive) or better (negative)."""
    phrases, balance = [], 0

    def compare(name, key, unit, threshold, scale=1, matters=0, worse_when_up=True):
        nonlocal balance
        before, after = round(old[key] * scale), round(new[key] * scale)
        change = after - before
        if abs(change) >= threshold and max(before, after) >= matters:
            size = f"from {before}% to {after}%" if unit == "%" else f"{abs(change)}{unit}"
            phrases.append(f"{name} {'up' if change > 0 else 'down'} {size}")
            balance += 1 if (change > 0) == worse_when_up else -1

    compare("wind", "wind", " mph", 3, matters=9)
    compare("gusts", "gust", " mph", 7, matters=20)
    compare("rain chance", "rainShare", "%", 15, scale=100)
    compare("snow chance", "snowShare", "%", 15, scale=100)
    if min(old["feels"], new["feels"]) <= BITTER_COLD:
        compare("wind chill", "feels", "°F", 6, matters=-99, worse_when_up=False)
    return phrases, balance


def trend(runs, kickoff, now):
    """How the forecast has moved. `runs` is [(days before kickoff, summary)],
    oldest first and ending with today's as day 0. The headline compares today
    with about two days ago."""
    if not runs:
        return None
    day = 86400
    summary = runs[-1][1]
    points = [{"asOf": kickoff - n * day if n else now, "now": n == 0, "wind": s["wind"], "gust": s["gust"],
               "rainShare": s["rainShare"], "snowShare": s["snowShare"], "temp": s["temp"],
               "drop": _worst_drop(s)} for n, s in runs]
    usable = [i for i, p in enumerate(points) if p["asOf"] <= now - 0.75 * day]
    result = {"points": points, "direction": None, "since": None, "changes": []}
    if usable:
        i = min(usable, key=lambda i: abs(points[i]["asOf"] - (now - 2 * day)))
        phrases, balance = _changes(runs[i][1], summary)
        step = points[-1]["drop"] - points[i]["drop"]
        if not phrases:
            direction = "steady"
        elif balance * step < 0 or not (balance or step):  # some things improved, others didn't
            direction = "mixed"
        else:
            direction = "worse" if (balance or step) > 0 else "better"
        result.update(direction=direction, since=points[i]["asOf"], changes=phrases)
    return result
