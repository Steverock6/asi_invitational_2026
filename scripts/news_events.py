"""
Scans the most recently completed week for newsworthy events: blowouts,
nail-biters, upset wins, teams that jumped or dropped sharply in the
power rankings, and — during the stretch run — the playoff picture itself.

This module only extracts FACTS (as plain dicts) — no writing happens
here. That separation matters: the AI news generator downstream should
only ever be given these facts and never asked to invent details.

Playoff awareness:
- Late in the regular season, a "playoff_picture" event summarizes who's in
  and who's on the bubble. It stops once the last regular-season week is
  final, because by then the field is set.
- Playoff games are not covered here. scripts/playoffs.py (bracket_events)
  writes up every bracket game instead.
"""

from power_rankings import _scoreboard, last_completed_week

BLOWOUT_MARGIN = 40
NAIL_BITER_MARGIN = 8
RANK_JUMP_THRESHOLD = 3
PLAYOFF_PUSH_WEEKS = 2  # how many weeks before the last one count as "the push"


def get_most_recent_completed_week(league):
    """Returns the last week number that has final scores."""
    return max(last_completed_week(league), 1)


def get_season_phase(league, week):
    """Returns one of: "regular_season", "playoff_push", "final_week", "playoffs"."""
    reg_season_weeks = league.settings.reg_season_count
    if week > reg_season_weeks:
        return "playoffs"
    if week == reg_season_weeks:
        return "final_week"
    if week >= reg_season_weeks - PLAYOFF_PUSH_WEEKS:
        return "playoff_push"
    return "regular_season"


def get_matchup_events(league, week):
    """Returns blowout / nail-biter events for a given week."""
    events = []
    matchups = _scoreboard(league, week)

    for m in matchups:
        if not (hasattr(m, "home_team") and hasattr(m, "away_team")):
            continue
        if m.home_team is None or m.away_team is None:
            continue

        home_name = m.home_team.team_name
        away_name = m.away_team.team_name
        home_score = m.home_score
        away_score = m.away_score
        margin = abs(home_score - away_score)

        winner = home_name if home_score > away_score else away_name
        loser = away_name if home_score > away_score else home_name
        winner_score = max(home_score, away_score)
        loser_score = min(home_score, away_score)

        base_event = {
            "week": week,
            "winner": winner,
            "loser": loser,
            "winner_score": winner_score,
            "loser_score": loser_score,
            "margin": round(margin, 1),
        }

        if margin >= BLOWOUT_MARGIN:
            events.append({**base_event, "type": "blowout"})
        elif margin <= NAIL_BITER_MARGIN:
            events.append({**base_event, "type": "nail_biter"})

    return events


def get_upset_events(league, week, rankings_df):
    """
    Flags games where the lower-ranked (worse power score) team beat the
    higher-ranked team, using this week's power rankings as the basis.
    """
    events = []
    rank_by_team = {row["Team"]: row["Rank"] for _, row in rankings_df.iterrows()}
    matchups = _scoreboard(league, week)

    for m in matchups:
        if not (hasattr(m, "home_team") and hasattr(m, "away_team")):
            continue
        if m.home_team is None or m.away_team is None:
            continue

        home_name = m.home_team.team_name
        away_name = m.away_team.team_name
        home_score = m.home_score
        away_score = m.away_score

        if home_name not in rank_by_team or away_name not in rank_by_team:
            continue

        winner = home_name if home_score > away_score else away_name
        loser = away_name if home_score > away_score else home_name
        winner_rank = rank_by_team[winner]
        loser_rank = rank_by_team[loser]

        if winner_rank - loser_rank >= 4:
            events.append(
                {
                    "type": "upset",
                    "week": week,
                    "winner": winner,
                    "loser": loser,
                    "winner_score": max(home_score, away_score),
                    "loser_score": min(home_score, away_score),
                    "winner_power_rank": int(winner_rank),
                    "loser_power_rank": int(loser_rank),
                }
            )

    return events


def get_ranking_movement_events(current_rankings_df, previous_rankings_df):
    """Compares this week's power rankings to last week's and flags teams that moved sharply."""
    if previous_rankings_df is None:
        return []

    events = []
    prev_rank_by_team = {row["Team"]: row["Rank"] for _, row in previous_rankings_df.iterrows()}

    for _, row in current_rankings_df.iterrows():
        team = row["Team"]
        current_rank = row["Rank"]
        if team not in prev_rank_by_team:
            continue
        previous_rank = prev_rank_by_team[team]
        change = previous_rank - current_rank

        if abs(change) >= RANK_JUMP_THRESHOLD:
            events.append(
                {
                    "type": "rank_jump" if change > 0 else "rank_drop",
                    "team": team,
                    "previous_power_rank": int(previous_rank),
                    "current_power_rank": int(current_rank),
                    "spots": int(abs(change)),
                }
            )

    return events


def get_playoff_picture_event(league, phase):
    """
    Down the stretch, summarizes who's currently in playoff position and
    who's on the bubble.
    """
    if phase != "playoff_push":
        return None

    playoff_team_count = getattr(league.settings, "playoff_team_count", 4)

    standings = sorted(
        league.teams,
        key=lambda t: (t.wins, t.points_for),
        reverse=True,
    )

    teams_in = [t.team_name for t in standings[:playoff_team_count]]
    teams_bubble = [t.team_name for t in standings[playoff_team_count:playoff_team_count + 2]]

    if not teams_in and not teams_bubble:
        return None

    return {
        "type": "playoff_picture",
        "teams_in": teams_in,
        "teams_on_bubble": teams_bubble,
    }


def get_weekly_events(league, current_rankings_df, previous_rankings_df=None):
    """Runs all detectors and returns a combined list of event facts. Nothing in the playoffs (see playoffs.py)."""
    week = get_most_recent_completed_week(league)
    phase = get_season_phase(league, week)
    if phase == "playoffs":
        return []

    events = []
    events.extend(get_matchup_events(league, week))
    events.extend(get_upset_events(league, week, current_rankings_df))
    events.extend(get_ranking_movement_events(current_rankings_df, previous_rankings_df))

    picture_event = get_playoff_picture_event(league, phase)
    if picture_event:
        events.append(picture_event)

    return events


if __name__ == "__main__":
    from espn_connector import get_league
    from power_rankings import calculate_power_rankings

    league = get_league()
    rankings = calculate_power_rankings(league)
    events = get_weekly_events(league, rankings)
    print(f"Found {len(events)} newsworthy events.")
    for e in events:
        print(e)

