# Refitting the model

These scripts produced `crosswind/calibration.json`. The site doesn't need them;
rerun them between seasons to learn from new games. They need `numpy`, and take
about 15 minutes, mostly downloads.

From an empty working folder, with these scripts in a subfolder called `code`:

    mkdir raw obs fc
    curl -L -o raw/games.csv https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv
    bash code/get_stats.sh      # player stats; edit the list of years (2010 onward)
    python3 code/get_obs.py     # airport readings
    python3 code/get_fc.py      # past forecasts, for the accuracy test
    python3 code/data.py        # joins games, scoring and weather
    python3 code/fit.py         # weather effects, and the tests on unseen seasons
    python3 code/fceval.py      # forecast accuracy; writes calibration.json
    python3 code/get_fc7.py MODEL START END   # week-ahead forecasts, once per model and season
    python3 code/range.py       # likely ranges; writes calibration_range.json, the final file

Seasons are written into the scripts, so update those years when adding one.
Copy `calibration_range.json` over `crosswind/calibration.json` when done.
