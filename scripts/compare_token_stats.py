#!/usr/bin/env python3
"""
Compares token usage, cache hit rate, and execution latency in sessions/memory.db 
between Historical Baseline vs Post-Optimization period.

Every report reads archive.db beside memory.db too: startup moves the archived
sessions and finished jobs there (SessionStore.archive_inactive).

    python scripts/compare_token_stats.py                  before and after --cutoff
    python scripts/compare_token_stats.py --voice          the voice baseline, per stage
    python scripts/compare_token_stats.py --health         model calls per turn, dead ends
    python scripts/compare_token_stats.py --weekly [N]     the last N complete weeks (8), week by week

--weekly is the trend: token use and voice latency for each complete week,
Monday to Monday on your clock (TIMEZONE), oldest first, so a change shows as
it happens. With --discord it is laid out for a channel; script-executor posts
that on Mondays (agents/script-executor/agent.json, `usage-trend`), with no
model behind it. `weekly_text` says how to read its tables.
"""
import bisect
import json
import os
import re
import sys
import datetime
import argparse
from collections import defaultdict

# Inject root
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.config.models import GOOGLE_TIERS, TIER_ORDER  # noqa: E402
from core.storage.sessions import ARCHIVED, SessionStore  # noqa: E402
from core.util.local_time import get_local_timezone  # noqa: E402

# Default cutoff timestamp: Optimization point (2026-08-24T08:40:00-07:00)
DEFAULT_CUTOFF_TS = 1787585994
# `!python` runs this without `--yes`: it only reads memory.db, except with
# --archive-all, which archives every session and so needs the confirmation.
READ_ONLY = True
WRITES_WITH = ("--archive-all",)

def get_stats(db_path=None, cutoff_ts=DEFAULT_CUTOFF_TS):
    store = SessionStore(db_path)
    if not store.exists():
        print(f"Database not found at {store.path}")
        return None, None

    with store.read_only() as conn:
        cursor = conn.cursor()
        tables = store.tables_with_archive(conn)

        periods = {
            'historical': {'calls': 0, 'in_tokens': 0, 'out_tokens': 0, 'cached_weighted': 0.0, 'exec_time': 0.0, 'exec_calls': 0, 'agents': defaultdict(lambda: [0, 0, 0, 0])},
            'current': {'calls': 0, 'in_tokens': 0, 'out_tokens': 0, 'cached_weighted': 0.0, 'exec_time': 0.0, 'exec_calls': 0, 'agents': defaultdict(lambda: [0, 0, 0, 0])}
        }

        known_agents = [
            'agent-designer', 'day-planner', 'excursion-planner', 'goal-setter',
            'graph-worker', 'main', 'meal-planner', 'property-scout',
            'receipt-processor', 'reward-travel', 'script-executor',
            'software-planner', 'topic-researcher', 'wiki-gardener',
            'brand-editor', 'content-creator', 'software-coder', 'software-qa',
            'knowledge-retriever'
        ]
        known_agents_norm = {a.replace('-', '_'): a for a in known_agents}

        for t in tables:
            # Determine agent name
            raw = t[4:].split('_archived_')[0]
            matched_agent = None
            for norm_a in sorted(known_agents_norm.keys(), key=len, reverse=True):
                if raw.startswith(norm_a):
                    matched_agent = known_agents_norm[norm_a]
                    break
            if not matched_agent:
                matched_agent = raw.split('_')[0]

            cursor.execute(f"""
                SELECT input_tokens, output_tokens, cached_tokens, execution_time, created_at 
                FROM "{t}" 
                WHERE entry_type = 'token'
            """)
            for in_tok, out_tok, cached_pct, exec_t, ts in cursor.fetchall():
                in_tok = in_tok or 0
                out_tok = out_tok or 0
                cached_pct = cached_pct or 0.0
                exec_t = exec_t or 0.0
                tot = in_tok + out_tok

                bucket = 'historical' if ts < cutoff_ts else 'current'
                p = periods[bucket]
                p['calls'] += 1
                p['in_tokens'] += in_tok
                p['out_tokens'] += out_tok
                p['cached_weighted'] += in_tok * (cached_pct / 100.0)
                if exec_t > 0:
                    p['exec_time'] += exec_t
                    p['exec_calls'] += 1

                p['agents'][matched_agent][0] += tot
                p['agents'][matched_agent][1] += 1
                p['agents'][matched_agent][2] += in_tok
                p['agents'][matched_agent][3] += in_tok * (cached_pct / 100.0)

    return periods['historical'], periods['current']

def print_comparison(cutoff_ts=DEFAULT_CUTOFF_TS):
    hist, curr = get_stats(cutoff_ts=cutoff_ts)
    if not hist or not curr:
        return

    cutoff_date = datetime.datetime.fromtimestamp(cutoff_ts).strftime('%Y-%m-%d %H:%M:%S')
    print("=" * 85)
    print(f"TOKEN & LATENCY BENCHMARK: HISTORICAL VS POST-OPTIMIZATION")
    print(f"Cutoff Timestamp: {cutoff_ts} ({cutoff_date})")
    print("=" * 85)

    hist_tot = hist['in_tokens'] + hist['out_tokens']
    curr_tot = curr['in_tokens'] + curr['out_tokens']
    hist_cache = (hist['cached_weighted'] / hist['in_tokens'] * 100) if hist['in_tokens'] > 0 else 0
    curr_cache = (curr['cached_weighted'] / curr['in_tokens'] * 100) if curr['in_tokens'] > 0 else 0

    hist_avg_in = (hist['in_tokens'] / hist['calls']) if hist['calls'] > 0 else 0
    curr_avg_in = (curr['in_tokens'] / curr['calls']) if curr['calls'] > 0 else 0

    hist_avg_lat = (hist['exec_time'] / hist['exec_calls']) if hist['exec_calls'] > 0 else 0
    curr_avg_lat = (curr['exec_time'] / curr['exec_calls']) if curr['exec_calls'] > 0 else 0

    print(f"\n{'Metric':<30} | {'Historical (Pre-Opt)':<22} | {'New (Post-Opt)':<22}")
    print("-" * 85)
    print(f"{'Total LLM Invocations':<30} | {hist['calls']:>22,d} | {curr['calls']:>22,d}")
    print(f"{'Total Tokens Consumed':<30} | {hist_tot:>22,d} | {curr_tot:>22,d}")
    print(f"{'Input Tokens':<30} | {hist['in_tokens']:>22,d} | {curr['in_tokens']:>22,d}")
    print(f"{'Output Tokens':<30} | {hist['out_tokens']:>22,d} | {curr['out_tokens']:>22,d}")
    print(f"{'Avg Input Tokens / Call':<30} | {hist_avg_in:>22,.0f} | {curr_avg_in:>22,.0f}")
    print(f"{'Prompt Cache Hit Rate':<30} | {hist_cache:>21.1f}% | {curr_cache:>21.1f}%")
    if curr['exec_calls'] > 0:
        print(f"{'Avg LLM Latency (Seconds)':<30} | {'N/A (Untracked)':>22} | {curr_avg_lat:>21.2f}s")
    else:
        print(f"{'Avg LLM Latency (Seconds)':<30} | {'N/A (Untracked)':>22} | {'Pending New Calls':>22}")

    print("\n" + "=" * 85)
    print("TOP AGENT BREAKDOWN (Post-Optimization Activity)")
    print("=" * 85)
    if not curr['agents']:
        print("  No new LLM calls recorded yet after the cutoff timestamp.")
    else:
        print(f"{'Agent':<25} | {'Tokens':<12} | {'Calls':<8} | {'Avg Tokens/Call':<16} | {'Cache Rate':<10}")
        print("-" * 85)
        for agent, (tot, calls, in_tok, cached_w) in sorted(curr['agents'].items(), key=lambda x: x[1][0], reverse=True):
            avg_tok = tot / calls if calls > 0 else 0
            crate = (cached_w / in_tok * 100) if in_tok > 0 else 0
            print(f"{agent:<25} | {tot:>12,d} | {calls:>8d} | {avg_tok:>16,.0f} | {crate:>9.1f}%")


def _percentile(values, pct):
    """Nearest-rank percentile; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * pct // 100))
    return ordered[int(rank) - 1]


def _agent_for_table(table, agent_ids):
    """The agent a `ctx_<session>` table belongs to (session ids start with the agent id)."""
    raw = table[4:]
    for agent_id in sorted(agent_ids, key=len, reverse=True):
        if raw.startswith(agent_id.replace("-", "_") + "_"):
            return agent_id
    return raw.split("_")[0]


def get_voice_stats(db_path=None, since_ts=0, until_ts=None):
    """Token use of voice turns and the latency of each pipeline stage, since `since_ts`
    (and before `until_ts`, if given: a before/after comparison, such as the first_token check
    before and after shadow mode).

    Token rows are tagged `surface='voice'` (including the agents a voice turn
    delegates to); latency comes from the `turn_trace` rows VoiceManager writes
    beside them (see core/runtime/observability/turn_trace.py). The traces also
    say which turns said their first line on the light model (graphs/voice):
    each then hands over to the agent's own model, or, when the light call
    fails, the agent's model makes the call instead (`light_fallback`).
    """
    import json

    stats = {
        "calls": 0, "in_tokens": 0, "out_tokens": 0,
        "agents": defaultdict(lambda: [0, 0, 0]),   # calls, in, out
        "turns": 0, "outcomes": defaultdict(int), "ttfa": [], "stages": defaultdict(list), "model_calls": [],
        "light_turns": 0, "handovers": 0, "fallbacks": defaultdict(int),   # fallbacks: by reason
    }
    store = SessionStore(db_path)
    if not store.exists():
        print(f"Database not found at {store.path}")
        return None
    agents_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agents")
    agent_ids = os.listdir(agents_dir) if os.path.isdir(agents_dir) else []
    window, params = "created_at >= ?", [since_ts]
    if until_ts:
        window += " AND created_at < ?"
        params.append(until_ts)
    with store.read_only() as conn:
        for t in store.tables_with_archive(conn):
            if "surface" not in store.columns(t, conn=conn):
                continue
            agent = _agent_for_table(t, agent_ids)
            for in_tok, out_tok in conn.execute(
                f"""SELECT input_tokens, output_tokens FROM "{t}"
                    WHERE entry_type = 'token' AND surface = 'voice' AND {window}""", params
            ):
                stats["calls"] += 1
                stats["in_tokens"] += in_tok or 0
                stats["out_tokens"] += out_tok or 0
                row = stats["agents"][agent]
                row[0] += 1
                row[1] += in_tok or 0
                row[2] += out_tok or 0
            for (message,) in conn.execute(
                f"""SELECT message FROM "{t}" WHERE entry_type = 'turn_trace' AND {window}""", params
            ):
                try:
                    trace = json.loads(message)
                except (TypeError, ValueError):
                    continue
                stats["turns"] += 1
                stats["outcomes"][trace.get("outcome", "answered")] += 1
                if trace.get("ttfa_ms") is not None:
                    stats["ttfa"].append(trace["ttfa_ms"])
                for stage, delta in (trace.get("deltas") or {}).items():
                    stats["stages"][stage].append(delta)
                events = trace.get("events") or []
                calls = [e for e in events if e.get("kind") == "model_call"]
                stats["model_calls"].append(len(calls))
                if any(e.get("light") for e in calls):
                    stats["light_turns"] += 1
                for e in events:
                    if e.get("kind") == "handover":
                        stats["handovers"] += 1
                    elif e.get("kind") == "light_fallback":
                        stats["fallbacks"][e.get("reason") or "?"] += 1
    return stats


def print_voice_stats(since_ts=0, db_path=None, until_ts=None):
    stats = get_voice_stats(db_path=db_path, since_ts=since_ts, until_ts=until_ts)
    if stats is None:
        return

    def sec(ms):
        return "-" if ms is None else f"{ms / 1000:.2f}s"

    since = datetime.datetime.fromtimestamp(since_ts).strftime('%Y-%m-%d %H:%M') if since_ts else "the beginning"
    until = f" until {datetime.datetime.fromtimestamp(until_ts).strftime('%Y-%m-%d %H:%M')}" if until_ts else ""
    print("=" * 85)
    print(f"VOICE BASELINE since {since}{until}")
    print("=" * 85)
    avg_in = stats["in_tokens"] / stats["calls"] if stats["calls"] else 0
    print(f"{'Voice LLM calls':<30} | {stats['calls']:>12,d}")
    print(f"{'Input / output tokens':<30} | {stats['in_tokens']:>12,d} / {stats['out_tokens']:,d}")
    print(f"{'Avg input tokens / call':<30} | {avg_in:>12,.0f}")
    print(f"{'Voice turns traced':<30} | {stats['turns']:>12,d}   {dict(stats['outcomes'])}")
    if stats["model_calls"]:
        print(f"{'Model calls / turn p50, p90':<30} | {_percentile(stats['model_calls'], 50):>12} , {_percentile(stats['model_calls'], 90)}")
    # Whether the light first call is live, and how its turns went on.
    asked = sum(1 for n in stats["model_calls"] if n)
    print(f"{'Light first calls':<30} | {stats['light_turns']:>12,d}   of {asked:,d} voice turns that called a model")
    print(f"{'Handed over':<30} | {stats['handovers']:>12,d}   fell back {sum(stats['fallbacks'].values()):,d} "
          f"{dict(sorted(stats['fallbacks'].items()))}")
    print(f"{'Time to first audio p50, p90':<30} | {sec(_percentile(stats['ttfa'], 50)):>12} , {sec(_percentile(stats['ttfa'], 90))}")
    if stats["stages"]:
        print(f"\n{'Stage (time since previous)':<30} | {'p50':>8} | {'p90':>8} | {'p95':>8} | {'n':>5}")
        print("-" * 71)
        from core.runtime.observability.turn_trace import STAGES
        for stage in STAGES:
            values = stats["stages"].get(stage)
            if values:
                print(f"{stage:<30} | {sec(_percentile(values, 50)):>8} | {sec(_percentile(values, 90)):>8} | "
                      f"{sec(_percentile(values, 95)):>8} | {len(values):>5}")
    if stats["agents"]:
        print(f"\n{'Agent (voice)':<25} | {'Calls':>8} | {'In tokens':>12} | {'Out tokens':>12}")
        print("-" * 65)
        for agent, (calls, in_tok, out_tok) in sorted(stats["agents"].items(), key=lambda x: x[1][1], reverse=True):
            print(f"{agent:<25} | {calls:>8d} | {in_tok:>12,d} | {out_tok:>12,d}")


# Tool outputs (stored as system messages) that mean a turn hit a wall: the
# filesystem tool's permission refusal, and load_skill's failures.
DENIED_MARKERS = ("does not have permission to perform",)
SKILL_FAILURE_MARKERS = ("Error loading skill", "does not have access to skill", "not found.")


def get_health_stats(db_path=None, since_ts=0):
    """Round trips and dead ends per agent since `since_ts`, from every session table.

    A turn is a user message plus everything up to the next one; its model
    calls are the token rows in between, and its surface is theirs. Denied
    reads and failed load_skill calls are found in the stored tool outputs.
    """
    stats = {"calls": defaultdict(list), "denied": defaultdict(list), "skill_failures": defaultdict(list)}
    store = SessionStore(db_path)
    if not store.exists():
        print(f"Database not found at {store.path}")
        return None
    agents_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agents")
    agent_ids = os.listdir(agents_dir) if os.path.isdir(agents_dir) else []
    with store.read_only() as conn:
        for t in store.tables_with_archive(conn):
            if "surface" not in store.columns(t, conn=conn):
                continue
            agent = _agent_for_table(t, agent_ids)
            turn = None  # [model calls, surface]

            def close(turn):
                if turn is not None and turn[0]:
                    stats["calls"][(agent, turn[1] or "?")].append(turn[0])

            rows = conn.execute(
                f"""SELECT entry_type, from_role, message, surface FROM "{t}"
                    WHERE entry_type IN ('message', 'token') AND created_at >= ? ORDER BY id""", (since_ts,)
            )
            for entry_type, role, message, surface in rows:
                if entry_type == "token":
                    if turn is not None:
                        turn[0] += 1
                        turn[1] = turn[1] or surface
                elif role == "user":
                    close(turn)
                    turn = [0, None]
                elif role == "system" and isinstance(message, str) and message.startswith("Tool Output"):
                    if any(m in message for m in DENIED_MARKERS):
                        stats["denied"][agent].append(message[:200])
                    elif "load_skill" in message and any(m in message for m in SKILL_FAILURE_MARKERS):
                        stats["skill_failures"][agent].append(message[:200])
            close(turn)
    return stats


def print_health_stats(since_ts=0, db_path=None):
    """The health checks: model calls per user turn, denied tool permissions, failed load_skill."""
    stats = get_health_stats(db_path=db_path, since_ts=since_ts)
    if stats is None:
        return
    since = datetime.datetime.fromtimestamp(since_ts).strftime('%Y-%m-%d %H:%M') if since_ts else "the beginning"
    print("=" * 85)
    print(f"AGENT HEALTH since {since}")
    print("=" * 85)
    print(f"{'Agent':<22} | {'Surface':<9} | {'Turns':>6} | {'Model calls p50':>15} | {'p90':>4} | {'max':>4}")
    print("-" * 75)
    for (agent, surface), calls in sorted(stats["calls"].items()):
        print(f"{agent:<22} | {surface:<9} | {len(calls):>6} | {_percentile(calls, 50):>15} | "
              f"{_percentile(calls, 90):>4} | {max(calls):>4}")
    for title, key in (("Denied tool permissions", "denied"), ("Failed load_skill calls", "skill_failures")):
        total = sum(len(v) for v in stats[key].values())
        print(f"\n{title}: {total}")
        for agent, samples in sorted(stats[key].items()):
            print(f"  {agent}: {len(samples)}  e.g. {samples[-1]}")


# -- the weekly trend --------------------------------------------------------------

DEFAULT_WEEKS = 8
# A percentile over fewer samples than this is marked "~": too few to read a change
# from. It's the floor slow_turn waits for before it trusts an agent's p90
# (core/learning/thresholds.py SLOW_MIN_SAMPLES).
MIN_SAMPLES = 20
# An agent is named as a mover only with this many model calls in both weeks.
MIN_MOVER_CALLS = 10
MOVERS = 3
# The order the by-surface table shows surfaces in; any other follows, by name.
SURFACE_ORDER = ("voice", "text", "scheduled", "tool", "job")
NO_SURFACE = "?"       # a token row from before rows were tagged with a surface
NO_MODEL = "no model"  # a voice turn no agent's model answered: a hook, a switch, the greeting
_TIER_OF = {GOOGLE_TIERS[name]: name for name in TIER_ORDER}
_ARCHIVED_AT = re.compile(re.escape(ARCHIVED) + r"(\d+)")
# What a session table must have for the trend to read it; a hand-built table may not.
_TREND_COLUMNS = {"entry_type", "from_role", "message", "input_tokens", "output_tokens", "cached_tokens", "created_at"}


def _midnight(day, tz):
    return datetime.datetime.combine(day, datetime.time.min, tzinfo=tz).timestamp()


def complete_weeks(now, n, tz):
    """The last `n` weeks that had ended by `now`, oldest first, as (start, end) epoch seconds.

    Each runs from Monday 00:00 to the next on the `tz` clock, so a week with a
    daylight-saving change is 167 or 169 hours long. The week `now` is in isn't
    one of them: half a week next to whole ones reads as a drop.
    """
    monday = datetime.datetime.fromtimestamp(now, tz).date()
    monday -= datetime.timedelta(days=monday.weekday())
    starts = [_midnight(monday - datetime.timedelta(weeks=back), tz) for back in range(n, -1, -1)]
    return list(zip(starts, starts[1:]))


def _answering_tier(events):
    """The tier of the model that answered a voice turn: its first model call that
    isn't the light first call (graphs/voice), which only says the opening line.

    A model id no tier names today -- an older version, a pinned one -- is given
    as it is, so a model bump shows up as its own column. NO_MODEL when no agent's
    model was called.
    """
    for event in events:
        if event.get("kind") == "model_call" and not event.get("light"):
            model = str(event.get("model") or "").removeprefix("models/")
            return _TIER_OF.get(model, model or NO_MODEL)
    return NO_MODEL


def _new_week(start, end):
    return {
        "start": start, "end": end,
        "calls": 0, "in_tokens": 0, "out_tokens": 0, "cached_weighted": 0.0,
        "seconds": [],       # each timed model call's seconds
        "turn_calls": [],    # the model calls of each user turn that made one
        "surfaces": defaultdict(lambda: [0, 0, 0.0]),   # calls, input tokens, cached input tokens
        "agents": defaultdict(lambda: [0, 0]),          # calls, input tokens
        "voice_turns": 0, "no_audio": 0,
        "ttfa": [], "ttfa_by_tier": defaultdict(list), "first_token": [],   # milliseconds
        "light_turns": 0, "fallbacks": 0,
    }


def get_weekly_stats(db_path=None, weeks=DEFAULT_WEEKS, now=None, tz=None):
    """Token use and voice latency for each of the last `weeks` complete weeks, oldest first.

    Tokens come from every surface's `token` rows; a user turn is a user message
    and the model calls up to the next one, as in the health report, and belongs
    to the week its message is in. Voice comes from the `turn_trace` rows: which
    turns reached audio and how fast, by the tier that answered (`_answering_tier`).
    Message text is never read, only who each message is from.

    Reads memory.db and archive.db; a table archived before the first week began
    is skipped by its name. Returns None, and says so, when there is no database.
    """
    tz = tz or get_local_timezone()
    now = datetime.datetime.now().timestamp() if now is None else now
    store = SessionStore(db_path)
    if not store.exists():
        print(f"Database not found at {store.path}")
        return None
    spans = complete_weeks(now, max(1, int(weeks)), tz)
    starts = [start for start, _ in spans]
    since, until = spans[0][0], spans[-1][1]
    found = [_new_week(start, end) for start, end in spans]

    def week_of(ts):
        index = bisect.bisect_right(starts, ts) - 1
        return found[index] if 0 <= index < len(found) else None

    def close(turn):
        if turn is not None and turn[0]:
            turn[1]["turn_calls"].append(turn[0])

    agents_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agents")
    agent_ids = os.listdir(agents_dir) if os.path.isdir(agents_dir) else []
    with store.read_only() as conn:
        for t in store.tables_with_archive(conn):
            archived = _ARCHIVED_AT.search(t)
            if archived and int(archived.group(1)) < since:
                continue
            columns = set(store.columns(t, conn=conn))
            if not _TREND_COLUMNS <= columns:
                continue
            agent = _agent_for_table(t, agent_ids)
            # Tables made before these columns were added, and not written since, lack them.
            seconds = "execution_time" if "execution_time" in columns else "NULL"
            surface = "surface" if "surface" in columns else "NULL"
            turn = None  # [model calls, the week its user message is in]
            for entry_type, role, in_tok, out_tok, cached_pct, took, where, ts in conn.execute(
                f"""SELECT entry_type, from_role, input_tokens, output_tokens, cached_tokens, {seconds}, {surface},
                           created_at
                    FROM "{t}" WHERE entry_type IN ('message', 'token') AND created_at >= ? AND created_at < ?
                    ORDER BY id""", (since, until)
            ):
                week = week_of(ts)
                if week is None:
                    continue
                if entry_type == "token":
                    in_tok, out_tok = in_tok or 0, out_tok or 0
                    cached = in_tok * ((cached_pct or 0.0) / 100.0)
                    week["calls"] += 1
                    week["in_tokens"] += in_tok
                    week["out_tokens"] += out_tok
                    week["cached_weighted"] += cached
                    if took and took > 0:
                        week["seconds"].append(took)
                    row = week["surfaces"][where or NO_SURFACE]
                    row[0] += 1
                    row[1] += in_tok
                    row[2] += cached
                    row = week["agents"][agent]
                    row[0] += 1
                    row[1] += in_tok
                    if turn is not None:
                        turn[0] += 1
                elif role == "user":
                    close(turn)
                    turn = [0, week]
            close(turn)
            for message, ts in conn.execute(
                f"""SELECT message, created_at FROM "{t}"
                    WHERE entry_type = 'turn_trace' AND created_at >= ? AND created_at < ?""", (since, until)
            ):
                week = week_of(ts)
                try:
                    trace = json.loads(message)
                except (TypeError, ValueError):
                    continue
                if week is None or not isinstance(trace, dict):
                    continue
                events = [e for e in trace.get("events") or [] if isinstance(e, dict)]
                week["voice_turns"] += 1
                ttfa = trace.get("ttfa_ms")
                if ttfa is None:
                    week["no_audio"] += 1
                else:
                    week["ttfa"].append(ttfa)
                    week["ttfa_by_tier"][_answering_tier(events)].append(ttfa)
                first_token = (trace.get("deltas") or {}).get("first_token")
                if first_token is not None:
                    week["first_token"].append(first_token)
                if any(e.get("kind") == "model_call" and e.get("light") for e in events):
                    week["light_turns"] += 1
                week["fallbacks"] += sum(1 for e in events if e.get("kind") == "light_fallback")
    return {"weeks": found, "timezone": getattr(tz, "key", None) or str(tz), "tz": tz}


def _k(n):
    """16406 -> "16.4k"; under 1,000 as it is."""
    return f"{n / 1000:.1f}k" if n >= 1000 else f"{n:.0f}"


def _secs(ms):
    return f"{ms / 1000:.1f}s"


def _rough(text, samples):
    """`text`, marked "~" when it rests on fewer than MIN_SAMPLES samples; "-" on none."""
    if not samples:
        return "-"
    return f"~{text}" if samples < MIN_SAMPLES else text


def _table(headers, rows):
    """The rows under their headers, columns padded to fit: the first left-aligned, the rest right."""
    widths = [max(len(str(line[i])) for line in [headers] + rows) for i in range(len(headers))]

    def padded(cells):
        return " | ".join(str(cell).ljust(width) if i == 0 else str(cell).rjust(width)
                          for i, (cell, width) in enumerate(zip(cells, widths))).rstrip()

    return [padded(headers), "-+-".join("-" * width for width in widths)] + [padded(row) for row in rows]


def _share(part, whole):
    return 100.0 * part / whole if whole else 0.0


def _change(before, after):
    """`after` against `before`, as "+4.4%"."""
    return f"{_share(after - before, before):+.1f}%"


def weekly_text(stats, discord=False):
    """The weekly trend as text; "" when no week in it has anything to show.

    Four tables, oldest week first, then the newest week against the one before:

    - tokens on every surface: user turns, model calls, calls per turn, input and
      output tokens per call, the share of input read from the cache, and seconds
      per model call. Totals follow how much you used the team; the per-call and
      per-turn figures are the ones that show a change.
    - the same by surface: calls, input per call and cache hit.
    - voice: turns, how many ended with no audio at all (cut off, or nothing to
      say), and time to first audio and to first token for the turns that got that far.
    - time to first audio by the tier that answered, with the turns behind it. The
      week's one figure mostly says which agents you talked to: PRO takes several
      times as long as FLASH, so read a change within a tier's column.

    Weeks before the first with anything in it are left out. "~" marks a figure
    from fewer than MIN_SAMPLES samples, "-" one with none. With `discord`, the
    tables are code blocks under a one-line headline.
    """
    if not stats:
        return ""
    weeks = list(stats["weeks"])
    while weeks and not (weeks[0]["calls"] or weeks[0]["voice_turns"]):
        weeks.pop(0)
    if not weeks:
        return ""
    tz = stats["tz"]

    def day(ts):
        return datetime.datetime.fromtimestamp(ts, tz).strftime("%b %d")

    def per_call(week):
        """(input per call, output per call, cache hit %, seconds per call p50) of a week with calls."""
        return (week["in_tokens"] / week["calls"], week["out_tokens"] / week["calls"],
                _share(week["cached_weighted"], week["in_tokens"]), _percentile(week["seconds"], 50))

    tokens = []
    for week in weeks:
        if not week["calls"]:
            tokens.append([day(week["start"])] + ["-"] * 7)
            continue
        in_call, out_call, cache, _ = per_call(week)
        turns, timed = week["turn_calls"], week["seconds"]
        tokens.append([
            day(week["start"]), f"{len(turns):,}", f"{week['calls']:,}",
            _rough(f"{_percentile(turns, 50)}, {_percentile(turns, 90)}", len(turns)),
            _k(in_call), f"{out_call:.0f}", f"{cache:.1f}%",
            _rough(f"{_percentile(timed, 50):.1f}, {_percentile(timed, 90):.1f}" if timed else "", len(timed)),
        ])
    sections = [("Tokens, all surfaces",
                 _table(["Week of", "Turns", "Calls", "Calls/turn p50,p90", "In/call", "Out/call", "Cache",
                         "s/call p50,p90"], tokens))]

    seen = {name for week in weeks for name in week["surfaces"]}
    surfaces = [name for name in SURFACE_ORDER if name in seen] + sorted(seen - set(SURFACE_ORDER))
    if surfaces:
        rows = []
        for week in weeks:
            cells = []
            for name in surfaces:
                calls, in_tok, cached = week["surfaces"].get(name, (0, 0, 0.0))
                cells.append(f"{calls:,} · {_k(in_tok / calls)} · {_share(cached, in_tok):.0f}%" if calls else "-")
            rows.append([day(week["start"])] + cells)
        sections.append(("By surface: model calls · input per call · cache hit", _table(["Week of"] + surfaces, rows)))

    if any(week["voice_turns"] for week in weeks):
        rows = []
        for week in weeks:
            if not week["voice_turns"]:
                rows.append([day(week["start"])] + ["-"] * 5)
                continue
            ttfa, first = week["ttfa"], week["first_token"]
            light = f"{week['light_turns']:,}" + (f" ({week['fallbacks']} fell back)" if week["fallbacks"] else "")
            rows.append([
                day(week["start"]), f"{week['voice_turns']:,}",
                f"{week['no_audio']:,} ({_share(week['no_audio'], week['voice_turns']):.0f}%)",
                _rough(f"{_secs(_percentile(ttfa, 50))}, {_secs(_percentile(ttfa, 90))}" if ttfa else "", len(ttfa)),
                _rough(_secs(_percentile(first, 50)) if first else "", len(first)), light,
            ])
        sections.append(("Voice", _table(["Week of", "Turns", "No audio", "First audio p50,p90", "First token p50",
                                          "Light first calls"], rows)))

        seen = {tier for week in weeks for tier in week["ttfa_by_tier"]}
        ordered = [tier for tier in TIER_ORDER if tier in seen]
        ordered += sorted(seen - set(TIER_ORDER) - {NO_MODEL}) + ([NO_MODEL] if NO_MODEL in seen else [])
        if ordered:
            rows = []
            for week in weeks:
                cells = []
                for tier in ordered:
                    values = week["ttfa_by_tier"].get(tier, [])
                    cells.append(_rough(f"{_secs(_percentile(values, 50))} ({len(values)})" if values else "",
                                        len(values)))
                rows.append([day(week["start"])] + cells)
            sections.append(("First audio p50 by the model that answered (turns)", _table(["Week of"] + ordered, rows)))

    notes = []
    if len(weeks) >= 2 and weeks[-1]["calls"] and weeks[-2]["calls"]:
        before, after = weeks[-2], weeks[-1]
        (in_a, out_a, cache_a, s_a), (in_b, out_b, cache_b, s_b) = per_call(before), per_call(after)
        parts = [f"input/call {_change(in_a, in_b)}", f"output/call {_change(out_a, out_b)}",
                 f"cache {cache_b - cache_a:+.1f} pts"]
        if s_a is not None and s_b is not None:
            parts.append(f"s/call p50 {s_a:.1f} → {s_b:.1f}")
        notes.append(f"{day(after['start'])} against {day(before['start'])}: " + " · ".join(parts))
        if before["voice_turns"] and after["voice_turns"]:
            parts = [f"no audio {_share(before['no_audio'], before['voice_turns']):.0f}% → "
                     f"{_share(after['no_audio'], after['voice_turns']):.0f}%"]
            for tier in TIER_ORDER:
                was, now = before["ttfa_by_tier"].get(tier, []), after["ttfa_by_tier"].get(tier, [])
                if len(was) >= MIN_SAMPLES and len(now) >= MIN_SAMPLES:
                    parts.append(f"{tier} first audio {_secs(_percentile(was, 50))} → {_secs(_percentile(now, 50))}")
            notes.append("Voice: " + " · ".join(parts))
        moved = []
        for agent, (calls, in_tok) in after["agents"].items():
            old_calls, old_in = before["agents"].get(agent, (0, 0))
            if calls >= MIN_MOVER_CALLS and old_calls >= MIN_MOVER_CALLS and old_in:
                moved.append((abs(in_tok / calls - old_in / old_calls) / (old_in / old_calls), agent,
                              old_in / old_calls, in_tok / calls))
        if moved:
            notes.append("Input per call moved most: " + " · ".join(
                f"{agent} {_k(was)} → {_k(now)} ({_change(was, now)})"
                for _, agent, was, now in sorted(moved, reverse=True)[:MOVERS]))
    notes.append(f"~ fewer than {MIN_SAMPLES} samples · - none · first audio and first token count only the turns "
                 f"that got that far")

    span = f"{day(weeks[0]['start'])} – {day(weeks[-1]['end'] - 1)}"
    zone = f"weeks start Monday ({stats['timezone']})"
    lines = []
    if discord:
        lines.append(f"📈 **Weekly usage trend** · {span} · {zone}")
        for title, table in sections:
            lines += [f"**{title}**", "```"] + table + ["```"]
    else:
        lines += ["=" * 85, f"WEEKLY TREND {span} · {zone}", "=" * 85]
        for title, table in sections:
            lines += ["", title.upper()] + table
        lines.append("")
    return "\n".join(lines + notes)


def has_work(ctx):
    """Scheduler gate for the Monday trend (`--weekly --discord`): it needs a memory.db to read.

    Cheap on purpose, since it runs inside the bot: the scan is the run's own, and
    a run with nothing to show prints nothing, which posts nothing.
    """
    if not SessionStore().exists():
        return False, "no memory.db yet"
    return True, "the weekly usage trend"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compare historical vs current token usage and latency.")
    parser.add_argument("--cutoff", type=int, default=DEFAULT_CUTOFF_TS, help="Unix timestamp dividing historical from current.")
    parser.add_argument("--archive-all", action="store_true", help="Archive all active sessions now so all future runs start in fresh tables.")
    parser.add_argument("--voice", action="store_true", help="Report the voice baseline: voice token use and per-stage latency from turn traces.")
    parser.add_argument("--since", type=int, default=0, help="With --voice: only rows after this Unix timestamp; it wins over --days.")
    parser.add_argument("--until", type=int, default=0, help="With --voice: only rows before this Unix timestamp.")
    parser.add_argument("--health", action="store_true",
                        help="Report model calls per user turn by agent, denied tool permissions and failed load_skill calls.")
    parser.add_argument("--days", type=float, default=None,
                        help="With --voice or --health: look back this many days (--health's default is 7, --voice's all).")
    parser.add_argument("--weekly", type=int, nargs="?", const=DEFAULT_WEEKS, default=None, metavar="N",
                        help=f"Report token use and voice latency week by week, for the last N complete weeks "
                             f"(default {DEFAULT_WEEKS}); weeks start on Monday, local time.")
    parser.add_argument("--discord", action="store_true",
                        help="With --weekly: lay the report out for a Discord channel, as the Monday schedule posts it.")
    args = parser.parse_args(argv)
    now = datetime.datetime.now().timestamp()

    if args.weekly is not None:
        text = weekly_text(get_weekly_stats(weeks=args.weekly), discord=args.discord)
        if text:
            print(text)
        return 0

    if args.voice:
        since = args.since or (now - args.days * 86400 if args.days else 0)
        print_voice_stats(since_ts=since, until_ts=args.until or None)
        return 0

    if args.health:
        print_health_stats(since_ts=now - (args.days or 7) * 86400)
        return 0

    if args.archive_all:
        store = SessionStore()
        res = store.archive_all_sessions()
        print("Archived all active sessions:")
        print(res)

    print_comparison(cutoff_ts=args.cutoff)
    return 0


if __name__ == "__main__":
    sys.exit(main())
