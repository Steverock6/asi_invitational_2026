"""Temporary, read-only: lists every playoff-week waiver claim so the spoiler results can be checked."""
import json, os
from collections import Counter
from datetime import datetime, timezone, timedelta
from espn_api.football import League
from find_spoilers import get, added_player, playoff_picture
from transactions import _owner_by_team_id, _Players

for year in range(2019, int(os.environ["LEAGUE_YEAR"]) + 1):
    lg = League(league_id=int(os.environ["LEAGUE_ID"]), year=year, espn_s2=os.environ["ESPN_S2"], swid=os.environ["ESPN_SWID"])
    weeks, made, lost = playoff_picture(lg)
    own, pl = _owner_by_team_id(lg), _Players(lg)
    h = {"x-fantasy-filter": json.dumps({"transactions": {"filterType": {"value": ["WAIVER", "WAIVER_ERROR", "FREEAGENT"]}}})}
    tx = {}
    for p in [None] + list(range(0, 19)):
        q = {"view": "mTransactions2"}
        if p is not None: q["scoringPeriodId"] = p
        for t in get(lg, q, h).get("transactions") or []: tx[t["id"]] = t
    print(f"\n=== {year} weeks={weeks} reg={lg.settings.reg_season_count} spots={lg.settings.playoff_team_count} teams={len(lg.teams)}")
    acq = get(lg, {"view": "mSettings"}).get("settings", {}).get("acquisitionSettings")
    print("acq", json.dumps(acq))
    print("by type/status", dict(Counter(f"{t['type']}/{t.get('status')}" for t in tx.values())))
    print("waiver claims by week", sorted(Counter(t.get("scoringPeriodId") for t in tx.values() if t["type"].startswith("WAIVER")).items()))
    print("FA adds by week", sorted(Counter(t.get("scoringPeriodId") for t in tx.values() if t["type"] == "FREEAGENT" and t.get("status") == "EXECUTED" and added_player(t)).items()))
    rows = [t for t in tx.values() if (t.get("scoringPeriodId") or 0) >= (weeks[0] - 1) and added_player(t) and (t["type"] != "FREEAGENT" or t["teamId"] not in made or lost.get(t["teamId"], 99) < t["scoringPeriodId"])]
    for t in sorted(rows, key=lambda t: (t["scoringPeriodId"], added_player(t), t.get("status") != "EXECUTED")):
        if t.get("status") != "PENDING" or year == int(os.environ["LEAGUE_YEAR"]): continue  # leftovers from finished seasons only
        ms = t.get("processDate") or t.get("proposedDate") or 0
        w, tm = t["scoringPeriodId"], t["teamId"]
        st = "IN " if tm in made and lost.get(tm, 99) >= w else "OUT"
        print(f"w{w} {datetime.fromtimestamp(ms/1000, timezone(timedelta(hours=-5))):%a %m-%d %H:%M} {t['type'][:6]} {st} {own.get(tm)} | {pl.name(added_player(t))} ${t.get('bidAmount')} {t.get('status')}")
