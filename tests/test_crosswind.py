import http.client
import json
import stat
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import server
from crosswind import alerts, fantasy, impact, weather
from crosswind.http import Cache, UpstreamError

CALM = {"temp": 60, "feels": 60, "feelsLow": 58, "feelsHigh": 60, "wind": 4, "windMax": 5, "windFrom": 0,
        "gust": 9, "snow": 0, "rain": 0, "rainShare": 0, "snowShare": 0, "chance": 0, "thunder": False, "measured": 0,
        "unsettled": 1, "unsettledChance": 0}


def read(sheltered=False, **changes):
    return impact.assess({**CALM, **changes}, sheltered)


class ImpactTest(unittest.TestCase):
    def test_calm_day_affects_nobody(self):
        self.assertTrue(all(p == {"level": 0, "drop": 0, "reasons": []} for p in read()["positions"].values()))

    def test_worse_weather_never_helps(self):
        for key, values in (("wind", range(0, 45)), ("rainShare", [n / 10 for n in range(11)]),
                            ("snowShare", [n / 10 for n in range(11)]), ("feels", range(60, -30, -5))):
            for position in impact.POSITIONS:
                drops = [read(**{key: v})["positions"][position]["drop"] for v in values]
                self.assertEqual(drops, sorted(drops), (key, position))

    def test_a_rainy_windy_night_is_high_for_the_passing_game(self):
        # As measured at Texans at Eagles, Week 16 of 2026, once rated Slight.
        p = read(rain=.25, rainShare=1, wind=14, gust=25, measured=4)["positions"]
        self.assertEqual([p[x]["level"] for x in ("QB", "WR", "TE", "RB", "DST")], [3, 3, 3, 0, 0])
        self.assertIn("Rain for the whole game, 0.25 in", p["QB"]["reasons"])

    def test_a_passing_shower_matters_less_than_steady_rain(self):
        drops = [read(rain=.25, rainShare=share)["positions"]["QB"]["drop"] for share in (.25, 1)]
        self.assertLess(drops[0], drops[1] / 2)

    def test_levels_match_their_thresholds(self):
        for wind in range(0, 60):
            for p in read(wind=wind)["positions"].values():
                self.assertEqual(p["level"], sum(p["drop"] >= t for t in (5, 9, 14)))

    def test_roof_shields_everyone_but_reports_the_open_level(self):
        result = read(sheltered=True, rainShare=1, wind=15)
        self.assertEqual((result["level"], result["levelIfOpen"]), (0, 3))
        self.assertTrue(all(p["level"] == 0 for p in result["positions"].values()))
        self.assertIn("Rain", result["outlook"])


class RangeTest(unittest.TestCase):
    def ends(self, lead=1, position="QB", **changes):
        s = {**CALM, **changes}
        if "rainShare" in changes and "unsettledChance" not in changes:
            s["unsettledChance"] = s["rainShare"]
        return impact.likely_range(position, s, lead)

    def test_range_contains_the_expected_drop_at_every_distance(self):
        for lead in (0, .4, 2, 5, 7, 10, 15):
            for wind in (4, 12, 22):
                for rain in {weather.rain_chance(n / 10, lead) for n in range(11)}:
                    for position in ("QB", "WR", "TE", "K"):
                        s = {"wind": wind, "rainShare": rain, "unsettledChance": rain}
                        low, high = self.ends(lead, position, **s)
                        result = impact.by_position({**CALM, **s})[position]
                        self.assertTrue(0 <= low <= high)
                        if result["level"]:
                            self.assertTrue(low <= result["drop"] + 1 and result["drop"] - 1 <= high,
                                            (lead, s, position, low, result["drop"], high))

    def test_uncertain_rain_has_a_wide_range(self):
        low, high = self.ends(rainShare=.5)
        self.assertLess(low, 5)
        self.assertGreater(high, 12)

    def test_range_narrows_as_hours_are_measured(self):
        def width(open_part):
            low, high = self.ends(0, rainShare=.5, wind=12, unsettled=open_part, unsettledChance=.5)
            return high - low
        self.assertGreater(width(1), width(.5))
        self.assertGreater(width(.5), width(.25))
        self.assertIsNone(self.ends(rainShare=1, unsettled=0))

    def test_finished_and_sheltered_games_have_no_range(self):
        s = {**CALM, "rainShare": .6, "unsettledChance": .6}
        self.assertIn("range", impact.assess(s, False, 1)["positions"]["QB"])
        self.assertNotIn("range", impact.assess(s, False, None)["positions"]["QB"])
        self.assertNotIn("range", impact.assess(s, True, 1)["positions"]["QB"])

    def test_unrated_players_get_a_range_only_if_it_could_matter(self):
        self.assertNotIn("range", impact.assess(CALM, False, 1)["positions"]["QB"])
        showers = {**CALM, "rainShare": .25, "unsettledChance": .25}
        self.assertEqual(impact.assess(showers, False, 1)["positions"]["QB"]["level"], 0)
        self.assertGreaterEqual(impact.assess(showers, False, 1)["positions"]["QB"]["range"][1], 9)
        self.assertNotIn("range", impact.assess(showers, False, 8)["positions"]["QB"])


class TrendTest(unittest.TestCase):
    DAY = 86400

    def trend(self, before, after, kickoff_in=1):
        now = 10 * self.DAY
        runs = [(n, {**CALM, **before}) for n in (3, 2)] + [(0, {**CALM, **after})]
        return impact.trend(runs, now + kickoff_in * self.DAY, now)

    def test_worse_better_and_steady(self):
        self.assertEqual(self.trend({}, {"wind": 20, "gust": 30})["direction"], "worse")
        self.assertEqual(self.trend({"rainShare": .8}, {"rainShare": .3})["direction"], "better")
        self.assertEqual(self.trend({}, {})["direction"], "steady")

    def test_harmless_changes_are_steady(self):
        self.assertEqual(self.trend({"wind": 2}, {"wind": 7})["direction"], "steady")

    def test_opposite_changes_are_mixed(self):
        self.assertEqual(self.trend({"rainShare": .6}, {"wind": 17, "gust": 17, "rainShare": .1})["direction"], "mixed")

    def test_colder_is_worse(self):
        result = self.trend({"feels": 24}, {"feels": 4})
        self.assertEqual((result["direction"], result["changes"]), ("worse", ["wind chill down 20°F"]))

    def test_names_the_day_it_compares_with(self):
        self.assertEqual(self.trend({}, {}, kickoff_in=1)["since"], 8 * self.DAY)
        self.assertIsNone(impact.trend([], 0, 0))


class AlertsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sent, self.ratings = [], {"A": 0, "B": 2}
        for target, value in ((mock.patch.object(alerts, "PATH", Path(folder.name) / "data" / "alerts.json"), None),
                              (mock.patch.object(alerts, "_ratings", self.fake_ratings), None),
                              (mock.patch.object(alerts, "post_json", lambda *a: self.sent.append(a)), None)):
            target.start()
            self.addCleanup(target.stop)

    def fake_ratings(self, subscription):
        game = {"id": "g1", "kickoff": 0, "home": {"id": 1, "abbr": "CHI"}, "away": {"id": 2, "abbr": "GB"}}
        return [{"key": f"g1:WR:{n}", "player": {"name": n, "nfl": "GB", "teamId": 2}, "game": game,
                 "level": level, "drop": level * 5, "reasons": ["Wind"]} for n, level in self.ratings.items()], [], {"g1"}

    def save(self, **changes):
        return alerts.save({"channel": "ntfy", "target": "crosswind-test", "minLevel": 2,
                            "leagues": [{"kind": "sleeper", "leagueId": "1", "userId": "2", "name": "L"}], **changes},
                           {"swid": "{X}", "s2": "secret"})

    def test_only_increases_past_the_threshold_are_sent_once(self):
        self.save()
        alerts.check_all()                      # nothing changed since saving
        self.ratings["A"] = 1
        alerts.check_all()                      # worse, but below the threshold
        self.assertEqual(self.sent, [])
        self.ratings["A"] = 3
        alerts.check_all()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("A, GB at CHI", self.sent[0][2]["message"])
        self.assertIn("High (was slight), about 15% fewer points", self.sent[0][2]["message"])
        for level in (1, 3, 2, 3):              # a wobbling forecast stays quiet
            self.ratings["A"] = level
            alerts.check_all()
        self.assertEqual(len(self.sent), 1)

    def test_alerts_include_the_likely_range(self):
        self.save()
        self.ratings["A"] = 3
        with_range = [{**entry, "range": [6, 22]} for entry in self.fake_ratings(None)[0]]
        with mock.patch.object(alerts, "_ratings", lambda s: (with_range, [], {"g1"})):
            alerts.check_all()
        self.assertIn("about 15% fewer points than usual (likely 6 to 22%). ", self.sent[0][2]["message"])

    def test_new_starters_in_bad_weather_are_sent(self):
        self.save()
        self.ratings["C"] = 2
        alerts.check_all()
        self.assertEqual(len(self.sent), 1)

    def test_failed_sends_are_reported_and_retried(self):
        key = self.save()["id"]
        self.ratings["A"] = 3
        with mock.patch.object(alerts, "post_json", side_effect=UpstreamError("ntfy", 500)):
            alerts.check_all()
        self.assertIn("500", alerts.status(key)["lastError"])
        alerts.check_all()
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(alerts.status(key)["lastError"])

    def test_espn_sign_in_is_kept_only_on_request_and_can_be_dropped(self):
        key = self.save()["id"]
        self.assertNotIn("secret", alerts.PATH.read_text())
        self.assertNotIn("secret", json.dumps(self.save(id=key, keepEspn=True)))
        self.assertIn("secret", alerts.PATH.read_text())
        self.assertEqual(stat.S_IMODE(alerts.PATH.stat().st_mode), 0o600)
        alerts.forget_espn(key)
        self.assertNotIn("secret", alerts.PATH.read_text())
        alerts.remove(key)
        self.assertEqual(alerts.status(key), {"on": False})

    def test_pasted_leagues_are_checked_and_trimmed(self):
        league = {"kind": "espn", "leagueId": "77", "teamId": "1", "name": "Work"}
        copy = FantasyTest.pasted(None)
        self.assertNotIn("members", alerts._clean_leagues([{**league, "copy": copy}])[0]["copy"])
        with self.assertRaises(alerts.AlertError):
            alerts._clean_leagues([{**league, "copy": {"id": 1}}])

    def test_bad_settings_are_refused(self):
        bad = ({"channel": "email"}, {"target": "../x"}, {"minLevel": 9}, {"minLevel": None}, {"leagues": []},
               {"leagues": [{"kind": "espn", "leagueId": "1", "teamId": "x"}]},
               {"channel": "discord", "target": "https://example.com/api/webhooks/123456/" + "a" * 30},
               {"channel": "discord", "target": "http://localhost/"})
        for changes in bad:
            with self.assertRaises(alerts.AlertError, msg=changes):
                self.save(**changes)


def model_output(hours, suffix="", **by_field):
    """Raw hourly data where every model agrees, 0 unless given."""
    data = {"time": [h * 3600 for h in range(hours)]}
    for field in weather.AVERAGED + weather.FIRST_ONLY:
        for model in (weather.PRIMARY, *weather.OTHERS):
            data[f"{field}{suffix}_{model}"] = [by_field.get(field, 0)] * hours
    return data


class WeatherTest(unittest.TestCase):
    def hourly(self, n=8):
        flat = {f: [0] * n for f in weather.AVERAGED + weather.FIRST_ONLY}
        return {**flat, "time": [i * 3600 for i in range(n)], "temperature_2m": [60 + i for i in range(n)],
                "precipitation": [i / 10 for i in range(n)]}

    def test_window_starts_in_the_kickoff_hour_and_shifts_precipitation(self):
        blocks = weather.game_blocks(self.hourly(), 2 * 3600 + 25 * 60)
        self.assertEqual([b["temp"] for b in blocks], [62, 63, 64, 65])
        self.assertEqual([b["precip"] for b in blocks], [.3, .4, .5, .6])

    def test_missing_hours_give_no_weather(self):
        self.assertIsNone(weather.game_blocks(self.hourly(), 5 * 3600))
        hourly = self.hourly()
        hourly["wind_speed_10m"][3] = None
        self.assertIsNone(weather.game_blocks(hourly, 2 * 3600))

    def test_wind_chill_and_heat_index_match_the_nws_tables(self):
        self.assertEqual(round(weather.feels_like(20, 20)), 4)
        self.assertEqual(round(weather.feels_like(0, 15)), -19)
        self.assertEqual(round(weather.feels_like(90, 5, 70)), 106)
        self.assertEqual(weather.feels_like(65, 20, 50), 65)

    def test_rain_share_uses_chances_for_forecasts_and_reports_for_measurements(self):
        block = {"time": 0, "temp": 50, "feels": 50, "wind": 5, "windFrom": 0, "gust": 9, "precip": .05,
                 "snow": 0, "chance": .6, "code": 61, "measured": False}
        self.assertEqual(weather.summarize([block] * 4)["rainShare"], .6)
        dry = {**block, "precip": 0, "chance": None, "measured": True}
        wet = {**block, "chance": None, "measured": True}
        self.assertEqual(weather.summarize([wet, wet, wet, dry])["rainShare"], .75)

    def test_snow_is_not_also_counted_as_rain(self):
        block = {"time": 0, "temp": 30, "feels": 20, "wind": 5, "windFrom": 0, "gust": 9,
                 "precip": .1, "snow": .7, "chance": .9, "code": 73, "measured": False}
        s = weather.summarize([block] * 4)
        self.assertEqual((s["rain"], s["snow"], s["rainShare"], s["snowShare"]), (0, 2.8, 0, .9))

    def test_rain_chance_rises_with_agreement_and_fades_with_distance(self):
        for lead in (0, .5, 2, 5, 12):
            chances = [weather.rain_chance(n / 20, lead) for n in range(21)]
            self.assertEqual(chances, sorted(chances))
            self.assertTrue(0 <= chances[0] < chances[-1] <= 1)
        self.assertGreater(weather.rain_chance(1, 0), weather.rain_chance(1, 5))

    def test_blend_copes_with_missing_models(self):
        data = model_output(2, wind_speed_10m=10, wind_gusts_10m=20)
        both = weather.blend(data, 0)
        for model in (weather.PRIMARY, "icon_seamless"):  # abroad, or past ICON's range
            data[f"wind_speed_10m_{model}"] = [None, None]
        self.assertEqual(weather.blend(data, 0)["wind_speed_10m"], both["wind_speed_10m"])
        self.assertEqual(weather.blend(data, 0, needed=("icon_seamless",))["wind_speed_10m"], [None, None])

    def test_airport_readings_replace_only_the_hours_they_cover(self):
        text = ("station,valid,tmpf,relh,drct,sknt,gust,p01i,wxcodes\n"
                "PHL,1970-01-01 02:54,50,90,200,10,20,0.06,RA\n"
                "PHL,1970-01-01 03:54,30,90,200,10,M,0.10,SN\n"
                "PHL,1970-01-01 04:54,M,M,M,M,M,M,M\n")
        readings = weather._parse_readings(text)["PHL"]
        forecast = weather.game_blocks(self.hourly(), 2 * 3600)
        blocks = weather.use_readings(forecast, readings, 2 * 3600)
        self.assertEqual([b["measured"] for b in blocks], [True, True, False, False])
        self.assertEqual((blocks[0]["precip"], round(blocks[0]["gust"])), (.06, 23))
        self.assertEqual(weather.summarize([blocks[1]] * 4)["snowShare"], 1)
        self.assertIsNone(weather.use_readings(None, readings, 2 * 3600))

    def test_refused_airport_requests_are_retried(self):
        replies = [UpstreamError("X", 429), "station,valid,tmpf,relh,drct,sknt,gust,p01i,wxcodes\n"]
        with mock.patch.object(weather, "get_text", side_effect=replies), mock.patch.object(weather.time, "sleep"):
            self.assertEqual(weather._fetch_readings("q"), {})

    def test_history_only_uses_forecasts_already_made(self):
        now = int(time.time())
        kickoff = now + int(2.5 * 86400)
        first = kickoff - kickoff % 3600
        hourly = {}
        for n in range(8):
            hourly |= model_output(6, f"_previous_day{n}" if n else "", temperature_2m=60 + n)
        hourly["time"] = [first + i * 3600 for i in range(6)]
        hourly["wind_speed_10m_previous_day5_icon_seamless"] = None  # one model lacks day 5
        with mock.patch.object(weather, "_fetch_history", return_value=(weather.HISTORY_MODELS, [hourly])), \
             mock.patch.object(weather, "cache", Cache()):
            runs = weather.history([("g", 1.0, 2.0, kickoff, None)])["g"]
            self.assertEqual(weather.history([("old", 1.0, 2.0, now - 3600, None)]), {})
        self.assertEqual([(n, blocks[0]["temp"]) for n, blocks in runs], [(n, 60 + n) for n in (3, 0)])

    def test_history_survives_a_model_that_fails(self):
        def request(host, places, start, end, fields, models):
            if models == ("gem_seamless",):
                raise UpstreamError("Open-Meteo")
            return [{"time": [0], **{f: [1] for f in fields}}]
        with mock.patch.object(weather, "_request", request), mock.patch.object(weather, "cache", Cache()):
            models, series = weather._fetch_history([(1, 2)], None, None, ["precipitation"])
        self.assertEqual(models, ("best_match", "icon_seamless"))
        self.assertEqual(series[0]["precipitation_icon_seamless"], [1])


class FantasyTest(unittest.TestCase):
    def sleeper(self, week, matchups, call=None):
        data = {
            "league/1": {"name": "Home", "season": "2026", "scoring_settings": {"pass_yd": .04, "pass_td": 6, "rec": 0},
                         "roster_positions": ["QB", "SUPER_FLEX", "DEF", "BN", "IR"]},
            "league/1/rosters": [{"roster_id": 4, "owner_id": "8", "co_owners": ["9"],
                                  "players": ["a", "b", "WAS", "c"], "starters": ["b", "0", "WAS"],
                                  "reserve": ["c"], "taxi": None},
                                 {"roster_id": 5, "owner_id": "7", "players": ["d"], "starters": ["d"]}],
            "league/1/users": [{"user_id": "9", "display_name": "me", "metadata": {"team_name": "Mine"}}],
            "league/1/matchups/3": matchups,
            "projections/nfl/regular/2026/3": {
                "a": {"gp": 1, "pass_yd": 250, "pass_td": 2, "rec": 9, "pts_ppr": 99}, "b": {"adp_dd_ppr": 5},
                "K1": {"gp": 1, "pass_yd": 100}, "K2": {"gp": 1, "pass_yd": 200}},
        }
        directory = {k: {"name": k.upper(), "pos": pos, "team": team, "injury": None} for k, pos, team in
                     (("a", "QB", "BUF"), ("b", "QB", "KC"), ("c", "RB", None), ("WAS", "DST", "WAS"),
                      ("d", "WR", "GB"), ("K1", "K", "GB"), ("K2", "K", "SF"), ("K3", "K", None))}
        with mock.patch.object(fantasy, "_sleeper", data.__getitem__), \
             mock.patch.object(fantasy, "sleeper_players", lambda: directory), \
             mock.patch.object(fantasy, "cache", Cache()):
            return call("1", "9", week) if call else fantasy.sleeper_roster("1", "9", week)

    def test_sleeper_uses_the_weekly_lineup(self):
        result = self.sleeper(3, [{"roster_id": 4, "players": ["a", "b", "WAS", "c"], "starters": ["a", "b", "WAS"]}])
        self.assertEqual(result["team"], "Mine")
        self.assertEqual([(p["id"], p["slot"], p["starter"]) for p in result["players"]],
                         [("a", "QB", True), ("b", "SFLX", True), ("WAS", "D/ST", True), ("c", "IR", False)])
        self.assertEqual([p["teamId"] for p in result["players"]], [2, 12, 28, None])

    def test_sleeper_falls_back_to_the_roster_and_keeps_slots_past_a_gap(self):
        for week, matchups in ((3, []), (3, None), (None, None)):
            players = self.sleeper(week, matchups)["players"]
            self.assertEqual([(p["id"], p["slot"]) for p in players],
                             [("b", "QB"), ("WAS", "D/ST"), ("a", "Bench"), ("c", "IR")])

    def test_sleeper_projections_use_the_leagues_scoring(self):
        players = self.sleeper(3, [])["players"]
        self.assertEqual({p["id"]: p["proj"] for p in players}, {"a": 22.0, "b": None, "WAS": None, "c": None})

    def test_sleeper_opponent(self):
        def matchups(a, b):
            return [{"roster_id": 4, "matchup_id": a, "players": ["a"], "starters": ["a"], "players_points": {"a": 7.5}},
                    {"roster_id": 5, "matchup_id": b, "players": ["d"], "starters": ["d"]}]
        result = self.sleeper(3, matchups(1, 1))
        self.assertEqual(result["players"][0]["points"], 7.5)
        self.assertEqual([p["id"] for p in result["opponent"]["players"]], ["d"])
        self.assertIsNone(self.sleeper(3, matchups(1, 2))["opponent"])
        self.assertIsNone(self.sleeper(3, matchups(None, None))["opponent"])

    def test_sleeper_waivers_only_list_slots_the_league_uses(self):
        def call(league, user, week):
            return fantasy.sleeper_waivers(league, week)
        self.assertEqual(self.sleeper(3, [], call), {"positions": ["DST"], "players": []})
        with mock.patch.object(fantasy, "_sleeper_league", return_value={
                "league": {"roster_positions": ["K"], "scoring_settings": {"pass_yd": .1}},
                "rosters": [{"players": ["K9"]}], "projections": {k: {"gp": 1, "pass_yd": y} for k, y in
                                                                 (("K1", 10), ("K2", 20), ("K9", 90))},
                "directory": {k: {"name": k, "pos": "K", "team": "GB", "injury": None} for k in ("K1", "K2", "K9")}}):
            self.assertEqual([p["id"] for p in fantasy.sleeper_waivers("1", 3)["players"]], ["K2", "K1"])

    def test_espn_opponent_in_a_two_week_matchup(self):
        league = {"settings": {"scheduleSettings": {"matchupPeriods": {"14": [14, 15], "15": [16, 17]}}}, "schedule": [
            {"matchupPeriodId": 14, "home": {"teamId": 1}, "away": {"teamId": 2}},
            {"matchupPeriodId": 15, "home": {"teamId": 3}, "away": {"teamId": 1}},
            {"matchupPeriodId": 15, "home": {"teamId": 2}}]}
        find = fantasy._espn_opponent_id
        self.assertEqual([find(league, "1", w) for w in (15, 16, 17, 18)], ["2", "3", "3", None])
        self.assertIsNone(find(league, "2", 16))

    def test_espn_projection_is_for_the_right_week(self):
        def stat_line(source, week, split, total):
            return {"statSourceId": source, "scoringPeriodId": week, "statSplitTypeId": split, "appliedTotal": total}
        player = {"stats": [stat_line(1, 15, 1, 9), stat_line(1, 0, 0, 300), stat_line(0, 16, 1, 0.0), stat_line(1, 16, 1, 12.345)]}
        self.assertEqual((fantasy._espn_stat(player, 16, 1), fantasy._espn_stat(player, 16, 0)), (12.35, 0.0))
        self.assertIsNone(fantasy._espn_stat(player, 17, 1))

    def test_espn_roster_and_own_team(self):
        auth = {"swid": "{ABC}", "s2": "x"}
        league = {"settings": {"name": "Work"}, "teams": [
            {"id": 1, "name": "Mine", "owners": ["{abc}"]}, {"id": 2, "location": "Old", "nickname": "Style"}]}

        def entry(slot, pid, pos, team):
            return {"lineupSlotId": slot, "playerId": pid, "playerPoolEntry": {"player": {
                "fullName": str(pid), "defaultPositionId": pos, "proTeamId": team, "injuryStatus": "ACTIVE"}}}
        rosters = {"teams": [{"id": 1, "roster": {"entries": [
            entry(20, 5, 2, 0), entry(16, -16018, 16, 18), entry(23, 7, 3, 28), entry(0, 9, 1, 8)]}}, {"id": 2}]}
        with mock.patch.object(fantasy, "get_json",
                               lambda url, *a: rosters if "mRoster" in url else league):
            teams = fantasy.espn_league("1", 2026, auth)["teams"]
            result = fantasy.espn_roster("1", "1", 2026, 16, auth)
        self.assertEqual([(t["name"], t["mine"]) for t in teams], [("Mine", True), ("Old Style", False)])
        self.assertEqual([(p["slot"], p["pos"], p["nfl"], p["starter"], p["injury"]) for p in result["players"]],
                         [("QB", "QB", "DET", True, None), ("FLEX", "WR", "WSH", True, None),
                          ("D/ST", "DST", "NO", True, None), ("Bench", "RB", None, False, None)])

    def test_private_league_asks_for_sign_in(self):
        with mock.patch.object(fantasy, "get_json", side_effect=UpstreamError("ESPN", 401)):
            with self.assertRaises(fantasy.FantasyError) as caught:
                fantasy.espn_league("1", 2026, None)
        self.assertEqual(caught.exception.code, "espn_auth")

    def pasted(self, **changes):
        """ESPN's league page, cut down, with the extras a real one has."""
        def side(team, *players):
            return {"teamId": team, "totalPoints": 1, "rosterForCurrentScoringPeriod": {"entries": [
                {"playerId": p, "lineupSlotId": slot, "playerPoolEntry": {"player": {"fullName": "x"}}} for p, slot in players]}}
        return {
            "gameId": 1, "id": 77, "seasonId": 2026, "scoringPeriodId": 16, "members": [{"firstName": "Secret"}],
            "teams": [{"id": 1, "name": "Mine", "owners": ["{SECRET}"]}, {"id": 2, "name": "Rival"}],
            "schedule": [{"matchupPeriodId": 15, "home": side(1, (5, 20), (6, 17), (-16018, 16), (4, 0)), "away": side(2, (8, 17))},
                         {"matchupPeriodId": 14, "home": {"teamId": 2}}],
            "settings": {"name": "Work", "scheduleSettings": {"matchupPeriods": {"14": [15], "15": [16]}},
                         "rosterSettings": {"lineupSlotCounts": {"0": 1, "16": 0, "17": 1}},
                         "scoringSettings": {"scoringItems": [
                             {"statId": 3, "points": .04}, {"statId": 53, "points": .5, "pointsOverrides": {"6": 1.5}}]}},
            **changes}

    def public(self, url, provider, headers):
        self.assertNotIn("Cookie", headers)
        def player(number, pos, stats):
            return {"id": number, "player": {"fullName": f"P{number}", "defaultPositionId": pos, "proTeamId": 9, "stats": [
                {"statSourceId": 1, "statSplitTypeId": 1, "scoringPeriodId": 16, "seasonId": 2026, "appliedTotal": 99, "stats": stats}]}}
        return {"players": [player(4, 1, {"3": 250}), player(5, 4, {"53": 4}), player(6, 5, {"3": 100}),
                            player(8, 5, {"3": 200}), player(9, 5, {"3": 300})]}

    def paste(self, text, expected=None):
        return fantasy.espn_paste(text, 2026, expected)

    def test_pasted_league_keeps_only_what_it_needs(self):
        found = self.paste("Pretty-print " + json.dumps(self.pasted()) + "\n", "77")
        self.assertEqual([t["name"] for t in found["teams"]], ["Mine", "Rival"])
        kept = json.dumps(found["copy"])
        self.assertNotIn("ecret", kept.replace("SECRET", "Secret"))
        self.assertEqual(fantasy.trim_league(json.loads(kept)), found["copy"])

    def test_pasted_roster_is_scored_with_the_leagues_rules(self):
        copy = self.paste(json.dumps(self.pasted()))["copy"]
        with mock.patch.object(fantasy, "get_json", self.public), mock.patch.object(fantasy, "cache", Cache()):
            result = fantasy.pasted_roster(copy, "1", 2026, 16)
            waivers = fantasy.pasted_waivers(copy, 2026, 16)
        self.assertEqual([(p["name"], p["slot"], p["proj"]) for p in result["players"]],
                         [("P4", "QB", 10.0), ("Unknown player", "D/ST", None), ("P6", "K", 4.0), ("P5", "Bench", 6.0)])
        self.assertEqual((result["opponent"]["team"], len(result["opponent"]["players"])), ("Rival", 1))
        self.assertEqual((waivers["positions"], [p["id"] for p in waivers["players"] if p["pos"] == "K"]), (["K"], ["9"]))

    def test_bad_pastes_explain_what_to_do(self):
        page = json.dumps(self.pasted())
        for text, words in (("hello", "isn't ESPN's league data"), (page[:-200], "missing"), ("{}", "missing"),
                            ('{"messages": ["You are not authorized to view this League."]}', "sign in at"),
                            ('{"messages": ["Not Found"]}', "couldn't find"),
                            (json.dumps(self.pasted(id=78)), "different league"),
                            (json.dumps(self.pasted(seasonId=2025)), "2025 season"),
                            (json.dumps(self.pasted(gameId=2)), "isn't a fantasy football"),
                            (json.dumps(self.pasted(schedule=[])), "no lineups"),
                            (json.dumps(self.pasted(teams=None)), "missing")):
            with self.assertRaisesRegex(fantasy.FantasyError, words):
                self.paste(text, "77")

    def test_credentials(self):
        swid = "abcdef01-2345-6789-abcd-ef0123456789"
        for given in (swid, f"{{{swid}}}", f"%7B{swid}%7D"):
            self.assertEqual(fantasy.espn_credentials(given, "A" * 30)["swid"], f"{{{swid.upper()}}}")
        self.assertEqual(fantasy.espn_credentials(swid, "AE+/=" * 6)["s2"], "AE%2B%2F%3D" * 6)
        for bad in ("A%" * 20 + "\r\nX: 1", "A%" * 20 + "; other=1", "short"):
            with self.assertRaises(fantasy.FantasyError):
                fantasy.espn_credentials(swid, bad)

    def test_only_this_seasons_football_leagues_are_found(self):
        def pref(game, season):
            return {"metaData": {"entry": {"gameId": game, "seasonId": season, "entryId": 3,
                                           "groups": [{"groupId": game * season, "groupName": "L"}]}}}
        fan = {"preferences": [pref(1, 2026), pref(2, 2026), pref(1, 2025), {"metaData": None}, {}]}
        self.assertEqual(fantasy.parse_fan_leagues(fan, 2026),
                         [{"leagueId": "2026", "teamId": "3", "name": "L"}])


class CacheTest(unittest.TestCase):
    def test_serves_the_old_value_when_a_refresh_fails(self):
        cache = Cache()
        cache.get("k", 60, lambda: 1)
        self.assertEqual(cache.get("k", 0, mock.Mock(side_effect=UpstreamError("X"))), 1)
        with self.assertRaises(UpstreamError):
            cache.get("new", 60, mock.Mock(side_effect=UpstreamError("X")))


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def call(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        connection.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response, data

    def test_serves_only_listed_files(self):
        self.assertEqual(self.call("GET", "/")[0].status, 200)
        for path in ("/../server.py", "/server.py", "/static/index.html", "/.cache/sleeper_players.json"):
            self.assertEqual(self.call("GET", path)[0].status, 404)

    def test_home_screen_files_are_served(self):
        manifest = json.loads(self.call("GET", "/app.webmanifest")[1])
        page = self.call("GET", "/")[1].decode()
        for path in [i["src"] for i in manifest["icons"]] + ["/icon-apple.png"]:
            response, data = self.call("GET", path)
            self.assertEqual((response.headers["Content-Type"], data[:4]), ("image/png", b"\x89PNG"), path)
        self.assertIn('href="/app.webmanifest"', page)
        self.assertIn('href="/icon-apple.png"', page)

    def test_rejects_bad_input(self):
        for path in ("/api/week?type=2&week=99", "/api/week?type=x&week=1", "/api/sleeper/leagues"):
            self.assertEqual(self.call("GET", path)[0].status, 400)
        self.assertEqual(self.call("POST", "/api/espn/login", "{}", Content_Type="text/plain")[0].status, 415)
        self.assertEqual(self.call("POST", "/api/espn/login", "[]", Content_Type="application/json")[0].status, 400)

    def test_only_pastes_may_be_large(self):
        big = json.dumps({"text": "x" * 1_500_000})
        with mock.patch("crosswind.nfl.season", return_value=2026):
            self.assertEqual(self.call("POST", "/api/espn/paste", big, Content_Type="application/json")[0].status, 400)
        response, _ = self.call("POST", "/api/espn/pasted/roster", json.dumps({"team": "1", "week": 16, "copy": "x"}),
                                Content_Type="application/json")
        self.assertEqual(response.status, 400)
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        connection.putrequest("POST", "/api/alerts/save")
        connection.putheader("Content-Length", str(len(big)))
        connection.endheaders()
        self.assertEqual(connection.getresponse().status, 413)
        connection.close()

    def test_vercel_shares_game_weather_and_has_no_alerts(self):
        alert = ("POST", "/api/alerts/status", '{"id": "x"}')
        with mock.patch("crosswind.nfl.week_view", return_value={"games": []}):
            response, data = self.call("GET", "/api/week")
            self.assertEqual((response.headers["Cache-Control"], json.loads(data)["alerts"]), ("no-store", True))
            self.assertEqual(self.call(*alert, Content_Type="application/json")[0].status, 200)
            with mock.patch.object(server, "ON_VERCEL", True):
                response, data = self.call("GET", "/api/week")
                self.assertIn("s-maxage=60", response.headers["Cache-Control"])
                self.assertFalse(json.loads(data)["alerts"])
                self.assertEqual(self.call(*alert, Content_Type="application/json")[0].status, 404)
                for path in ("/api/week?week=x", "/api/espn/status"):  # errors and personal answers
                    self.assertEqual(self.call("GET", path)[0].headers["Cache-Control"], "no-store")
                for found, header in (({}, "no-store"), ({"g": 1}, "s-maxage=1800")):
                    with mock.patch("crosswind.nfl.trends", return_value=found):
                        self.assertIn(header, self.call("GET", "/api/trends")[0].headers["Cache-Control"])
                broken = {"games": [{"weather": {"status": "error"}}]}
                with mock.patch("crosswind.nfl.week_view", return_value=broken):
                    self.assertEqual(self.call("GET", "/api/week")[0].headers["Cache-Control"], "no-store")
                connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
                kept = []
                for path in ("/api/week", "/app.js"):  # one connection, as browsers do
                    connection.request("GET", path)
                    response = connection.getresponse()
                    response.read()
                    kept.append(response.headers["Cache-Control"])
                connection.close()
                self.assertEqual(kept[1], "no-cache")

    def test_espn_sign_in_round_trip(self):
        body = json.dumps({"swid": "abcdef01-2345-6789-abcd-ef0123456789", "s2": "B" * 40})
        with mock.patch.object(fantasy, "espn_my_leagues", return_value=[]), \
             mock.patch("crosswind.nfl.season", return_value=2026):
            response, data = self.call("POST", "/api/espn/login", body, Content_Type="application/json")
        old, cookie = response.headers.get_all("Set-Cookie")
        self.assertIn("Path=/api/espn; Max-Age=0", old)
        self.assertIn("HttpOnly; SameSite=Strict", cookie)
        self.assertNotIn(b"BBBB", data)
        _, data = self.call("GET", "/api/espn/status", Cookie=cookie.split(";")[0])
        self.assertTrue(json.loads(data)["signedIn"])
        _, data = self.call("GET", "/api/espn/status", Cookie="crosswind_espn=garbage")
        self.assertFalse(json.loads(data)["signedIn"])


if __name__ == "__main__":
    unittest.main()
