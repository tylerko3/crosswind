const $ = (selector) => document.querySelector(selector);
const main = $("#main");
const LEVELS = ["No impact", "Slight", "Moderate", "High"];
const REFRESH_MS = 5 * 60 * 1000;

/** Builds an element. Text always goes in as text, never as HTML. */
function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props ?? {})) {
    if (value == null || value === false) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? "" : value);
  }
  el.append(...children.flat(3).filter((c) => c != null && c !== false && c !== ""));
  return el;
}

class ApiError extends Error {
  constructor(message, code) { super(message); this.code = code; }
}

async function api(path, params = {}, body) {
  const query = new URLSearchParams(Object.entries(params).filter(([, v]) => v != null));
  const options = body && {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  let response, data;
  try {
    response = await fetch(`/api/${path}${query.size ? `?${query}` : ""}`, options);
    data = await response.json();
  } catch {
    throw new ApiError("Can't reach the Crosswind server. Check that it's still running.");
  }
  if (!response.ok) throw new ApiError(data.error, data.code);
  return data;
}

// --- State -----------------------------------------------------------------

const STORE = "crosswind.leagues";
const state = {
  view: "games", week: null, data: null, error: null, trends: {},
  gameFilter: "all", playerFilter: "all",
  leagues: loadLeagues(), rosters: new Map(), waivers: new Map(),
  tabs: new Map(), // league key -> "mine", "opponent" or "waivers"
  openHistory: new Set(), // games whose earlier forecasts are expanded
};
let request = 0;

function loadLeagues() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORE));
    return Array.isArray(saved) ? saved.filter((l) => l?.kind && l.leagueId) : [];
  } catch { return []; }
}
function saveLeagues() {
  try { localStorage.setItem(STORE, JSON.stringify(state.leagues)); } catch { /* storage is off */ }
}
const leagueKey = (l) => `${l.kind}:${l.leagueId}:${l.teamId ?? l.userId}`;

/** Puts a newly pasted copy on every team already added from that league. */
function refreshCopies(leagueId, copy) {
  const same = state.leagues.filter((l) => l.kind === "espn" && l.leagueId === leagueId);
  if (!same.length) return false;
  for (const league of same) Object.assign(league, { copy, copiedAt: Date.now() });
  saveLeagues();
  loadRosters();
  syncAlerts();
  return true;
}

function addLeagues(leagues) {
  const known = new Set(state.leagues.map(leagueKey));
  const fresh = leagues.filter((l) => !known.has(leagueKey(l)));
  state.leagues.push(...fresh);
  saveLeagues();
  renderLinked();
  loadRosters();
  if (fresh.length) syncAlerts();
  return fresh.length;
}

// --- Formatting ------------------------------------------------------------

const formatter = (options) => new Intl.DateTimeFormat(undefined, options);
const dayFormat = formatter({ weekday: "long", month: "long", day: "numeric" });
const timeFormat = formatter({ hour: "numeric", minute: "2-digit", timeZoneName: "short" });
const shortFormat = formatter({ weekday: "short", hour: "numeric", minute: "2-digit" });
const hourFormat = formatter({ hour: "numeric" });
const weekdayFormat = formatter({ weekday: "long" });
const weekdayShort = formatter({ weekday: "short" });
const date = (seconds) => new Date(seconds * 1000);
const COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
const compass = (degrees) => COMPASS[Math.round(degrees / 45) % 8];
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const list = (items) => new Intl.ListFormat("en", { type: "conjunction" }).format(items);
const hundredths = (n) => Math.round(n * 100) / 100;
const rainIn = (x) => hundredths(Math.max(0, x.precip - x.snow / 7)); // the rest fell as snow

function windArrow(from) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 20 20");
  svg.setAttribute("class", "arrow");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", "M10 17V3M4.5 8.5 10 3l5.5 5.5");
  path.setAttribute("transform", `rotate(${(from + 180) % 360} 10 10)`); // points where it blows to
  svg.append(path);
  return svg;
}

const levelTag = (level, prefix = "") =>
  h("span", { class: `tag l${level}` }, prefix ? `${prefix} ${LEVELS[level].toLowerCase()}` : LEVELS[level]);

const ROOFS = {
  dome: "Indoor stadium",
  retractable: "Retractable roof, assumed closed",
  canopy: "Covered stadium with open sides",
};

const percent = (share) => `${Math.round(share * 100)}%`;

function precipText(s) {
  const chance = s.chance == null ? "" : `, up to ${percent(s.chance)} chance`;
  if (s.snow >= 0.1) return [`${s.snow.toFixed(1)} in`, `snow${chance}`];
  if (s.rain >= 0.01) return [`${s.rain.toFixed(2)} in`, `rain${chance}`];
  return s.chance >= 0.2 ? [percent(s.chance), "chance of precipitation"] : ["Dry", ""];
}

// --- Games view --------------------------------------------------------------

function conditions(game) {
  const { status, summary: s } = game.weather;
  if (status === "indoor") return h("p", { class: "note" }, "Indoor stadium. Weather won't be a factor.");
  if (status === "too_far") return h("p", { class: "note" }, "Forecasts open about two weeks before kickoff.");
  if (status !== "ok") return h("p", { class: "note" }, "Weather isn't available for this game right now.");

  const [amount, kind] = precipText(s);
  const readings = h("div", { class: "now" },
    h("div", {}, h("strong", {}, s.windFrom != null && windArrow(s.windFrom), `${Math.round(s.wind)} mph `),
      h("span", {}, [s.windFrom != null && `from ${compass(s.windFrom)}`, `gusts ${Math.round(s.gust)}`].filter(Boolean).join(", "))),
    h("div", {}, h("strong", {}, `${amount} `), h("span", {}, kind)),
    h("div", {}, h("strong", {}, `${Math.round(s.temp)}°F `),
      Math.abs(s.temp - s.feels) >= 5 && h("span", {}, `feels ${Math.round(s.feels)}°`)));

  const notes = [];
  if (s.measured) {
    notes.push(`${s.measured < game.weather.hours.length ? "Measured so far" : "Measured"} at ${game.airport} airport.`);
  }
  if (game.state === "pre" && game.kickoff - Date.now() / 1000 > 5 * 86400) {
    notes.push("More than five days out, so expect this to change.");
  }
  if (game.roof !== "open") {
    let note = `${ROOFS[game.roof]}. These are the conditions outside.`;
    if (game.roof === "retractable" && game.impact.levelIfOpen >= 1) {
      note += ` Impact would be ${LEVELS[game.impact.levelIfOpen].toLowerCase()} if it's open.`;
    }
    notes.push(note);
  } else if (s.thunder) {
    notes.push("Thunderstorms possible, which can delay a game.");
  }
  return h("div", {}, readings, notes.map((n) => h("p", { class: "note" }, n)), effects(game), trendInfo(game));
}

/** One line per impact level, worst first: "Moderate  WR −12%, K −9%". */
function effects(game) {
  const positions = Object.entries(game.impact.positions);
  const lines = [3, 2, 1].map((level) => {
    const hit = positions.filter(([, p]) => p.level === level).sort(([, a], [, b]) => b.drop - a.drop);
    return hit.length > 0 && h("li", {}, levelTag(level),
      h("span", {}, hit.map(([name, p], i) => [i > 0 && ", ", h("span", { class: "hit" }, `${name} −${p.drop}%`,
        p.range && h("span", { class: "range" }, ` (${p.range[0]}–${p.range[1]})`))])));
  });
  if (positions.some(([, p]) => p.range && p.level)) {
    lines.push(h("li", { class: "note" }, "In brackets: the likely range, depending on how the weather turns out."));
  }
  const upside = positions.filter(([, p]) => p.range && !p.level).sort(([, a], [, b]) => b.range[1] - a.range[1]);
  if (upside.length) {
    lines.push(h("li", { class: "note" },
      `Could still reach ${upside.map(([name, p]) => `${name} −${p.range[1]}%`).join(", ")} if the weather turns.`));
  }
  if (!lines.some(Boolean)) {
    return game.roof === "open" && h("p", { class: "note" }, "No meaningful fantasy impact.");
  }
  return h("ul", { class: "effects" }, lines);
}

const TRENDS = {
  worse: ["Getting worse", "l2"], better: ["Improving", "up"], mixed: ["Changing", ""], steady: ["Steady", ""],
};

/** How this game's forecast has moved, with the earlier forecasts on request. */
function trendInfo(game) {
  const trend = state.trends[game.id];
  if (!trend || game.roof !== "open" || game.state !== "pre") return null;
  const parts = [];
  if (trend.direction) {
    const [label, style] = TRENDS[trend.direction];
    const since = `since ${weekdayFormat.format(date(trend.since))}`;
    const text = trend.changes.length ? list(trend.changes) : "little change";
    parts.push(h("p", { class: "trend" }, h("span", { class: `tag ${style}` }, label),
      h("span", {}, `${text[0].toUpperCase()}${text.slice(1)} ${since}`)));
  }
  const columns = trend.points;
  const row = (label, text) => h("tr", {}, h("th", { scope: "row" }, label), columns.map((c) => h("td", {}, text(c))));
  parts.push(h("details", {
    class: "history", open: state.openHistory.has(game.id),
    ontoggle: (e) => state.openHistory[e.target.open ? "add" : "delete"](game.id),
  }, h("summary", {}, "Earlier forecasts"),
  h("table", { class: "hours" },
    h("thead", {}, h("tr", {}, h("td"), columns.map((c) =>
      h("th", { scope: "col" }, c.now ? "Now" : weekdayShort.format(date(c.asOf)))))),
    h("tbody", {},
      row("Wind", (c) => Math.round(c.wind)),
      row("Gusts", (c) => Math.round(c.gust)),
      row("Rain", (c) => percent(c.rainShare)),
      columns.some((c) => c.snowShare >= 0.05) && row("Snow", (c) => percent(c.snowShare)),
      row("Temp", (c) => `${Math.round(c.temp)}°`))),
  h("p", { class: "hint" }, "What each day's forecast said about this game, with average wind in mph and the chance of rain. This table uses only some of our weather models, so “Now” can differ a little from the figures above.")));
  return parts.length ? h("div", { class: "trends" }, parts) : null;
}

const step = (value, ...marks) => marks.filter((m) => value >= m).length;

function hourTable(game) {
  const { hours } = game.weather;
  if (!hours) return null;
  const open = game.roof === "open";
  const row = (label, text, level) => h("tr", {}, h("th", { scope: "row" }, label), hours.map((hour) => {
    const n = open && level ? level(hour) : 0;
    return h("td", { class: n ? `l${n}` : null }, text(hour));
  }));
  return h("table", { class: "hours", "aria-label": "Hour by hour from kickoff" },
    h("thead", {}, h("tr", {}, h("td"), hours.map((x) => h("th", { scope: "col" }, hourFormat.format(date(x.time)))))),
    h("tbody", {},
      row("Wind", (x) => `${Math.round(x.wind)} mph`, (x) => step(Math.round(x.wind), 12, 17, 23)),
      row("Gusts", (x) => `${Math.round(x.gust)} mph`, (x) => step(Math.round(x.gust), 22, 30, 40)),
      hours.some((x) => x.chance != null)
        && row("Chance", (x) => (x.chance == null ? "–" : percent(x.chance)), (x) => step(x.chance ?? 0, 0.4, 0.7)),
      row("Rain", (x) => `${rainIn(x) || 0} in`, (x) => (x.measured ? step(rainIn(x), 0.01, 0.1) : 0)),
      hours.some((x) => x.snow >= 0.05)
        && row("Snow", (x) => `${x.snow.toFixed(1)} in`, (x) => step(x.snow, 0.05, 0.4, 1)),
      row("Temp", (x) => `${Math.round(x.temp)}°`)));
}

function gameCard(game) {
  const side = (team) => {
    const swatch = h("i");
    if (/^[0-9a-f]{6}$/i.test(team.color ?? "")) swatch.style.background = `#${team.color}`;
    return h("div", { class: "side" }, swatch, h("span", {}, team.name), team.score != null && h("b", {}, team.score));
  };
  const when = game.called || game.state !== "pre" ? game.status
    : game.timeTbd ? "Time to be announced" : timeFormat.format(date(game.kickoff));
  return h("article", { class: "game", "aria-label": `${game.away.name} at ${game.home.name}` },
    h("div", {}, side(game.away), side(game.home),
      h("p", { class: "meta" }, when, h("br"), game.venue, h("br"), game.city)),
    conditions(game), hourTable(game));
}

const GAME_FILTERS = {
  all: ["All games", () => true],
  impact: ["Affected", (g) => g.impact.level > 0],
  outdoor: ["Outdoor", (g) => g.roof === "open"],
};

function segments(options, current, label, choose, prefix = "") {
  return h("div", { class: "segments", role: "group", "aria-label": label },
    Object.entries(options).map(([key, [text]]) => h("button", {
      type: "button", "aria-pressed": String(key === current), "data-key": prefix + key, onclick: () => choose(key),
    }, text)));
}

function weekLabel() {
  const { type, week } = state.data.selected;
  return state.data.weeks.find((w) => w.type === type && w.week === week)?.label ?? `Week ${week}`;
}

function gamesView() {
  const { games } = state.data;
  const affected = games.filter((g) => g.impact.level > 0).length;
  const serious = games.filter((g) => g.impact.level > 1).length;
  const known = games.filter((g) => ["ok", "indoor"].includes(g.weather.status)).length;
  let summary = `${affected} of ${plural(games.length, "game")} could be affected by weather`;
  if (serious) summary += `, ${serious} at a moderate or high level`;
  if (!games.length) summary = "No games are scheduled yet.";
  else if (!known) summary = "Forecasts aren't available for these games yet.";
  else summary += ".";

  const shown = games.filter(GAME_FILTERS[state.gameFilter][1]);
  const parts = [h("div", { class: "intro" },
    h("div", {}, h("h1", {}, `${weekLabel()} game weather`), h("p", { class: "sub" }, summary)),
    segments(GAME_FILTERS, state.gameFilter, "Filter games", (key) => { state.gameFilter = key; render(); }))];

  let day = "";
  for (const game of shown) {
    const label = dayFormat.format(date(game.kickoff));
    if (label !== day) parts.push(h("h2", { class: "day" }, (day = label)));
    parts.push(gameCard(game));
  }
  if (!shown.length && games.length) {
    parts.push(h("div", { class: "empty" }, h("h2", {}, "No games match this filter"),
      h("p", {}, "Choose “All games” to see the full week.")));
  }
  return parts;
}

// --- Roster view -------------------------------------------------------------

const POSITIONLESS = { level: 0, drop: 0, reasons: [] };

/** Joins a fantasy player to this week's game and its impact for them. */
function outlook(player) {
  const game = state.data.games.find((g) => g.home.id === player.teamId || g.away.id === player.teamId);
  return { player, game, impact: game?.impact.positions[player.pos] ?? POSITIONLESS };
}

function verdict({ player, game, impact }) {
  const plain = (text) => h("div", { class: "verdict" }, h("span", { class: "note" }, text));
  if (!player.teamId) return plain("Not on an NFL team");
  if (!game) return plain(state.data.selected.type === 2 ? "Bye week" : "Not playing this round");
  const { status, summary } = game.weather;
  if (game.called) return plain(game.status);
  if (status === "indoor") return plain("Indoors");
  if (status === "too_far") return plain("No forecast yet");
  if (status !== "ok") return plain("Weather unavailable");
  if (game.roof === "retractable") {
    return plain(game.impact.levelIfOpen > 0
      ? `Retractable roof. Outside: ${game.impact.outlook.toLowerCase()}` : "Retractable roof");
  }
  if (game.roof === "canopy") return plain("Covered stadium");
  if (!impact.level) {
    return plain(`No impact expected. ${Math.round(summary.temp)}°F, wind ${Math.round(summary.wind)} mph${
      impact.range ? `. Could reach −${impact.range[1]}% if the weather turns` : ""}`);
  }
  return h("div", { class: "verdict" },
    h("span", {}, levelTag(impact.level), ` About ${impact.drop}% fewer points than usual`),
    impact.range && h("span", { class: "note" }, `Likely ${impact.range[0]}–${impact.range[1]}%, depending on how the weather turns out`),
    impact.reasons.map((reason) => h("span", {}, reason)));
}

const points = (n) => n.toFixed(1);

/** What a player is worth to the matchup total: real points once the game is
 *  over, the larger of points and projection while it's on, and the
 *  projection before that. */
function expected({ player, game }) {
  if (game?.state === "post") return player.points ?? 0;
  if (game?.state === "in") return Math.max(player.points ?? 0, player.proj ?? 0);
  return player.proj ?? 0;
}

function scoreCell({ player, game }) {
  const started = game && game.state !== "pre" && player.points != null;
  if (started) {
    return h("div", { class: "score" }, points(player.points),
      h("small", {}, player.proj == null ? "points" : `proj ${points(player.proj)}`));
  }
  return h("div", { class: "score" }, player.proj == null ? "–" : points(player.proj), h("small", {}, "projected"));
}

function matchupCell({ player, game }) {
  if (!game) return h("div");
  const home = game.home.id === player.teamId;
  return h("div", {}, `${home ? "vs" : "at"} ${(home ? game.away : game.home).abbr}`,
    h("small", {}, game.state === "pre" && !game.called && !game.timeTbd
      ? shortFormat.format(date(game.kickoff)) : game.status));
}

function playerRow(entry) {
  const { player } = entry;
  const pos = player.pos === "DST" ? "D/ST" : player.pos;
  return h("li", { class: "player" },
    h("span", { class: "slot" }, player.slot),
    h("div", {}, h("span", { class: "name" }, player.name),
      h("small", {}, [pos, player.nfl ?? "Free agent"].filter(Boolean).join(", "),
        player.injury && h("span", { class: "hurt" }, `, ${player.injury}`))),
    matchupCell(entry), scoreCell(entry), verdict(entry));
}

const isAffected = (entry) => entry.impact.level > 0;
const PLAYER_FILTERS = { all: ["All players"], affected: ["Affected"] };

/** A fantasy team's players joined to their games, with the numbers shown above them. */
function evaluate(team) {
  const everyone = team.players.map(outlook);
  const starters = everyone.filter((e) => e.player.starter);
  return {
    everyone,
    hurt: starters.filter((e) => e.impact.level > 0 && e.game.state !== "post" && !e.game.called),
    total: starters.reduce((sum, e) => sum + expected(e), 0),
    projected: starters.some((e) => e.player.proj != null),
    finished: starters.length > 0 && starters.every((e) => !e.game || e.game.state === "post"),
  };
}

function matchupSummary(roster) {
  const mine = evaluate(roster);
  const theirs = roster.opponent && evaluate(roster.opponent);
  const side = (label, team) => h("div", {},
    h("span", { class: "who" }, label),
    (team.projected || team.finished) && h("strong", {}, points(team.total), h("span", {}, team.finished ? " final" : " projected")),
    h("small", {}, team.finished ? "All games finished" : team.hurt.length
      ? `${plural(team.hurt.length, "starter")} could be hurt by weather` : "No starters hurt by weather"));
  return h("div", { class: "matchup" }, side(roster.team, mine),
    theirs ? side(roster.opponent.team, theirs)
      : state.data.selected.type === 2 && h("div", {}, h("span", { class: "note" }, "No opponent this week")));
}

function playerList(team, emptyText) {
  const { everyone } = evaluate(team);
  const shown = state.playerFilter === "affected" ? everyone.filter(isAffected) : everyone;
  if (!shown.length) return [h("p", { class: "note pad" }, everyone.length ? "Nobody on this roster is affected." : emptyText)];
  return [["Starters", true], ["Bench", false]].flatMap(([title, starter]) => {
    const group = shown.filter((e) => e.player.starter === starter);
    return group.length ? [h("h3", { class: "group" }, title), h("ul", { class: "players" }, group.map(playerRow))] : [];
  });
}

// --- Kickers and defenses available in the league ---

const UNAVAILABLE = new Set(["Out", "IR", "PUP", "Suspended", "Doubtful"]);

function waiverPanel(league, roster) {
  const found = state.waivers.get(leagueKey(league));
  if (!found) return [h("p", { class: "note pad" }, "Loading available players…")];
  if (found.error) return [h("p", { class: "fail pad" }, found.error.message)];
  const { positions, players } = found.data;
  if (!positions.length) return [h("p", { class: "note pad" }, "This league doesn't start a kicker or defense.")];
  const mine = roster.players.map(outlook);
  return positions.flatMap((pos) => {
    const name = pos === "K" ? "Kickers" : "Defenses";
    const current = mine.find((e) => e.player.starter && e.player.pos === pos);
    // Only games that can still be played and where weather won't get in the way.
    const picks = players.filter((p) => p.pos === pos && !UNAVAILABLE.has(p.injury)).map(outlook)
      .filter((e) => e.game?.state === "pre" && !e.game.called && e.game.weather.status !== "error" && !e.impact.level)
      .slice(0, 4);
    const locked = current?.game && current.game.state !== "pre";
    return [
      h("h3", { class: "group" }, name),
      current && h("ul", { class: "players current" }, playerRow({ ...current, player: { ...current.player, slot: "Yours" } })),
      locked && h("p", { class: "note pad" }, "Your starter's game has already kicked off, so this spot is probably locked."),
      picks.length
        ? h("ul", { class: "players" }, picks.map((e) => {
          const gain = current?.player.proj != null ? e.player.proj - current.player.proj : null;
          const slot = gain == null ? "" : `${gain >= 0 ? "+" : "−"}${points(Math.abs(gain))}`;
          return playerRow({ ...e, player: { ...e.player, slot } });
        }))
        : h("p", { class: "note pad" }, `No available ${name.toLowerCase()} with good conditions are left this week.`),
    ].filter(Boolean);
  }).concat(h("p", { class: "note pad" },
    "Available players whose weather looks fine, highest projection first. The number on the left compares each one with your starter."));
}

async function loadWaivers(league) {
  const key = leagueKey(league);
  const id = request;
  if (state.waivers.has(key) || state.data?.selected.type !== 2) return;
  let result;
  try {
    const { week } = state.data.selected;
    result = { data: league.copy
      ? await api("espn/pasted/waivers", {}, { copy: league.copy, week: String(week) })
      : await api(`${league.kind}/waivers`, { league: league.leagueId, week }) };
  } catch (error) { result = { error }; }
  if (id !== request) return;
  state.waivers.set(key, result);
  render();
  if (result.error) state.waivers.delete(key); // opening the tab again retries
}

/** Pasted lineups don't follow changes made at ESPN, so say how old they are. */
function copiedNote(league) {
  if (!league.copy) return null;
  const now = state.data.current;
  const old = now.type === 2 && league.copy.scoringPeriodId < now.week;
  const { type, week } = state.data.selected;
  const copied = shortFormat.format(new Date(league.copiedAt));
  const from = league.copy.scoringPeriodId;
  const text = old ? `This lineup is from Week ${from}. `
    : type === 2 && week !== from ? `Showing the Week ${from} lineup, copied ${copied}. ` : `Lineup copied ${copied}. `;
  return h("p", { class: `${old ? "fail" : "note"} copied` }, text,
    h("button", { type: "button", class: "link", "data-key": `${leagueKey(league)}/paste`, onclick: () => openConnect(league) },
      old ? "Paste this week's" : "Changed it? Paste again"));
}

const TEAM_TABS = { mine: ["My team"], opponent: ["Opponent"], waivers: ["Available K and D/ST"] };

function teamCard(league) {
  const key = leagueKey(league);
  const roster = state.rosters.get(key);
  const service = league.kind === "sleeper" ? "Sleeper" : "ESPN";
  const head = h("div", { class: "team-head" }, h("h2", {}, roster?.data?.league ?? league.name), h("p", {}, service));
  if (!roster || roster.loading) {
    return h("section", { class: "team" }, head, h("p", { class: "note pad" }, "Loading roster…"));
  }
  if (roster.error) {
    return h("section", { class: "team" }, head,
      h("p", { class: "fail pad" }, roster.error.message, " ", h("button", {
        type: "button", class: "link",
        onclick: () => (roster.error.code?.startsWith("espn") ? openConnect(league) : loadRosters()),
      }, roster.error.code?.startsWith("espn") ? "Copy it from ESPN" : "Try again")));
  }
  const { data } = roster;
  const regular = state.data.selected.type === 2;
  const tabs = Object.fromEntries(Object.entries(TEAM_TABS)
    .filter(([name]) => name === "mine" || (regular && (name === "waivers" || data.opponent))));
  const tab = tabs[state.tabs.get(key)] ? state.tabs.get(key) : "mine";
  const body = tab === "waivers" ? waiverPanel(league, data)
    : tab === "opponent" ? playerList(data.opponent, "Your opponent's roster is empty.")
      : playerList(data, "This roster is empty.");
  return h("section", { class: "team" }, head, copiedNote(league), matchupSummary(data),
    regular && h("div", { class: "team-tabs" }, segments(tabs, tab, `Show for ${data.league}`, (choice) => {
      state.tabs.set(key, choice);
      render();
      if (choice === "waivers") loadWaivers(league);
    }, `${key}/`)),
    body);
}

function rosterView() {
  if (!state.leagues.length) {
    return [h("h1", {}, `${weekLabel()} roster outlook`), h("div", { class: "empty" },
      h("h2", {}, "Connect a fantasy account"),
      h("p", {}, "Add your Sleeper or ESPN leagues to see which of your players are headed into wind, rain, snow or cold this week."),
      h("button", { type: "button", class: "primary", onclick: () => openConnect() }, "Connect Sleeper or ESPN"))];
  }
  const hit = new Set();
  let ready = 0;
  let finished = true;
  for (const league of state.leagues) {
    const roster = state.rosters.get(leagueKey(league));
    if (!roster?.data) continue;
    ready += 1;
    const team = evaluate(roster.data);
    finished &&= team.finished;
    for (const { player } of team.hurt) hit.add(`${player.name}|${player.nfl}`);
  }
  const note = !ready ? "Loading your teams."
    : finished ? "All of your starters' games are finished."
    : hit.size ? `Weather could hurt ${plural(hit.size, "starter")} across ${plural(ready, "team")}.`
      : `None of your starters look hurt by weather across ${plural(ready, "team")}.`;
  const failed = [...state.rosters.values()].some((r) => r.loading) ? false : !ready;
  return [
    h("div", { class: "intro" },
      h("div", {}, h("h1", {}, `${weekLabel()} roster outlook`),
        h("p", { class: "sub" }, failed ? "Your teams couldn't be loaded." : note)),
      h("div", { class: "controls" },
        segments(PLAYER_FILTERS, state.playerFilter, "Filter players", (key) => { state.playerFilter = key; render(); }),
        h("button", { type: "button", class: "secondary", onclick: () => openConnect() }, "Manage accounts"),
        state.data.alerts && h("button", { type: "button", class: "secondary", onclick: openAlerts }, "Alerts"))),
    state.leagues.map(teamCard),
  ].flat();
}

// --- Rendering and loading ---------------------------------------------------

function render() {
  for (const tab of document.querySelectorAll("[data-view]")) {
    if (tab.dataset.view === state.view) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  renderWeeks();
  const focused = main.contains(document.activeElement) ? document.activeElement.dataset.key : null;
  main.setAttribute("aria-busy", String(!state.data && !state.error));
  if (state.error) {
    main.replaceChildren(h("div", { class: "empty" }, h("h2", {}, "Couldn't load this week"),
      h("p", {}, state.error), h("button", { type: "button", class: "primary", onclick: () => loadWeek() }, "Try again")));
  } else if (!state.data) {
    main.replaceChildren(h("p", { class: "loading" }, "Loading games and forecasts…"));
  } else {
    main.replaceChildren(...(state.view === "roster" ? rosterView() : gamesView()));
  }
  if (focused) main.querySelector(`[data-key="${focused}"]`)?.focus();
}

let weeks = [];
let currentWeek = null;

function renderWeeks() {
  if (state.data) ({ weeks, current: currentWeek } = state.data);
  const select = $("#week");
  const value = state.week ? `${state.week.type}-${state.week.week}` : "";
  if (select.options.length !== weeks.length) {
    select.replaceChildren(...weeks.map((w) => {
      const now = w.type === currentWeek.type && w.week === currentWeek.week;
      return h("option", { value: `${w.type}-${w.week}` }, now ? `${w.label} (now)` : w.label);
    }));
  }
  select.value = value;
  $("#prev").disabled = select.selectedIndex <= 0;
  $("#next").disabled = select.selectedIndex < 0 || select.selectedIndex >= weeks.length - 1;
}

async function loadWeek({ quiet = false } = {}) {
  const id = ++request;
  if (!quiet) { state.data = null; state.error = null; state.trends = {}; render(); }
  try {
    const data = await api("week", state.week ?? {});
    if (id !== request) return;
    state.data = data;
    state.week = data.selected;
    state.error = null;
  } catch (error) {
    if (id !== request || quiet) return; // keep showing what we have
    state.error = error.message;
  }
  render();
  if (state.data) { loadTrends(id); loadRosters({ quiet }); }
}

/** Forecast changes come from a slower feed, so they fill in after the games. */
async function loadTrends(id) {
  const now = Date.now() / 1000;
  if (!state.data.games.some((g) => g.roof === "open" && g.state === "pre" && g.kickoff - now < 7 * 86400)) return;
  try {
    const trends = await api("trends", state.data.selected);
    if (id !== request) return;
    state.trends = trends;
    if (state.view === "games") render();
  } catch { /* the games are complete without them */ }
}

async function loadRosters({ quiet = false } = {}) {
  if (!state.data) return;
  const id = request;
  const week = state.data.selected.type === 2 ? state.data.selected.week : null;
  state.waivers.clear();
  if (!quiet) for (const l of state.leagues) state.rosters.set(leagueKey(l), { loading: true });
  if (state.view === "roster") render();
  await Promise.all(state.leagues.map(async (l) => {
    let result;
    try {
      result = { data: l.kind === "sleeper"
        ? await api("sleeper/roster", { league: l.leagueId, user: l.userId, week })
        : l.copy ? await api("espn/pasted/roster", {}, { copy: l.copy, team: l.teamId, week: week && String(week) })
        : await api("espn/roster", { league: l.leagueId, team: l.teamId, week }) };
    } catch (error) {
      if (quiet && state.rosters.get(leagueKey(l))?.data) return;
      result = { error };
    }
    if (id !== request) return; // the week changed meanwhile
    state.rosters.set(leagueKey(l), result);
    if (state.view === "roster") render();
    if (state.tabs.get(leagueKey(l)) === "waivers") loadWaivers(l);
  }));
}

function chooseWeek(index) {
  if (!weeks[index]) return;
  state.week = { type: weeks[index].type, week: weeks[index].week };
  loadWeek();
}
$("#week").addEventListener("change", (e) => chooseWeek(e.target.selectedIndex));
$("#prev").addEventListener("click", () => chooseWeek($("#week").selectedIndex - 1));
$("#next").addEventListener("click", () => chooseWeek($("#week").selectedIndex + 1));

function route() {
  state.view = location.hash === "#roster" ? "roster" : "games";
  render();
}
addEventListener("hashchange", () => { route(); scrollTo(0, 0); });

// --- Accounts dialog ---------------------------------------------------------

const dialog = $("#connect");

/** Pass a private ESPN league to go straight to pasting it. */
async function openConnect(league = null) {
  for (const message of dialog.querySelectorAll(".message")) message.textContent = "";
  $("#espn-team-form").hidden = true;
  $("#espn-private").open = false;
  showPaste(league?.leagueId);
  renderLinked();
  dialog.showModal();
  if (league) $("#espn-data").focus();
  try { showSignedIn((await api("espn/status")).signedIn); } catch { /* shown when they act */ }
}
$("#connect-close").addEventListener("click", () => dialog.close());
dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });

function showSignedIn(signedIn) {
  $("#espn-logout").hidden = !signedIn;
  $("#espn-private-title").textContent = signedIn
    ? "ESPN sign-in saved. Update or remove it" : "Rather not paste? Sign in with ESPN cookies";
}

function renderLinked() {
  $("#linked").replaceChildren(state.leagues.length
    ? h("ul", { class: "linked-list" }, state.leagues.map((l) => h("li", {},
      h("div", {}, l.name, h("small", {}, [l.kind === "sleeper" ? "Sleeper" : "ESPN", l.teamName].filter(Boolean).join(", "))),
      h("button", {
        type: "button", class: "link", "aria-label": `Remove ${l.name}`,
        onclick: () => {
          state.leagues = state.leagues.filter((x) => x !== l);
          state.rosters.delete(leagueKey(l));
          saveLeagues(); renderLinked(); render(); syncAlerts();
        },
      }, "Remove"))))
    : h("p", { class: "hint" }, "No leagues added yet."));
}

/** Runs a form's action with its button disabled and its message kept current. */
function onSubmit(form, message, action) {
  $(form).addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $(form).querySelector("button");
    const say = (text, failed = false) => {
      $(message).textContent = text;
      $(message).classList.toggle("fail", failed);
    };
    button.disabled = true;
    say("Checking…");
    try { say(await action()); } catch (error) {
      say(error.message, true);
    } finally { button.disabled = false; }
  });
}

const added = (n, found) => (n ? `Added ${plural(n, "league")}.`
  : found === 1 ? "That league is already added." : "Those leagues are already added.");

onSubmit("#sleeper-form", "#sleeper-message", async () => {
  const username = $("#sleeper-name").value.trim().replace(/^@/, "");
  const { userId, username: name, leagues } = await api("sleeper/leagues", { username });
  if (!leagues.length) throw new ApiError(`${name} has no NFL leagues on Sleeper this season.`);
  return added(addLeagues(leagues.map((l) => ({ kind: "sleeper", userId, ...l }))), leagues.length);
});

let foundLeague = null;

onSubmit("#espn-form", "#espn-message", async () => {
  $("#espn-team-form").hidden = true;
  const text = $("#espn-id").value.trim();
  const id = text.match(/leagueId=(\d+)/i)?.[1] ?? text;
  showPaste();
  try { foundLeague = await api("espn/league", { league: id }); } catch (error) {
    if (error.code === "espn_auth") showPaste(id);
    throw error;
  }
  return chooseTeam();
});

function chooseTeam() {
  const select = $("#espn-team");
  select.replaceChildren(...foundLeague.teams.map((t) => h("option", { value: t.teamId }, t.name)));
  const mine = foundLeague.teams.find((t) => t.mine);
  if (mine) select.value = mine.teamId;
  $("#espn-team-form").hidden = false;
  select.focus();
  return `Found ${foundLeague.name}. Choose your team.`;
}

/** Shows the steps for copying a private league, or hides them. */
function showPaste(leagueId) {
  $("#espn-paste").hidden = !leagueId;
  $("#espn-paste-message").textContent = "";
  if (!leagueId) return;
  const today = new Date();
  const season = state.data?.season ?? today.getFullYear() - (today.getMonth() < 2 ? 1 : 0);
  $("#espn-id").value = leagueId;
  $("#espn-data").href = `https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/${season}/segments/0/leagues/${
    encodeURIComponent(leagueId)}?view=mBoxscore&view=mTeam&view=mSettings`;
}

async function readPaste(text) {
  const box = $("#espn-text");
  const say = (message, failed = false) => {
    $("#espn-paste-message").textContent = message;
    $("#espn-paste-message").classList.toggle("fail", failed);
  };
  box.value = "";
  if (!text.trim() || box.disabled) return;
  box.disabled = true;
  $("#espn-team-form").hidden = true;
  say("Reading your league…");
  try {
    const wanted = $("#espn-data").href.match(/leagues\/(\d+)/)[1];
    foundLeague = await api("espn/paste", {}, { text, league: wanted });
    const updated = refreshCopies(foundLeague.leagueId, foundLeague.copy);
    showPaste();
    $("#espn-message").classList.remove("fail");
    $("#espn-message").textContent = updated ? `Updated ${foundLeague.name}.` : chooseTeam();
    if (updated) $("#espn-form").reset();
  } catch (error) { say(error.message, true); } finally { box.disabled = false; }
}
// The page is far too long to show, so it's read as it's pasted.
$("#espn-text").addEventListener("paste", (event) => {
  event.preventDefault();
  readPaste(event.clipboardData.getData("text/plain"));
});
$("#espn-text").addEventListener("input", (event) => readPaste(event.target.value));

onSubmit("#espn-team-form", "#espn-message", async () => {
  const team = foundLeague.teams.find((t) => t.teamId === $("#espn-team").value);
  const n = addLeagues([{
    kind: "espn", leagueId: foundLeague.leagueId, name: foundLeague.name, teamId: team.teamId, teamName: team.name,
    ...(foundLeague.copy && { copy: foundLeague.copy, copiedAt: Date.now() }),
  }]);
  $("#espn-team-form").hidden = true;
  $("#espn-form").reset();
  return n ? `Added ${team.name}.` : "That team is already added.";
});

onSubmit("#espn-login", "#espn-login-message", async () => {
  const { leagues } = await api("espn/login", {}, { swid: $("#espn-swid").value, s2: $("#espn-s2").value });
  $("#espn-login").reset();
  showSignedIn(true);
  // ESPN can be asked directly now, so pasted copies aren't needed for these.
  for (const l of state.leagues) {
    if (l.kind === "espn" && leagues.some((x) => x.leagueId === l.leagueId)) { delete l.copy; delete l.copiedAt; }
  }
  saveLeagues();
  const n = addLeagues(leagues.map((l) => ({ kind: "espn", ...l })));
  if (!n) { loadRosters(); syncAlerts(); } // leagues already here may open now
  return leagues.length ? added(n, leagues.length)
    : "Saved, but ESPN didn't list any leagues for this sign-in. Check both values, or add your league by ID above.";
});

$("#espn-logout").addEventListener("click", async () => {
  try {
    await api("espn/logout", {}, { alerts: alertId() });
    showSignedIn(false);
    $("#espn-login-message").textContent = "Saved ESPN sign-in removed.";
    loadRosters();
  } catch (error) { $("#espn-login-message").textContent = error.message; }
});

// --- Alerts dialog -----------------------------------------------------------

const ALERT_STORE = "crosswind.alerts";
const alertsDialog = $("#alerts");
let alertStatus = { on: false };

function alertId(value) {
  try {
    if (value === undefined) return localStorage.getItem(ALERT_STORE);
    if (value) localStorage.setItem(ALERT_STORE, value);
    else localStorage.removeItem(ALERT_STORE);
  } catch { /* storage is off */ }
  return value ?? null;
}

function newTopic() {
  const bytes = crypto.getRandomValues(new Uint8Array(12));
  return `crosswind-${[...bytes].map((b) => b.toString(36).padStart(2, "0")).join("")}`;
}

function showChannel() {
  const discord = $("#alert-channel").value === "discord";
  $("#ntfy-fields").hidden = discord;
  $("#discord-fields").hidden = !discord;
  $("#alert-webhook").required = discord;
  const topic = $("#alert-topic").value;
  $("#topic-link").textContent = `ntfy.sh/${topic}`;
  $("#topic-link").href = `https://ntfy.sh/${encodeURIComponent(topic)}`;
}
$("#alert-channel").addEventListener("change", showChannel);

function showAlerts(status, signedIn) {
  alertStatus = status;
  $("#alert-channel").value = status.channel ?? "ntfy";
  $("#alert-topic").value = status.channel === "ntfy" ? status.target : $("#alert-topic").value || newTopic();
  if (status.channel === "discord") $("#alert-webhook").value = status.target;
  $("#alert-level").value = String(status.minLevel ?? 2);
  $("#alert-espn").checked = status.keepEspn ?? false;
  if (signedIn !== undefined) {
    $("#alert-espn-row").hidden = !status.keepEspn
      && !(signedIn && state.leagues.some((l) => l.kind === "espn" && !l.copy));
  }
  $("#alert-save").textContent = status.on ? "Save changes" : "Turn on alerts";
  $("#alert-test").hidden = $("#alert-off").hidden = !status.on;
  let text = "";
  if (status.on) {
    text = `Alerts are on for ${plural(status.teams, "team")}. Last checked ${shortFormat.format(date(status.checked))}.`;
    if (status.problems.length) {
      text += ` Couldn't read ${list(status.problems)}.`;
      if (!status.keepEspn) text += " For a private ESPN league, paste it under Manage accounts, or sign in there and use the ESPN option below.";
    }
    const now = state.data?.current;
    const old = state.leagues.filter((l) => l.copy && now?.type === 2 && l.copy.scoringPeriodId < now.week);
    if (old.length) text += ` ${list(old.map((l) => l.name))} still ${old.length > 1 ? "use" : "uses"} an earlier week's lineup until you paste again.`;
    if (status.lastError) text += ` The last alert wasn't delivered: ${status.lastError}.`;
  }
  $("#alert-status").textContent = text;
  showChannel();
}

async function openAlerts() {
  $("#alert-message").textContent = "";
  showAlerts(alertStatus);
  alertsDialog.showModal();
  try {
    const [status, espn] = await Promise.all([api("alerts/status", {}, { id: alertId() }), api("espn/status")]);
    showAlerts(status, espn.signedIn);
  } catch (error) {
    $("#alert-message").textContent = error.message;
    $("#alert-message").classList.add("fail");
  }
}
$("#alerts-close").addEventListener("click", () => alertsDialog.close());
alertsDialog.addEventListener("click", (e) => { if (e.target === alertsDialog) alertsDialog.close(); });

const watched = () => state.leagues.map(({ kind, leagueId, userId, teamId, name, copy }) => ({ kind, leagueId, userId, teamId, name, copy }));

onSubmit("#alert-form", "#alert-message", async () => {
  const channel = $("#alert-channel").value;
  const wasOn = alertStatus.on;
  const status = await api("alerts/save", {}, {
    id: alertId(), channel, minLevel: Number($("#alert-level").value), keepEspn: $("#alert-espn").checked,
    target: channel === "ntfy" ? $("#alert-topic").value : $("#alert-webhook").value, leagues: watched(),
  });
  alertId(status.id);
  showAlerts(status);
  return wasOn ? "Saved." : "Alerts are on. Send a test to check they arrive.";
});

function alertButton(selector, action) {
  $(selector).addEventListener("click", async (event) => {
    const message = $("#alert-message");
    event.target.disabled = true;
    message.classList.remove("fail");
    try { message.textContent = await action(); } catch (error) {
      message.textContent = error.message;
      message.classList.add("fail");
    } finally { event.target.disabled = false; }
  });
}
alertButton("#alert-test", async () => {
  await api("alerts/test", {}, { id: alertId() });
  return "Test sent.";
});
alertButton("#alert-off", async () => {
  showAlerts(await api("alerts/off", {}, { id: alertId() }));
  alertId("");
  return "Alerts are off.";
});

/** Keeps the server watching the same leagues as this browser. */
async function syncAlerts() {
  if (!alertId()) return;
  try {
    const current = await api("alerts/status", {}, { id: alertId() });
    if (!current.on) return alertId("");
    if (!state.leagues.length) await api("alerts/off", {}, { id: alertId() });
    else {
      const { channel, target, minLevel, keepEspn } = current;
      await api("alerts/save", {}, { id: alertId(), channel, target, minLevel, keepEspn, leagues: watched() });
    }
  } catch { /* the alerts dialog shows the current state */ }
}

// --- Start -------------------------------------------------------------------

let loadedAt = Date.now();
function refresh() {
  if (document.hidden || !state.data || Date.now() - loadedAt < REFRESH_MS) return;
  loadedAt = Date.now();
  loadWeek({ quiet: true });
}
setInterval(refresh, 30_000);
document.addEventListener("visibilitychange", refresh);

route();
loadWeek();
