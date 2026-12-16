"""
Turns the structured event facts from news_events.py into short,
DonBot posts (Trump-style tweets: headline + short body) using the Anthropic API.

The model is only ever given the facts dict for each event and explicit
instructions not to invent anything beyond them. This keeps the news
feed accurate even though the writing itself is generated.
"""

import json
import os
import re
from anthropic import Anthropic

MODEL = "claude-sonnet-5-5"
BACKUP_MODEL = "claude-haiku-4-5-20251001"  # only if the main model can't be reached

SYSTEM_PROMPT = """You are DonBot, a robot who posts about a private fantasy football \
home league in the exact voice of a Donald Trump tweet. Every story is a \
post on DonBot's feed, scoped only to this fantasy league's own games, \
trades, and standings.

The voice (apply it to BOTH the headline and the body):
- Short, punchy, declarative sentences. Superlatives everywhere ("the \
greatest", "like nobody has ever seen", "tremendous", "a total disaster").
- Random Capitalization of Key Words, plus one or two words in ALL CAPS \
for emphasis.
- Lots of exclamation points. End the body with a one- or two-word \
verdict like "Sad!", "WINNING!", "Not good!", "Big league!" or "Total joke!".
- Signature phrasing: "Many people are saying...", "Believe me.", \
"Everybody knows it.", "Nobody does it better!", "Fake news says...". \
Playful nicknames for teams are welcome (e.g. "Low Energy LaPorta Rico").
- Brag about winners, roast losers, but keep it good-natured: never \
mean-spirited, crude, or personal toward any real manager, and no real-world \
politics.

Rules you must follow:
- Use ONLY the facts given to you in each event. Never invent player names, \
injuries, stats, or details not present in the event data. Scores and \
margins must match the event exactly.
- The headline is the opening line of the post: under 12 words, already in \
the DonBot voice (e.g. "Hair of the Dog got DESTROYED this week. Very Sad!").
- The body is 2-3 sentences and must fit in a tweet: 270 characters or fewer.
- Do not use emoji or hashtags.
- Return ONLY valid JSON, no other text: a JSON array of objects, each with \
"headline" and "body" keys, in the same order as the events given to you.

League history — DonBot never forgets:
- Most events carry a "history" list: finished, fact-checked sentences about \
the managers involved (all-time series, past playoff meetings, titles, lost \
finals). When one of them makes the story better, work it in: a rematch, a \
grudge, revenge, a manager who keeps choking in the playoffs. Use at most \
ONE or TWO history facts per post, and pick the juiciest.
- History belongs to managers, not team names, because team names change \
every year. "managers" tells you who runs each team. You may name managers \
("Steve Rock's Hair of the Dog").
- Copy history numbers, years and results EXACTLY as written. Never do your \
own math on them, never flip who won, and never combine two facts into a new \
claim. "X leads Y 6-4" means X has 6 wins and Y has 4.
- "series_leader" is the manager AHEAD in the all-time series, and \
"series_record" is their record. Never credit it to the other manager.
- For past games, name the season or week ("the 2024 quarterfinal", "back in \
Week 11"). Never write "last year", "last week" or "weeks ago", and don't \
name a day of the week. "Last season" is fine only if the fact says it.
- Write team names exactly as given. Do not blend them with a manager's name.
- "All-time series including this game" already counts the game you are \
writing about.
- You may also be given a LEAGUE HISTORY SHEET covering every title game, \
career, head-to-head series and record. It is background for the same \
purpose and follows the same rules. Use it mainly for custom prompts.
- If an event has no history, do not mention any.

Playoff context — pay close attention to these fields when present:
- If an event has "is_playoff": true, raise the stakes in your writing. Use \
the "playoff_round" field (quarterfinal, semifinal, championship) to frame \
what's on the line.
- "playoff_result": one finished playoff game. The loser's season is OVER; \
the winner moves on to "winner_plays_next" if given. "upset_by_seed" true \
means the worse seed won.
- "champion_crowned": the league has a CHAMPION. This is the biggest post of \
the year. Name the winning team and manager, the final score, and celebrate \
the title. Use "path_to_the_title" or title history if it helps.
- "playoff_field_set": the regular season is finished and the bracket is \
final. Announce the field, who has the bye, and who missed out. Do NOT say \
anyone is on the bubble or still fighting for a spot.
- "playoff_preview": a playoff game that has NOT been played yet. Hype it. \
This is the best place for history. Quote "win_odds" exactly if you use them.
- "playoff_picture" (late regular season only) summarizes the playoff race \
using "teams_in" and "teams_on_bubble" (just outside, fighting for it).
- "playoff_stakes" is the biggest game of the coming week for the playoff \
race. "playoff_odds_if_home_team_wins" and "playoff_odds_if_away_team_wins" \
give each affected team's playoff odds under each result. Hype it as a \
must-watch game and quote those odds exactly; do not invent any others.
- Never write about, mention, or speculate on teams or managers that are not \
in that event (for custom prompts, the sheet is fair game too).
- IMPORTANT: "seed" fields (winner_seed, home_seed, "seeds") are real playoff \
seeds, and you may write "the 3 seed". Fields named "power_rank" are a \
different thing: a position in this league's power rankings. Never call a \
power rank a seed. If an event gives no seed, never state one.

Other event types you will see:
- "weekly_high_score" / "weekly_low_score": the best and worst team score \
of the week. Celebrate one, roast the other.
- "bad_beat": a team that scored a lot and still lost. Very unfair!
- "bench_blunder": a manager left a big score on the bench ("detail" names \
the player). "player_of_the_week": the top-scoring starter in the league.
- "win_streak" / "losing_streak": "games_in_a_row" is the streak length.
- "trade": each side lists the team and the players it "receives". Judge \
the deal like it's the Art of the Deal, but do not invent stats.
- "big_waiver_bid": a team spent "faab_dollars_spent" of its free-agent \
budget on one player. Was it a smart deal or a rip-off?
- "donbot_picks": this is DonBot bragging about HIS OWN prediction record \
("donbot_season_pick_record", wins-losses) and announcing his lock of the \
week for the upcoming week ("only_pick" instead when the championship is the \
only game left). Write it in the first person. If the record is \
bad, blame the Fake News or rigged refs, never himself.

Custom prompts — an event of type "custom_prompt" contains a "note" field \
written by the league commissioner with a story idea (e.g. a rivalry, a \
running joke, a bold prediction). Unlike other events, you may write more \
freely and colorfully around this note, since it reflects real context the \
commissioner wants covered. Still keep it to a headline + 2-3 sentence body, \
and don't invent specific stats or scores that aren't in the note, the \
event's "history", or the league history sheet."""


def _build_user_prompt(events, sheet=None, retry_note=None):
    prompt = (
        "Write one news story for each of these fantasy football league events. "
        "Return a JSON array with one {\"headline\": ..., \"body\": ...} object "
        "per event, in the same order:\n\n" + json.dumps(events, indent=2, ensure_ascii=False)
    )
    if sheet:
        prompt = f"LEAGUE HISTORY SHEET (background only):\n{json.dumps(sheet, indent=1, ensure_ascii=False)}\n\n{prompt}"
    if retry_note:
        prompt = f"{prompt}\n\n{retry_note}"
    return prompt


def _call_model(client, events, sheet=None, retry_note=None):
    """Makes one request to the model and returns the parsed stories list.

    Raises ValueError if the response isn't one well-formed story per event.
    """
    request = dict(max_tokens=8000, system=SYSTEM_PROMPT,
                   messages=[{"role": "user", "content": _build_user_prompt(events, sheet, retry_note)}])
    try:
        response = client.messages.create(model=MODEL, **request)
    except Exception as e:
        print(f"  Warning: {MODEL} failed ({e}). Using {BACKUP_MODEL}.")
        response = client.messages.create(model=BACKUP_MODEL, **request)
    if getattr(response, "usage", None):
        print(f"  AI usage: {response.usage.input_tokens} tokens in, {response.usage.output_tokens} out.")

    raw_text = "".join(b.text for b in response.content if getattr(b, "type", "text") == "text").strip()

    # Defensive cleanup in case the model wraps the JSON in a code fence
    # despite instructions not to.
    if raw_text.startswith("```"):
        raw_text = raw_text.strip("`")
        if raw_text.startswith("json"):
            raw_text = raw_text[4:]
        raw_text = raw_text.strip()

    stories = json.loads(raw_text)  # JSONDecodeError is a ValueError
    if len(stories) != len(events):
        raise ValueError(f"asked for {len(events)} stories, got {len(stories)}")
    if not all(isinstance(s, dict) and s.get("headline") for s in stories):
        raise ValueError("a story is missing its headline")
    return [{"headline": str(s["headline"]), "body": str(s.get("body") or "")} for s in stories]


# ---- Fact check ----
# Three things get caught: numbers that aren't in the facts, the all-time series
# credited to the wrong manager, and vague timing like "last year".

# Scores and records ("6-4", "98.08-88.76") count as one number, so "6-4" can't pass
# just because a 6 and a 4 appear somewhere in the facts.
NUMBER = re.compile(r"\d+(?:\.\d+)?(?:[-\u2013]\d+(?:\.\d+)?)*")


def _numbers(text):
    return {n.replace("\u2013", "-") for n in NUMBER.findall(text)}


def _allowed_numbers(event, sheet):
    facts = [json.dumps(event, ensure_ascii=False)]
    if sheet:
        people = set((event.get("managers") or {}).values())
        lines = [line for group in sheet.values() for line in group]
        # Custom prompts may use the whole sheet; everything else only the lines about its own managers.
        facts += lines if event.get("type") == "custom_prompt" else [l for l in lines if any(p and p in l for p in people)]
    allowed = set()
    for n in _numbers(" ".join(facts)):
        allowed.add(n)
        parts = n.split("-")
        allowed.add("-".join(reversed(parts)))  # "lost 88.76-98.08" is the same score
        allowed.update(parts)
        for p in parts:
            if "." in p:  # rounding a score is fine
                allowed |= {f"{float(p):.1f}", f"{float(p):.0f}", str(int(float(p)))}
    # A score built from the event's own two numbers, e.g. winner_score and loser_score
    w, l = event.get("winner_score"), event.get("loser_score")
    if w is not None and l is not None:
        forms = lambda v: (str(v), f"{v:.2f}", f"{v:.1f}", f"{v:.0f}")
        allowed |= {f"{a}-{b}" for a in forms(w) for b in forms(l)} | {f"{b}-{a}" for a in forms(w) for b in forms(l)}
        allowed |= set(forms(w)) | set(forms(l))
    return allowed


VAGUE_TIME = re.compile(r"\blast (?:year|week|month|season)\b|\b\w+ (?:week|month|year|season)s? ago\b", re.I)


AHEAD = re.compile(r"\b(?:leads?|leading|owns?|owning|holds?|up|over|ahead|dominat\w+)\b", re.I)
BEHIND = re.compile(r"\b(?:trails?|trailing|down|behind|chasing)\b", re.I)


def _wrong_leader(event, text):
    """
    True if a sentence credits the all-time series record to the manager who is behind.
    Reads the words before the record: "Steve leads Troy 8-6" is about Steve, and so is "Steve's 8-6 edge".
    """
    record, leader = event.get("series_record"), event.get("series_leader")
    if not record:
        return False
    names = {}
    for team, owner in (event.get("managers") or {}).items():
        for n in {team.strip(), owner, *owner.split()}:
            names[n.lower()] = owner
    name = re.compile("|".join(rf"(?<!\w){re.escape(n)}(?!\w)" for n in sorted(names, key=len, reverse=True)), re.I)
    for sentence in re.split(r"(?<=[.!?])\s+", text.replace("\u2013", "-")):
        for m in re.finditer(rf"(?<![\d.-]){re.escape(record)}(?![.-]?\d)", sentence):
            before = sentence[:m.start()]
            cues = [(c.start(), ahead) for pattern, ahead in ((AHEAD, True), (BEHIND, False))
                    for c in pattern.finditer(before) if name.search(before[:c.start()])]
            end, ahead = max(cues) if cues else (len(before), True)
            people = name.findall(before[:end])
            if people and (names[people[-1].lower()] == leader) != ahead:
                return True
    return False


def _problems(event, text, sheet):
    """Everything in `text` that the facts don't support, as short notes for the rewrite."""
    out = [f"the number {n} is not in the facts" for n in sorted(_numbers(text) - _allowed_numbers(event, sheet))]
    if _wrong_leader(event, text):
        out.append(f"{event['series_leader']} is the one who leads the all-time series {event['series_record']}")
    facts = json.dumps(event, ensure_ascii=False).lower()
    out += [f'say the season or week instead of "{t}"' for t in VAGUE_TIME.findall(text) if t.lower() not in facts]
    return out


def _fact_check(client, events, stories, sheet):
    """Asks for a rewrite of any story with a problem, then cuts the sentence if the rewrite still has one."""
    flagged = {i: bad for i, e in enumerate(events)
               if (bad := _problems(e, stories[i]["headline"], sheet) + _problems(e, stories[i]["body"], sheet))}
    if not flagged:
        return stories
    print(f"  Fact check: rewriting {len(flagged)} post(s): {flagged}")
    idx = list(flagged)
    note = ("Your last drafts of these stories had mistakes. Fix them, using only what is in each event:\n"
            + "\n".join(f"Story {k + 1}: {'; '.join(flagged[i])}." for k, i in enumerate(idx)))
    try:
        for i, story in zip(idx, _call_model(client, [events[i] for i in idx], sheet, note)):
            stories[i] = story
    except Exception as e:
        print(f"  Warning: rewrite failed ({e}).")
    for i in idx:
        sentences = re.split(r"(?<=[.!?])\s+", stories[i]["body"])
        kept = [s for s in sentences if not _problems(events[i], s, sheet)]
        if len(kept) < len(sentences):
            print(f"  Fact check: cut {len(sentences) - len(kept)} sentence(s) from post {i + 1}.")
            stories[i]["body"] = " ".join(kept)
        if _problems(events[i], stories[i]["headline"], sheet):
            print(f"  Fact check: dropped the headline of post {i + 1}.")
            stories[i]["headline"] = _plain_headline(events[i])
    return stories


def _plain_headline(event):
    """A safe stand-in when DonBot's own headline doesn't check out."""
    if event.get("winner") and event.get("loser"):
        return f"{event['winner'].strip()} takes down {event['loser'].strip()}. Believe me!"
    if event.get("home_team") and event.get("away_team"):
        return f"{event['away_team'].strip()} vs {event['home_team'].strip()}. HUGE game!"
    return f"Big news about {event['team'].strip()}!" if event.get("team") else "BIG league news, folks!"


def generate_news_stories(events, sheet=None):
    """
    Takes a list of event fact dicts (from news_events.py and friends) plus the
    optional league history sheet, and returns a list of
    {"headline": ..., "body": ...} dicts, same length and order.
    Returns an empty list if there are no events to write about.

    Small/fast models don't always return exactly one well-formed story per
    event on the first try. This retries once, and if it still doesn't line up,
    skips news for this run instead of risking a headline getting attached to
    the wrong event.
    """
    if not events:
        return []

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("Missing ANTHROPIC_API_KEY environment variable.")

    client = Anthropic(api_key=api_key)

    try:
        stories = _call_model(client, events, sheet)
    except ValueError as e:
        print(f"  Warning: {e}. Retrying once...")
        note = (f"Your last response could not be used ({e}). Return ONLY a valid JSON array of EXACTLY "
                f"{len(events)} stories, one per event, in the same order. Don't skip or merge any.")
        try:
            stories = _call_model(client, events, sheet, note)
        except ValueError as e2:
            print(f"  Warning: retry failed too ({e2}). Skipping news for this run.")
            return []

    return _fact_check(client, events, stories, sheet)


if __name__ == "__main__":
    from espn_connector import get_league
    from power_rankings import calculate_power_rankings
    from news_events import get_weekly_events

    league = get_league()
    rankings = calculate_power_rankings(league)
    events = get_weekly_events(league, rankings)

    stories = generate_news_stories(events)
    for story in stories:
        print(story["headline"])
        print(story["body"])
        print()
