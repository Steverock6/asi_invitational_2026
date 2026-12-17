"""
Finds every "playoff spoiler": a waiver claim won by a team with no shot at the
title, on a player a playoff team also bid on.

Run it from the Actions tab: "Find Spoilers" -> Run workflow. It writes
  data/playoff_spoilers.png   the image to download and share
  data/playoff_spoilers.json  the same results as data
and prints everything in the log.

Only ESPN's championship bracket counts as "the playoffs". The toilet bowl and
every other consolation game are ignored, so a team is OUT of the title hunt if it
  - was already mathematically eliminated during the regular season, or
  - missed the playoffs (it's in the toilet bowl), or
  - already lost a championship-bracket game, even if it's still playing for a place.

"Mathematically eliminated" means no mix of results in the games left could get it
into the playoffs, even if it won every Points For tiebreaker. During the regular
season the team it beat has to be one that went on to make the playoffs; during the
playoffs it has to be one still alive that week.
"""

import json
import math
import os
from collections import defaultdict

from espn_api.football import League
from scipy.optimize import Bounds, LinearConstraint, milp

from playoffs import round_title
from transactions import _owner_by_team_id, _Players

FIRST_YEAR = 2019  # ESPN has no transaction log for this league before 2019
SAME_RUN_MS = 60 * 60 * 1000  # claims processed within an hour of each other are one waiver run
OUTBID = "FAILED_INVALIDPLAYERSOURCE"
REASONS = {
    OUTBID: "outbid",
    "FAILED_AUCTIONBUDGETEXCEEDED": "not enough FAAB",
    "FAILED_ROSTERLIMIT": "roster full",
    "FAILED_POSITIONLIMIT": "position limit",
    "FAILED_PLAYERALREADYDROPPED": "drop already gone",
}


def reason(status):
    return REASONS.get(status, "claim failed")


# ---------------------------------------------------------------- reading ESPN

def get(league, params, headers=None):
    data = league.espn_request.league_get(params=params, headers=headers)
    if isinstance(data, list):
        data = data[0] if data else {}
    return data


def waiver_claims(league):
    """Every processed claim this season, winners and losers. Pending and canceled ones are skipped."""
    headers = {"x-fantasy-filter": json.dumps(
        {"transactions": {"filterType": {"value": ["WAIVER", "WAIVER_ERROR"]}}})}
    claims = {}
    for period in range(0, 19):
        data = get(league, {"view": "mTransactions2", "scoringPeriodId": period}, headers)
        for t in data.get("transactions") or []:
            status = t.get("status") or ""
            if status == "EXECUTED" or status.startswith("FAILED"):
                claims[t.get("id")] = t
    return list(claims.values())


def added_player(claim):
    return next((i.get("playerId") for i in claim.get("items") or [] if i.get("type") == "ADD"), None)


def playoff_picture(league):
    """(playoff weeks, teams that made the playoffs, {team id: week it was knocked out})."""
    spots = int(league.settings.playoff_team_count or 0)
    reg = league.settings.reg_season_count
    weeks = [reg + 1 + i for i in range(math.ceil(math.log2(spots)))] if spots > 1 else []
    seed = {t.team_id: t.standing or 99 for t in league.teams}
    made, lost = set(), {}
    for g in get(league, {"view": "mMatchupScore"}).get("schedule") or []:
        if g.get("playoffTierType") != "WINNERS_BRACKET":
            continue  # regular season, toilet bowl or another consolation game
        home, away = (g.get("home") or {}).get("teamId"), (g.get("away") or {}).get("teamId")
        made |= {t for t in (home, away) if t}
        if not home or not away:
            continue
        if g.get("winner") in ("HOME", "AWAY"):
            lost[away if g["winner"] == "HOME" else home] = g["matchupPeriodId"]
        elif g.get("winner") == "TIE":  # the higher seed advances
            lost[max(home, away, key=lambda t: seed.get(t, 99))] = g["matchupPeriodId"]
    if len(made) < spots:  # mid-playoffs, a team on a bye may not be in a game yet
        made |= {t for t, s in seed.items() if s <= spots}
    return weeks, made, lost


def _can_still_make_it(team, wins, games_left, spots):
    """Is there any way for this team to finish in a playoff spot? It wins out and wins every tiebreaker;
    then we look for the results elsewhere that leave the fewest teams with more wins than it."""
    best = wins[team] + sum(team in g for g in games_left)
    others = [t for t in wins if t != team]
    if sum(wins[t] > best for t in others) >= spots:
        return False
    games = [g for g in games_left if team not in g]
    if not games:
        return True
    # one 0/1 choice per game (1 = first team wins), plus one 0/1 flag per team that ends up ahead
    n, size = len(games), len(games) + len(others)
    rows, limits = [], []
    for k, t in enumerate(others):
        row, base = [0] * size, wins[t]
        for i, (a, b) in enumerate(games):
            if t == a:
                row[i] = 1
            elif t == b:
                row[i] = -1
                base += 1
        row[n + k] = -len(games_left) - len(wins) * 20
        rows.append(row)
        limits.append(best - base)
    result = milp([0] * n + [1] * len(others), integrality=[1] * size, bounds=Bounds(0, 1),
                  constraints=LinearConstraint(rows, ub=limits))
    if not result.success:
        raise RuntimeError(f"elimination math failed: {result.message}")
    return round(result.fun) < spots


def elimination_weeks(league, made):
    """{team id: {week: record going into it}} for every week a team was already eliminated."""
    reg, spots = league.settings.reg_season_count, int(league.settings.playoff_team_count or 0)
    games = [g for g in get(league, {"view": "mMatchupScore"}).get("schedule") or []
             if g["matchupPeriodId"] <= reg and (g.get("home") or {}).get("teamId") and (g.get("away") or {}).get("teamId")]
    out = {}
    for week in range(reg, 1, -1):  # once a team is out it stays out, so work backwards
        wins, losses = {t.team_id: 0 for t in league.teams}, {t.team_id: 0 for t in league.teams}
        left = []
        for g in games:
            home, away = g["home"]["teamId"], g["away"]["teamId"]
            if g["matchupPeriodId"] >= week:
                left.append((home, away))
            elif g.get("winner") in ("HOME", "AWAY"):
                w, l = (home, away) if g["winner"] == "HOME" else (away, home)
                wins[w] += 1
                losses[l] += 1
            else:  # a tie is half a win each
                for t in (home, away):
                    wins[t] += 0.5
                    losses[t] += 0.5
        for t in wins:
            if t not in made and (week == reg or week + 1 in out.get(t, {})) \
                    and not _can_still_make_it(t, wins, left, spots):
                out.setdefault(t, {})[week] = f"{wins[t]:g}-{losses[t]:g}"
    return out


def same_run(win, other):
    a, b = win.get("processDate"), other.get("processDate")
    if a and b:
        return abs(a - b) <= SAME_RUN_MS
    return win.get("scoringPeriodId") == other.get("scoringPeriodId")  # ESPN sometimes leaves the time blank


def season_spoilers(league):
    """Everything worth knowing about one season."""
    claims = waiver_claims(league)
    weeks, made, lost = playoff_picture(league)
    eliminated = elimination_weeks(league, made)
    owner, players = _owner_by_team_id(league), _Players(league)

    def alive(team_id, week):
        return team_id in made and lost.get(team_id, 99) >= week

    by_player = defaultdict(list)
    for c in claims:
        if added_player(c):
            by_player[added_player(c)].append(c)

    spoilers = []
    for player, bids in by_player.items():
        for win in bids:
            week, team = win.get("scoringPeriodId") or 0, win.get("teamId")
            if win["status"] != "EXECUTED":
                continue
            if week in weeks:
                if alive(team, week):
                    continue
                rnd = round_title(weeks, week)
                why = f"lost in the {round_title(weeks, lost[team])}" if team in made else "missed the playoffs"
            elif week in eliminated.get(team, {}):
                rnd, why = "Regular season", f"already eliminated at {eliminated[team][week]}"
            else:
                continue
            beaten = {}  # a team can put in several claims on one player; keep its best
            for b in bids:
                if b["status"] == "EXECUTED" or not same_run(win, b) or not alive(b.get("teamId"), week):
                    continue
                best = beaten.get(b["teamId"])
                if best is None or (b.get("bidAmount") or 0) > (best.get("bidAmount") or 0):
                    beaten[b["teamId"]] = b
            if not beaten:
                continue
            spoilers.append({
                "season": int(league.year),
                "week": week,
                "round": rnd,
                "winner": owner.get(team, "Unknown"),
                "winner_status": why,
                "player": players.name(player),
                "bid": win.get("bidAmount") or 0,
                "beat": [{"owner": owner.get(b["teamId"], "Unknown"), "bid": b.get("bidAmount") or 0,
                          "reason": reason(b["status"])}
                         for b in sorted(beaten.values(), key=lambda b: -(b.get("bidAmount") or 0))],
            })
    spoilers.sort(key=lambda s: (s["week"], -s["bid"]))
    losing = [c for c in claims if c["status"] != "EXECUTED"]
    return {
        "season": int(league.year),
        "winning_claims": len(claims) - len(losing),
        "losing_claims": len(losing),
        "losing_claims_with_player": sum(added_player(c) is not None for c in losing),
        "title_hunt": {round_title(weeks, w): sorted(owner.get(t, "?") for t in made if alive(t, w))
                       for w in weeks if w == weeks[0] or w - 1 in lost.values()},  # skip rounds not set yet
        "eliminated_before_week": {owner.get(t, "?"): min(w) for t, w in sorted(eliminated.items(), key=lambda x: min(x[1]))},
        "spoilers": spoilers,
    }


# ---------------------------------------------------------------- the image

BG, CARD, LINE = "#0b1220", "#121b2e", "#26324d"
TEXT, DIM, GOLD, GREEN, RED = "#f1f3f6", "#93a0b8", "#f4b93e", "#6fd08c", "#e0616f"
W, PAD, INNER = 1080, 48, 36


def _font(weight, size):
    from PIL import ImageFont
    path = f"/usr/share/fonts/opentype/inter/Inter-{weight}.otf"
    return ImageFont.truetype(path, size) if os.path.exists(path) else ImageFont.load_default(size)


def _wrap(draw, text, font, width):
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if line and draw.textlength(trial, font=font) > width:
            lines.append(line)
            line = word
        else:
            line = trial
    return lines + [line]


def _fit(draw, text, weight, size, width):
    font = _font(weight, size)
    while size > 20 and draw.textlength(text, font=font) > width:
        size -= 2
        font = _font(weight, size)
    return font


def draw_image(spoilers, seasons, not_judged, path):
    """One card per spoiler, newest first."""
    from PIL import Image, ImageDraw
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    span = f"{min(seasons)}\u2013{max(seasons)}" if len(seasons) > 1 else "".join(map(str, seasons)) or "No seasons"
    f_note, f_small = _font("Regular", 27), _font("SemiBold", 25)
    f_row, f_bid = _font("SemiBold", 33), _font("Bold", 33)
    intro = _wrap(probe, "Waiver players won by someone with no shot at the title, over a playoff team that also bid.", _font("Regular", 31), W - 2 * PAD)
    notes = ("Regular season: the winner was already mathematically eliminated. Playoffs: only the "
             "championship bracket counts, not the toilet bowl.")
    if not_judged:
        notes += f" ESPN has no losing bids for {', '.join(map(str, not_judged))}, so those seasons aren't covered."
    notes = _wrap(probe, notes, f_note, W - 2 * PAD)

    ordered = sorted(spoilers, key=lambda s: (-s["season"], -s["week"], -s["bid"]))
    heights = [298 + 48 * len(s["beat"]) for s in ordered]
    top = 48 + 78 + 14 + 42 * len(intro) + 30
    body = sum(h + 24 for h in heights) if ordered else 190
    img = Image.new("RGB", (W, top + body + 20 + 38 * len(notes) + 44), BG)
    d = ImageDraw.Draw(img)

    d.text((PAD, 48), "PLAYOFF SPOILERS", font=_font("ExtraBold", 66), fill=GOLD)
    d.text((W - PAD, 78), span, font=_font("SemiBold", 33), fill=DIM, anchor="ra")
    for i, line in enumerate(intro):
        d.text((PAD, 140 + 42 * i), line, font=_font("Regular", 31), fill=TEXT)

    left, right, y = PAD + INNER, W - PAD - INNER, top
    for s, h in zip(ordered, heights):
        d.rounded_rectangle((PAD, y, W - PAD, y + h), 20, fill=CARD)
        d.text((left, y + 30), f"{s['season']} {s['round']}", font=_font("Bold", 31), fill=GOLD)
        d.text((right, y + 33), f"Week {s['week']}", font=_font("Regular", 28), fill=DIM, anchor="ra")
        bid = f"${s['bid']}"
        f_big = _font("ExtraBold", 54)
        room = right - left - d.textlength(bid, font=f_big) - 30
        d.text((left, y + 138), s["player"], font=_fit(d, s["player"], "ExtraBold", 54, room), fill=TEXT, anchor="ls")
        d.text((right, y + 138), bid, font=f_big, fill=GREEN, anchor="rs")
        won = f"Won by {s['winner']}"
        d.text((left, y + 186), won, font=f_row, fill=TEXT, anchor="ls")
        x = left + d.textlength(won, font=f_row) + 14
        status = f"({s['winner_status']})"
        d.text((x, y + 186), status, font=_fit(d, status, "Regular", 28, right - x), fill=DIM, anchor="ls")
        d.line((left, y + 214, right, y + 214), fill=LINE, width=2)
        d.text((left, y + 232), "BEAT (MADE THE PLAYOFFS)" if s["round"] == "Regular season"
               else "BEAT (STILL IN THE TITLE HUNT)", font=f_small, fill=RED)
        for i, b in enumerate(s["beat"]):
            base = y + 304 + 48 * i
            d.text((left, base), b["owner"], font=f_row, fill=TEXT, anchor="ls")
            if b["reason"] != "outbid":
                x = left + d.textlength(b["owner"], font=f_row) + 14
                d.text((x, base), f"({b['reason']})", font=_font("Regular", 28), fill=DIM, anchor="ls")
            d.text((right, base), f"${b['bid']}", font=f_bid, fill=DIM, anchor="rs")
        y += h + 24
    if not ordered:
        d.rounded_rectangle((PAD, y, W - PAD, y + 160), 20, fill=CARD)
        d.text((W / 2, y + 80), "None found" if seasons else "No losing bids to check", font=_font("Bold", 42), fill=TEXT, anchor="mm")
        y += 190
    for i, line in enumerate(notes):
        d.text((PAD, y + 20 + 38 * i), line, font=f_note, fill=DIM)
    img.save(path)


# ---------------------------------------------------------------- run it

def main():
    seasons, failed = [], []
    for year in range(FIRST_YEAR, int(os.environ["LEAGUE_YEAR"]) + 1):
        try:
            league = League(league_id=int(os.environ["LEAGUE_ID"]), year=year,
                            espn_s2=os.environ["ESPN_S2"], swid=os.environ["ESPN_SWID"])
            s = season_spoilers(league)
        except Exception as e:
            print(f"\n{year}: COULDN'T LOAD ({e})")
            failed.append(year)
            continue
        seasons.append(s)
        print(f"\n{year}: {len(s['spoilers'])} spoiler(s) | {s['winning_claims']} winning claims, "
              f"{s['losing_claims']} losing claims ({s['losing_claims_with_player']} with a player attached)")
        for rnd, names in s["title_hunt"].items():
            print(f"    {rnd}, still in it: {', '.join(names)}")
        print(f"    Eliminated before the playoffs (from week): {s['eliminated_before_week'] or 'nobody'}")
        for x in s["spoilers"]:
            beat = ", ".join(f"{b['owner']} ${b['bid']} ({b['reason']})" for b in x["beat"])
            print(f"    ** {x['round']}: {x['winner']} ({x['winner_status']}) won {x['player']} in Week {x['week']} for ${x['bid']} over {beat}")
    if failed:
        # don't replace a good image with one that's quietly missing seasons
        raise SystemExit(f"\nStopped: couldn't load {', '.join(map(str, failed))}. Nothing was saved. Try running it again.")

    judged = [s["season"] for s in seasons if s["losing_claims_with_player"]]
    not_judged = [s["season"] for s in seasons if not s["losing_claims_with_player"]]
    spoilers = [x for s in seasons for x in s["spoilers"]]
    print(f"\nTOTAL: {len(spoilers)} spoiler(s). Seasons covered: {judged or 'none'}")
    if not_judged:
        print(f"ESPN returned no losing bids for {not_judged}, so those can't be judged (not the same as zero).")
    with open("data/playoff_spoilers.json", "w") as f:
        json.dump({"covered": judged, "not_covered": not_judged, "seasons": seasons}, f, indent=1)
    draw_image(spoilers, judged, not_judged, "data/playoff_spoilers.png")
    print("Saved data/playoff_spoilers.png")


if __name__ == "__main__":
    main()
