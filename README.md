# Crosswind

Wind, rain, snow and temperature for every NFL game, how each forecast is
changing, and which players on your Sleeper and ESPN fantasy teams it could
affect. For each league it also shows your opponent, projections, and available
kickers and defenses with good conditions.

## Run it

    python3 server.py

Then open http://localhost:8000. It needs Python 3.11 or newer and nothing else.
Use `--port` to change the port.

## Connecting accounts

- **Sleeper:** enter your username. Sleeper's league data is public.
- **ESPN, public league:** enter the league ID or paste the league's address, then pick your team.
- **ESPN, private league:** enter the league ID, then follow the link it gives you
  in a browser signed in to ESPN. Copy the whole page and paste it back. Crosswind
  never sees your ESPN sign-in. It keeps only rosters, matchups and scoring rules,
  in your browser. Projections, injuries and points come from ESPN's public player
  feed, scored with your league's rules. Paste again when a lineup changes.
- **ESPN, with cookies:** to skip pasting, you can give it the `SWID` and `espn_s2`
  cookies from a browser where you're signed in. Treat them like a password. They
  are kept in an HttpOnly cookie in your browser and passed to ESPN on each
  request. The server keeps a copy only if you turn that on under Alerts.

Everything is read-only. League choices are saved in the browser.

## On a phone

Open the site and add it to your home screen: Share, then Add to Home Screen, in
Safari, or the menu, then Add to Home screen, in Chrome. It then opens full screen
from its own icon. On an iPhone, the icon keeps its own list of leagues, separate
from Safari's.

## Projections and matchups

Projections are Sleeper's and ESPN's own, under your league's scoring. They are
not adjusted for weather. A team's total uses real points for finished games,
the larger of points and projection for games in progress, and the projection
for the rest.

## Alerts

Under My roster, choose Alerts to get a message through [ntfy](https://ntfy.sh)
or a Discord webhook when a starter's rating gets worse before kickoff. The
server checks every 15 minutes, so **it has to be running**. A rating that
bounces around is reported once, not every time.

Alert settings are saved in `data/alerts.json`, readable only by your account on
this computer. Player names and ratings pass through ntfy or Discord. Pasted
ESPN leagues are watched with the lineup you last pasted, and a copy of it is saved
there. Private leagues connected with cookies can only be watched if you let the
server keep your ESPN sign-in.
Turning alerts off, or removing the saved ESPN sign-in, deletes that copy.

## How impact is decided

Ratings are the drop in fantasy points to expect, compared with the same player
in calm weather: **Slight** from 5%, **Moderate** from 9%, **High** from 14%.

They come from about 2,900 open-air games, 2010 to 2025. The weather is what the
nearest airport measured during each game. Each team's PPR points at a position
were compared with its other games that season, adjusted for opponent, home
field and time of year, with dome games as a control. The effects add up:

| | QB | WR | TE | K |
| --- | --- | --- | --- | --- |
| Each 10 mph of average wind above 5 | -7% | -6% | -7% | -8% |
| Rain all game | -16% | -15% | -11% | -5% |
| Snow all game | none found | -9% | -2% | -17% |
| Each 10°F of wind chill below 20 | -8% | -4% | -5% | -4% |

How long it rains predicts scoring better than how much falls. Running backs and
defenses showed no effect that held up from season to season, so they are never
marked. Neither did heat. Snow is the least certain: only about 70 games had any.

To check that this works on games it hasn't seen, each season was predicted
from the other fifteen:

| Predicted drop | QB actual | WR actual | TE actual | K actual |
| --- | --- | --- | --- | --- |
| 5-9% | 6% | 5% | 6% | 7% |
| 9-14% | 10% | 9% | 10% | 9% |
| Over 14% | 17% | 19% | 13% | 21% |

The first 15 weeks of 2026 were kept out of the fitting entirely. Predictions of
about 20% for QBs and 18% for WRs came in at 26% and 17%, give or take 9 points.
These are averages: one game can land far from them.

### Likely ranges

Before kickoff each drop comes with a range, such as "QB -6% (3-11)". It shows
where the drop should land as the forecast firms up, based on how far the weather
has strayed from forecasts made that many days ahead. It aims to hold 8 times in
10. Learned on 2025 and checked on 2026 for QBs and kickers, using four-hour
windows at 12 airports, the ranges for rated weather held 77-91% of the time in
every group of 40 or more windows. The weak spot is severe weather five days out:
for QB drops over 14% it held only 62%, though that was just 21 windows. Ranges
narrow as hours are measured and disappear once a game is over.

The range covers the weather only. How a player does on the day varies far more.

The numbers live in `crosswind/calibration.json`, and the scripts that made them
are in `calibration/`.

Games under a roof count as unaffected.
Retractable roofs are assumed closed, because no feed used here says which it will be.

## Data

Schedules, ESPN rosters and both services' projections come from undocumented
endpoints, which can change without notice.

Forecasts blend five models from Open-Meteo (free for non-commercial use): the US
National Blend of Models, ECMWF, ICON, GEM and the local best match. They are
corrected for how far those models missed at 12 airports near stadiums. Checked on
2026 after learning from 2025, the correction removed a bias of about 1.4 mph in
wind, and rain chances matched how often it rained: hours given 43% had rain 46%
of the time. Accuracy falls with distance. The typical wind error is 2.2 mph on
game day and 3.1 mph five days out.

Once a US game starts, readings from the nearest airport replace the forecast.
They come from the Iowa Environmental Mesonet. Forecasts reach about two weeks
ahead, and forecast changes are available for the five days before kickoff.

## Hosting it on Vercel

Import the repository and deploy. `vercel.json` has the settings, and
`api/index.py` connects Vercel to the same code. Leave the project's Root
Directory empty. Everything works except **alerts**, which need a server that
stays on, so the Alerts button is hidden there. Anyone with the address can use
the site, but leagues are saved in each visitor's own browser.

## Hosting it for others

The server listens only on your own computer by default. Before exposing it, put
it behind an HTTPS proxy that sets `X-Forwarded-Proto: https`, since ESPN cookies
pass through it.

## Tests

    python3 -m unittest discover -s tests

## Font

Archivo, by the Archivo Project Authors, under the SIL Open Font License in
`static/archivo-OFL.txt`.
