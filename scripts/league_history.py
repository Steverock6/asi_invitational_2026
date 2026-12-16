"""
League history: every regular-season and playoff game since the league began,
plus the facts DonBot and the playoff bracket pull out of it.

How it works:
- update_history() reads data/league_history.json, adds any finished season
  that isn't saved yet, and refreshes the current one. Finished seasons are
  only ever downloaded once, so the first run is slow and the rest are quick.
- The History class answers questions: all-time head-to-head, playoff meetings,
  titles, lost finals, where a score ranks.

People are tracked by owner, not team name, because team names change every
year. "All time" here means regular season plus championship-bracket playoff
games. Consolation games never count.

All of the math happens here. DonBot is handed finished sentences, so he never
has to add anything up himself.
"""

import json
import math
import os
import re

from espn_api.football import League

from power_rankings import last_completed_week

HISTORY_PATH = "data/league_history.json"
OWNER_ALIASES_PATH = "scripts/owner_names.json"
RECORDS_PATH = "data/records.json"
FIRST_SEASON = int(os.environ.get("START_YEAR") or 2016)
ROUND_NAMES = ["championship", "semifinal", "quarterfinal"]  # counted back from the final


# ---------------------------------------------------------------- download + save

def _aliases():
    if not os.path.exists(OWNER_ALIASES_PATH):
        return {}
    with open(OWNER_ALIASES_PATH) as f:
        return json.load(f)


def _owner(team, aliases):
    """(key, display name). The key is ESPN's member id, or the merged name from owner_names.json."""
    o = team.owners[0] if getattr(team, "owners", None) else None
    if isinstance(o, dict):
        raw_id = o.get("id") or team.team_name
        name = f"{o.get('firstName', '').strip()} {o.get('lastName', '').strip()}".strip() or team.team_name
    else:
        raw_id = name = o or team.team_name
    merged = aliases.get(raw_id) or aliases.get(name)
    return (merged, merged) if merged else (raw_id, name)


def read_season(league, finished):
    """One season boiled down to its owners and its decided games."""
    aliases = _aliases()
    owners = {t.team_id: _owner(t, aliases) for t in league.teams}
    data = league.espn_request.league_get(params={"view": "mMatchupScore"})
    if isinstance(data, list):
        data = data[0]

    reg = league.settings.reg_season_count
    through = None if finished else last_completed_week(league)
    games = []
    for m in data.get("schedule", []):
        home, away, week = m.get("home"), m.get("away"), m.get("matchupPeriodId")
        tier = m.get("playoffTierType") or "NONE"
        if not home or not away or m.get("winner") not in ("HOME", "AWAY", "TIE"):
            continue  # bye or not played yet
        if home.get("teamId") not in owners or away.get("teamId") not in owners:
            continue
        if through is not None and week > through:
            continue
        playoff = tier == "WINNERS_BRACKET"
        if not playoff and (week > reg or tier != "NONE"):
            continue  # consolation game
        games.append({
            "week": week,
            "playoff": playoff,
            "a": owners[home["teamId"]][0],
            "b": owners[away["teamId"]][0],
            "a_pts": round(home.get("totalPoints") or 0, 2),
            "b_pts": round(away.get("totalPoints") or 0, 2),
            "winner": {"HOME": "a", "AWAY": "b", "TIE": None}[m["winner"]],
        })

    spots = int(getattr(league.settings, "playoff_team_count", 0) or 0)
    rounds = math.ceil(math.log2(spots)) if spots > 1 else 0
    playoff_weeks = sorted({g["week"] for g in games if g["playoff"]})
    last_week = playoff_weeks[-1] if finished and playoff_weeks else reg + rounds
    for g in games:
        if g["playoff"]:
            back = last_week - g["week"]
            g["round"] = ROUND_NAMES[back] if 0 <= back < len(ROUND_NAMES) else "playoff game"
    return {
        "season": int(league.year),
        "finished": finished or any(g.get("round") == "championship" for g in games),
        "owners": {key: name for key, name in owners.values()},
        "games": games,
    }


def update_history(league, path=HISTORY_PATH):
    """Brings the saved history up to date and returns it as a History."""
    saved = {}
    if os.path.exists(path):
        with open(path) as f:
            saved = {s["season"]: s for s in json.load(f)["seasons"]}

    this_year = int(league.year)
    for year in range(FIRST_SEASON, this_year):
        if saved.get(year, {}).get("finished"):
            continue
        try:
            old = League(league_id=league.league_id, year=year,
                         espn_s2=getattr(league, "espn_s2", None), swid=getattr(league, "swid", None))
            saved[year] = read_season(old, finished=True)
            print(f"  Saved {year}: {len(saved[year]['games'])} games.")
        except Exception as e:
            print(f"  Couldn't load {year} ({e}). Will try again next run.")
    saved[this_year] = read_season(league, finished=False)

    seasons = [saved[y] for y in sorted(saved)]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump({"seasons": seasons}, f, separators=(",", ":"))
    return History(seasons)


# ---------------------------------------------------------------- questions

def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def _ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _years(years):
    return ", ".join(str(y) for y in years)


class History:
    def __init__(self, seasons):
        names = {}
        for s in seasons:  # seasons are in order, so each person ends up with their newest name
            names.update(s["owners"])
        self.seasons = [s["season"] for s in seasons]
        self.finished = {s["season"] for s in seasons if s["finished"]}
        self.played_in = {}
        self.games = []
        for s in seasons:
            for key in s["owners"]:
                self.played_in.setdefault(names[key], []).append(s["season"])
            for g in s["games"]:
                self.games.append({**g, "season": s["season"], "a": names[g["a"]], "b": names[g["b"]]})
        self.games.sort(key=lambda g: (g["season"], g["week"]))
        self.owners = sorted(self.played_in)

    # -- one owner

    def record(self, owner, playoff):
        """Career [wins, losses, ties] in the regular season or in the playoffs."""
        out = [0, 0, 0]
        for g in self.games:
            if g["playoff"] == playoff and owner in (g["a"], g["b"]):
                out[2 if not g["winner"] else 0 if g[g["winner"]] == owner else 1] += 1
        return out

    def finals(self):
        """Every title game: season, champion, runner_up, score."""
        out = []
        for g in self.games:
            if g.get("round") == "championship" and g["winner"]:
                w, l = (g["a"], g["b"]) if g["winner"] == "a" else (g["b"], g["a"])
                out.append({"season": g["season"], "champion": w, "runner_up": l, "score": self._score(g)})
        return out

    def titles(self, owner):
        return [f["season"] for f in self.finals() if f["champion"] == owner]

    def lost_finals(self, owner):
        return [f["season"] for f in self.finals() if f["runner_up"] == owner]

    def playoff_years(self, owner):
        return sorted({g["season"] for g in self.games if g["playoff"] and owner in (g["a"], g["b"])})

    def resume(self, owner):
        """One sentence on a manager's whole career."""
        if owner not in self.played_in:
            return ""
        since = self.played_in[owner]
        w, l, t = self.record(owner, False)
        bits = [f"{w}-{l}{f'-{t}' if t else ''} career regular-season record"]
        titles, lost = self.titles(owner), self.lost_finals(owner)
        bits.append(f"{_plural(len(titles), 'title')} ({_years(titles)})" if titles else "no titles")
        if lost:
            bits.append(f"lost {_plural(len(lost), 'final')} ({_years(lost)})")
        pw, pl, _ = self.record(owner, True)
        bits.append(f"{pw}-{pl} in playoff games" if pw + pl else "has never played a playoff game")
        tenure = "first season in the league" if len(since) == 1 else f"{len(since)} seasons in the league"
        return f"{owner}: {tenure}, " + ", ".join(bits) + "."

    # -- two owners

    @staticmethod
    def _score(g):
        hi, lo = max(g["a_pts"], g["b_pts"]), min(g["a_pts"], g["b_pts"])
        return f"{hi:.2f}-{lo:.2f}"

    def meetings(self, x, y):
        return [g for g in self.games if {g["a"], g["b"]} == {x, y}]

    @staticmethod
    def _winner(g):
        return g[g["winner"]] if g["winner"] else None

    def _tally(self, games, x, y):
        wins = [self._winner(g) for g in games]
        return wins.count(x), wins.count(y), wins.count(None)

    def series(self, x, y, short=False):
        """'Steve Rock leads Troy Flood 6-4', 'tied 3-3', or '' if they've never played."""
        games = self.meetings(x, y)
        if not games:
            return ""
        a, b, t = self._tally(games, x, y)
        tail = f"-{t}" if t else ""
        if a == b:
            return f"tied {a}-{b}{tail}" if short else f"{x} and {y} are tied {a}-{b}{tail}"
        lead, trail = (x, y) if a > b else (y, x)
        score = f"{max(a, b)}-{min(a, b)}{tail}"
        return f"{lead} leads {score}" if short else f"{lead} leads {trail} {score}"

    def series_leader(self, x, y):
        """(leader, '8-6'), or None if it's tied or they've never played. Used to fact-check DonBot."""
        a, b, _ = self._tally(self.meetings(x, y), x, y)
        return None if a == b else (x if a > b else y, f"{max(a, b)}-{min(a, b)}")

    def card_lines(self, x, y):
        """Two or three short lines for a matchup card on the site."""
        games = self.meetings(x, y)
        if not games:
            return ["First meeting ever"]
        lines = [f"All time: {self.series(x, y, short=True)}"]
        playoff = [g for g in games if g["playoff"] and g["winner"]]
        if playoff:
            lines += [f"{g['season']} {g['round']}: {self._winner(g)} won {self._score(g)}" for g in playoff[-3:][::-1]]
        else:
            lines.append("First playoff meeting")
            last = games[-1]
            if self._winner(last):
                lines.append(f"Last met {last['season']} Week {last['week']}: {self._winner(last)} won {self._score(last)}")
        return lines

    def facts_between(self, x, y, just_played=False):
        """Finished sentences about two managers, for DonBot. just_played = the latest meeting is the news itself."""
        games = self.meetings(x, y)
        if not games:
            return [f"{x} and {y} have never played each other before."]
        facts = [f"All-time series{' including this game' if just_played else ''}: {self.series(x, y)}."]
        if just_played:
            games = games[:-1]
            if not games:
                return [f"This was the first time {x} and {y} ever played each other."]
        playoff = [g for g in games if g["playoff"] and g["winner"]]
        for g in playoff[::-1][:4]:
            w = self._winner(g)
            when = " (last season)" if g["season"] == self.seasons[-1] - 1 else ""
            facts.append(f"They met in the {g['season']} {g['round']}{when}: {w} beat {y if w == x else x} {self._score(g)}.")
        if not playoff:
            facts.append("They had never met in the playoffs before this." if just_played
                         else "They have never met in the playoffs.")
        last = games[-1]
        if not last["playoff"] and self._winner(last):
            w = self._winner(last)
            facts.append(f"{'Previous' if just_played else 'Last'} meeting: {last['season']} Week {last['week']}, "
                         f"{w} beat {y if w == x else x} {self._score(last)}.")
        run, who = 0, self._winner(games[-1])
        for g in reversed(games):
            if not who or self._winner(g) != who:
                break
            run += 1
        if run >= 3:
            facts.append(f"{who} {'had' if just_played else 'has'} won the last {run} meetings"
                         f"{' before this one' if just_played else ''}.")
        return facts

    # -- scores

    def score_fact(self, points, highest=True, playoff=False):
        """Where a score ranks among every score ever, if it makes the top 10."""
        scores = [g[k] for g in self.games if g["playoff"] == playoff for k in ("a_pts", "b_pts") if g[k] > 0]
        rank = 1 + sum(1 for s in scores if (s > points + 0.001 if highest else s < points - 0.001))
        if rank > 10 or not scores:
            return ""
        place = "" if rank == 1 else f"{_ordinal(rank)}-"
        return (f"That is the {place}{'highest' if highest else 'lowest'} "
                f"{'playoff' if playoff else 'regular-season'} score in league history (since {self.seasons[0]}).")

    # -- everything, for DonBot's background reading

    def sheet(self, current_owners):
        """The whole history as short lines: title games, careers, every head-to-head, the record book."""
        people = sorted(set(current_owners))
        series = [self.series(x, y) for i, x in enumerate(people) for y in people[i + 1:]]
        return {
            "title_games": [f"{f['season']}: {f['champion']} beat {f['runner_up']} {f['score']}" for f in self.finals()],
            "manager_careers": [r for r in (self.resume(p) for p in people) if r],
            "all_time_head_to_head": [s for s in series if s],
            "league_records": _record_lines(),
        }


def _record_lines():
    """Current holder of each record in the record book."""
    if not os.path.exists(RECORDS_PATH):
        return []
    with open(RECORDS_PATH) as f:
        records = json.load(f).get("records", [])
    lines = []
    for r in records:
        if r.get("entries"):
            e = r["entries"][0]
            when = " ".join(str(v) for v in (e.get("season"), f"Week {e['week']}" if e.get("week") else None) if v)
            lines.append(f"{r['title']}: {e['owner']}, {e['value']}{f' ({when})' if when else ''}")
    return lines


# ---------------------------------------------------------------- attaching facts to DonBot's events

def _people_in_note(note, owner_by_team):
    """Managers a commissioner note mentions, by team name, full name, last name, or a first name only one person has."""
    text = note.lower()
    has = lambda word: re.search(rf"(?<!\w){re.escape(word.lower())}(?!\w)", text)
    firsts = [o.split()[0].lower() for o in owner_by_team.values() if o]
    found = []
    for team, owner in owner_by_team.items():
        if not owner:
            continue
        parts = owner.split()
        unique_first = firsts.count(parts[0].lower()) == 1
        if has(team.strip()) or has(owner) or has(parts[-1]) or (unique_first and has(parts[0])):
            found.append(owner)
    return found


def attach_history(events, history, owner_by_team):
    """Adds "managers" and "history" to each event that names teams we know."""
    for e in events:
        facts = []
        if e["type"] == "custom_prompt":
            people = _people_in_note(e["note"], owner_by_team)
            for i, x in enumerate(people[:4]):
                for y in people[i + 1:4]:
                    facts += history.facts_between(x, y)
            facts += [history.resume(p) for p in people[:4]]
        else:
            played = "winner" in e and "loser" in e
            pair = (e.get("winner"), e.get("loser")) if played else (e.get("home_team"), e.get("away_team"))
            teams = [t for t in (*pair, e.get("team")) if t in owner_by_team]
            e["managers"] = {t: owner_by_team[t] for t in teams}
            if all(t in owner_by_team for t in pair):
                x, y = (owner_by_team[t] for t in pair)
                facts += history.facts_between(x, y, just_played=played)
                lead = history.series_leader(x, y)
                if lead:
                    e["series_leader"], e["series_record"] = lead
                if e.get("is_playoff") or not played:
                    facts += [history.resume(x), history.resume(y)]
                if played and e.get("is_playoff"):
                    facts.append(history.score_fact(e["winner_score"], playoff=True))
            elif e.get("team") in owner_by_team:
                facts.append(history.resume(owner_by_team[e["team"]]))
            if e["type"] in ("weekly_high_score", "weekly_low_score") and not e.get("is_playoff"):
                facts.append(history.score_fact(float(str(e["stat"]).split()[0]), e["type"] == "weekly_high_score"))
        facts = [f for f in facts if f]
        if facts:
            e["history"] = facts
    return events
