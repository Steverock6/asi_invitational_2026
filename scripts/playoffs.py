"""
The playoff bracket: who plays whom, title odds, head-to-head history, and
the champion once there is one.

Switches on as soon as the regular season is over. Seeds and results come from
ESPN, and so does the league's reseeding setting. Win odds use the same scoring
averages as DonBot's picks. With so few games left there's no need to simulate
anything: title_odds() walks through every possible way the bracket can finish.

The website gets every possible matchup's odds and history up front, so people
can tap winners and watch the title odds change without a new download.
"""

import math

import weekly_extras as extras
from power_rankings import _scoreboard, completed_weeks, last_completed_week

ROUND_TITLES = ["Championship", "Semifinals", "Quarterfinals"]  # counted back from the final


def playoff_weeks(league):
    """The weeks the bracket is played, e.g. [15, 16, 17]."""
    reg = league.settings.reg_season_count
    spots = int(getattr(league.settings, "playoff_team_count", 0) or 0)
    return [reg + 1 + i for i in range(math.ceil(math.log2(spots)))] if spots > 1 else []


def round_title(weeks, week):
    back = weeks[-1] - week
    return ROUND_TITLES[back] if back < len(ROUND_TITLES) else f"Round {weeks.index(week) + 1}"


def _bracket_order(size):
    """Seeds in bracket order: 8 teams -> 1,8,4,5,2,7,3,6 (neighbors play each other)."""
    order = [1]
    while len(order) < size:
        total = len(order) * 2 + 1
        order = [x for seed in order for x in (seed, total - seed)]
    return order


def _pair(alive, reseed):
    """This round's games. Reseeding pairs the best team left with the worst; otherwise neighbors play."""
    if reseed:
        s = sorted(alive)
        return [(s[i], s[-1 - i]) for i in range(len(s) // 2)]
    return [(alive[i], alive[i + 1]) for i in range(0, len(alive), 2)]


def _key(a, b):
    return f"{min(a, b)}-{max(a, b)}"


def title_odds(bracket):
    """{seed: {"title": %, "final": %}}, exact, from every way the remaining games can go."""
    odds = {s: {"title": 0.0, "final": 0.0} for s in bracket["teams"]}

    def play(r, alive, p):
        if len(alive) == 1:
            odds[alive[0]]["title"] += p
            return
        if r < len(bracket["rounds"]):
            games = [(g["a"], g["b"], g["winner"]) for g in bracket["rounds"][r]["games"]]
        else:
            games = [(a, b, None) for a, b in _pair(alive, bracket["reseed"])]
        if len(games) == 1:
            for s in games[0][:2]:
                odds[s]["final"] += p
        paths = [([], p)]
        for a, b, winner in games:
            if winner:
                paths = [(w + [winner], q) for w, q in paths]
            else:
                pa = bracket["win_prob"][_key(a, b)]
                pa = pa if a < b else 1 - pa
                paths = [(w + [s], q * x) for w, q in paths for s, x in ((a, pa), (b, 1 - pa))]
        for winners, q in paths:
            play(r + 1, winners, q)

    play(0, [None] * (2 ** len(bracket["weeks"])), 1.0)
    return {s: {k: round(100 * v, 1) for k, v in o.items()} for s, o in odds.items()}


def build_bracket(league, owner_by_team_id, history=None):
    """Everything the bracket needs, ready for data.json. None while the regular season is going."""
    weeks = playoff_weeks(league)
    done_through = last_completed_week(league)
    if not weeks or done_through < league.settings.reg_season_count:
        return None
    spots = int(league.settings.playoff_team_count)
    through = completed_weeks(league)

    # ESPN's own playoff seeds, or wins then Points For if they look incomplete.
    by_seed = {t.standing: t for t in league.teams if 1 <= (t.standing or 0) <= spots}
    if len(by_seed) != spots:
        ranked = sorted(league.teams, key=lambda t: (t.wins, t.points_for), reverse=True)
        by_seed = {i + 1: t for i, t in enumerate(ranked[:spots])}
    seed_by_id = {t.team_id: s for s, t in by_seed.items()}

    teams = {}
    for s, t in sorted(by_seed.items()):
        results = t.outcomes[:through]
        teams[s] = {
            "seed": s,
            "team": t.team_name,
            "abbrev": t.team_abbrev,
            "owner": owner_by_team_id.get(t.team_id, ""),
            "record": f"{results.count('W')}-{results.count('L')}",
            "avg": round(sum(t.scores[:through]) / through, 1),
        }

    win_prob, h2h = {}, {}
    for a in teams:
        for b in teams:
            if a < b:
                win_prob[_key(a, b)] = round(extras._win_prob(by_seed[a], by_seed[b], through, league.teams), 4)
                if history:
                    h2h[_key(a, b)] = history.card_lines(teams[a]["owner"], teams[b]["owner"])

    reseed = bool(getattr(league.settings, "_raw_schedule_settings", {}).get("playoffReseed"))
    alive = [s if s <= spots else None for s in _bracket_order(2 ** len(weeks))]
    rounds = []
    for r, week in enumerate(weeks):
        pairs = _pair(alive, reseed and r > 0)
        scores = {}
        for m in _scoreboard(league, week):
            home, away = getattr(m, "home_team", None), getattr(m, "away_team", None)
            if getattr(m, "matchup_type", None) != "WINNERS_BRACKET" or not home or not away:
                continue
            a, b = seed_by_id.get(home.team_id), seed_by_id.get(away.team_id)
            if a in alive and b in alive:
                scores[frozenset((a, b))] = {a: m.home_score, b: m.away_score}
        real = [p for p in pairs if None not in p]
        if len(scores) == len(real) and set(scores) != {frozenset(p) for p in real}:
            # ESPN is the authority if its matchups ever differ from ours
            byes = [p for p in pairs if None in p]
            pairs = byes + sorted((tuple(sorted(k)) for k in scores), key=lambda p: min(alive.index(s) for s in p))

        games = []
        for a, b in pairs:
            if a is None or b is None:
                games.append({"a": a or b, "b": None, "winner": a or b})
                continue
            pts = scores.get(frozenset((a, b)))
            game = {"a": a, "b": b, "winner": None}
            if pts and week <= done_through:
                higher_seed, other = min(a, b), max(a, b)  # a tie goes to the higher seed
                game["a_pts"], game["b_pts"] = round(pts[a], 2), round(pts[b], 2)
                game["winner"] = higher_seed if pts[higher_seed] >= pts[other] else other
            games.append(game)
        rounds.append({"week": week, "name": round_title(weeks, week), "games": games})
        if any(g["winner"] is None for g in games):
            break
        alive = [g["winner"] for g in games]

    over = len(rounds) == len(weeks) and all(g["winner"] for g in rounds[-1]["games"])
    bracket = {
        "season": int(league.year),
        "weeks": weeks,
        "round_names": [round_title(weeks, w) for w in weeks],
        "reseed": reseed,
        "teams": teams,
        "rounds": rounds,
        "win_prob": win_prob,
        "h2h": h2h,
        "champion": None,
    }
    if over:
        bracket["champion"] = _champion(bracket, history)
    bracket["odds"] = title_odds(bracket)
    return bracket


def _champion(bracket, history):
    """The winner's page: who, how they got there, and how many that makes."""
    final = bracket["rounds"][-1]["games"][0]
    champ = final["winner"]
    runner_up = final["b"] if champ == final["a"] else final["a"]
    path = []
    for rnd in bracket["rounds"]:
        g = next(g for g in rnd["games"] if champ in (g["a"], g["b"]))
        if g["b"] is None:
            path.append({"round": rnd["name"], "week": rnd["week"], "bye": True})
            continue
        mine, theirs = ("a", "b") if g["a"] == champ else ("b", "a")
        path.append({"round": rnd["name"], "week": rnd["week"], "opponent": bracket["teams"][g[theirs]]["team"],
                     "score": f"{g[mine + '_pts']:.2f}-{g[theirs + '_pts']:.2f}"})
    t = bracket["teams"][champ]
    titles = history.titles(t["owner"]) if history else []
    return {
        "season": bracket["season"],
        "team": t["team"],
        "owner": t["owner"],
        "seed": champ,
        "record": t["record"],
        "runner_up": bracket["teams"][runner_up]["team"],
        "runner_up_owner": bracket["teams"][runner_up]["owner"],
        "path": path,
        "titles": titles,
    }


# ---------------------------------------------------------------- what's next + news

def next_games(bracket):
    """(week, round name, [(seed a, seed b), ...]) for the round about to be played, or None."""
    if not bracket or bracket["champion"]:
        return None
    rnd = bracket["rounds"][-1]
    return rnd["week"], rnd["name"], [(g["a"], g["b"]) for g in rnd["games"] if g["b"]]


def alive_teams(bracket):
    """Team names still playing for the title."""
    seeds = set()
    for g in bracket["rounds"][-1]["games"]:
        seeds |= {g["winner"]} if g["winner"] else {g["a"], g["b"]}
    return {bracket["teams"][s]["team"] for s in seeds}


ROUND_WORD = {"Championship": "championship", "Semifinals": "semifinal", "Quarterfinals": "quarterfinal"}


def bracket_events(bracket, all_teams):
    """
    DonBot's playoff beat. Every game in the bracket gets a post, however close
    or lopsided it was, plus a preview of each game coming up. Eliminated teams
    and consolation games are left alone.
    """
    if not bracket:
        return []
    teams, odds, events = bracket["teams"], bracket["odds"], []
    name = lambda s: teams[s]["team"]
    finished = [r for r in bracket["rounds"] if all(g["winner"] for g in r["games"])]
    upcoming = next_games(bracket)

    if finished:
        rnd = finished[-1]
        is_final = rnd["name"] == "Championship"
        for g in rnd["games"]:
            if g["b"] is None:
                continue
            w = g["winner"]
            l = g["b"] if w == g["a"] else g["a"]
            pts = {g["a"]: g["a_pts"], g["b"]: g["b_pts"]}
            event = {
                "type": "champion_crowned" if is_final else "playoff_result",
                "week": rnd["week"],
                "is_playoff": True,
                "playoff_round": ROUND_WORD.get(rnd["name"], "playoff"),
                "winner": name(w), "loser": name(l),
                "winner_seed": w, "loser_seed": l,
                "winner_score": pts[w], "loser_score": pts[l],
                "margin": round(pts[w] - pts[l], 2),
                "upset_by_seed": w > l,
                "loser_season_is_over": True,
            }
            if is_final:
                event["path_to_the_title"] = [
                    f"{p['round']}: first-round bye" if p.get("bye") else f"{p['round']}: beat {p['opponent']} {p['score']}"
                    for p in bracket["champion"]["path"]]
            elif upcoming:
                foe = next((b if a == w else a for a, b in upcoming[2] if w in (a, b)), None)
                if foe:
                    event["winner_plays_next"] = {"opponent": name(foe), "round": ROUND_WORD.get(upcoming[1], "playoff")}
            events.append(event)
    else:
        first = bracket["rounds"][0]
        events.append({
            "type": "playoff_field_set",
            "note": "The regular season is OVER and the bracket is final. Nobody is on the bubble anymore.",
            "seeds": {str(s): t["team"] for s, t in teams.items()},
            "first_round_bye": [name(g["a"]) for g in first["games"] if g["b"] is None],
            "title_odds": {t["team"]: f"{odds[s]['title']:.0f}%" for s, t in teams.items()},
            "missed_the_playoffs": [t for t in all_teams if t not in {x["team"] for x in teams.values()}],
        })

    if upcoming:
        week, rnd_name, games = upcoming
        for a, b in games:
            p = bracket["win_prob"][_key(a, b)]
            p = p if a < b else 1 - p
            events.append({
                "type": "playoff_preview",
                "upcoming_week": week,
                "playoff_round": ROUND_WORD.get(rnd_name, "playoff"),
                "home_team": name(a), "away_team": name(b),
                "home_seed": a, "away_seed": b,
                "win_odds": {name(a): f"{p * 100:.0f}%", name(b): f"{(1 - p) * 100:.0f}%"},
            })
    return events
