"""Self-check before the code freeze: does this repository pass the official verification?

    python -m lineshift check .                         # quick: about a minute on a laptop
    python -m lineshift check . --container             # also inside the official container (needs podman or docker)
    python -m lineshift check . --log match_log.jsonl   # also replay a match log downloaded from the arena

The same checks run in the organisers' verification. It plays short games only, so it is cheap to run
as often as you like:

1. repository: agent.py with a top-level class Agent, size limits, requirements from the allowed list;
2. runs as a separate process speaking the arena protocol (prints go to stderr, not to the protocol);
3. plays a short duel against the baseline: no errors, every decision within the time limit;
4. for your information only (never a failure): whether the same game played twice gives the same decisions,
   and, with a match log, how many of the decisions you sent back your agent makes again (every number within
   --tolerance).

Exit code 0 when every check passes, 1 otherwise. The report is printed and, with --report, saved as JSON.
"""
import hashlib
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

from .container import SubmissionError, check_repo, prepare_context
from .remote import AgentProcessError, ContainerAgent, ProcessAgent, container_engine

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_WEEKS = 104        # two years = 8 quarterly reviews: enough to exercise every decision, cheap to run
DEFAULT_CALL_LIMIT = 30.0  # seconds per quarterly decision


def _plain(o):
    return o.item() if hasattr(o, "item") else list(o) if hasattr(o, "__iter__") else str(o)


def canon(x):
    """One canonical text per decision; a JSON round trip first, as the arena receives it."""
    return json.dumps(json.loads(json.dumps(x, default=_plain)), sort_keys=True, separators=(",", ":"))


def close(a, b, tolerance=0.1):
    """Two decisions (plain JSON) count as the same when they have the same parts and every number is within
    `tolerance` of the other, relative to the larger of the two (and to 1, so values near zero may differ by up to
    `tolerance` itself). Text, true/false and empty values must be equal. This forgives a solver or a floating-point
    sum that lands a little differently on another machine, but not a different agent."""
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None or isinstance(a, str) or isinstance(b, str):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= tolerance * max(abs(a), abs(b), 1.0)
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(close(a[k], b[k], tolerance) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(close(x, y, tolerance) for x, y in zip(a, b))
    return a == b


class Recorder:
    """Wraps an agent: records every decision, its duration and any error (the duel itself swallows errors)."""

    def __init__(self, agent):
        self.agent, self.actions, self.times, self.errors = agent, [], [], []

    def reset(self, info):
        self.agent.reset(info)

    def act(self, obs):
        t0 = time.perf_counter()
        try:
            a = self.agent.act(obs) or {}
        except Exception as e:
            self.errors.append(repr(e))
            raise
        finally:
            self.times.append(time.perf_counter() - t0)
        self.actions.append(canon(a))
        return a

    def close(self):
        if hasattr(self.agent, "close"):
            self.agent.close()


def process_command(repo):
    """The team's agent as a separate process, as the arena runs it (outside a container)."""
    return [sys.executable, "-m", "lineshift.agent_server", os.path.join(os.path.abspath(repo), "agent.py") + ":Agent"]


def _env_with_lineshift():
    parent = os.path.dirname(HERE)
    os.environ["PYTHONPATH"] = parent + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")


def build_image(repo, requirements, log):
    engine = container_engine()
    if not engine:
        raise SubmissionError("no podman or docker found: run this in the Codespace, or leave out --container")
    ctx = tempfile.mkdtemp(prefix="lineshift-check-")
    try:
        prepare_context(repo, ctx, requirements)
        image = "lineshift-check:" + hashlib.sha1(os.path.abspath(repo).encode()).hexdigest()[:12]
        log(f"building {image} with {engine} (first build installs your requirements; later builds are cached)")
        subprocess.run([engine, "build", "-q", "-t", image, ctx], check=True, stdout=subprocess.DEVNULL)
        return image
    finally:
        shutil.rmtree(ctx, ignore_errors=True)


def make_agent(repo, image, call_limit):
    if image:
        return ContainerAgent(image, call_timeout=call_limit)
    return ProcessAgent(process_command(repo), call_timeout=call_limit)


def play(repo, image, seed, weeks, call_limit):
    from .agents import BaselineAgent
    from .duel import run_duel
    rec = Recorder(make_agent(repo, image, call_limit))
    d = run_duel(rec, BaselineAgent(), seed=seed, round=2, weeks=weeks)
    return rec, dict(d.score(), bad_log=d.g["A"].bad_log)


def replay_log(repo, image, path, call_limit, tolerance=0.1):
    """Match log lines: {"type": "reset", "info": {...}} then {"type": "act", "obs": {...}, "action": {...}}."""
    with (gzip.open(path, "rt", encoding="utf-8") if path.endswith(".gz") else open(path, encoding="utf-8")) as f:
        lines = [json.loads(x) for x in f if x.strip()]
    agent = None
    same = total = 0
    first_diff = None
    try:
        for m in lines:
            if m.get("type") == "reset":            # every duel starts a fresh agent, as in the arena
                if agent is not None:
                    agent.close()
                agent = make_agent(repo, image, call_limit)
                agent.reset(m.get("info") or {})
            elif m.get("type") == "act" and agent is not None:
                got = canon(agent.act(m["obs"]) or {})   # every observation is replayed, so the agent's state matches
                if m.get("source", "team") != "team":    # late answers and baseline take-overs are not compared
                    continue
                total += 1
                if close(json.loads(got), json.loads(canon(m.get("action") or {})), tolerance):
                    same += 1
                elif first_diff is None:
                    first_diff = total
    finally:
        if agent is not None:
            agent.close()
    return same, total, first_diff


def run_checks(repo=".", container=False, log_path=None, seed=7, weeks=DEFAULT_WEEKS,
               call_limit=DEFAULT_CALL_LIMIT, match_share=0.7, tolerance=0.1, out=print):
    _env_with_lineshift()
    results = []

    def record(name, ok, detail):
        results.append({"check": name, "ok": bool(ok), "detail": detail})
        out(f"  {'PASS' if ok else 'FAIL'}  {name}: {detail}")
        return ok

    def inform(name, detail):          # for the team's own information: never fails the check
        results.append({"check": name, "ok": True, "info": True, "detail": detail})
        out(f"  info  {name}: {detail}")

    out(f"LineShift self-check of {os.path.abspath(repo)}")
    try:
        reqs = check_repo(repo)
        record("repository", True, f"agent.py found; requirements: {', '.join(reqs) or 'none'}")
    except SubmissionError as e:
        record("repository", False, str(e))
        return results

    image = None
    if container:
        try:
            image = build_image(repo, reqs, out)
            record("container build", True, image)
        except (SubmissionError, subprocess.CalledProcessError) as e:
            record("container build", False, str(e))
            return results
    else:
        out("  note  runs on your machine without the container's limits (no network block, no memory cap);"
            " add --container to check those too")

    try:
        rec1, sc = play(repo, image, seed, weeks, call_limit)
    except (AgentProcessError, Exception) as e:
        record("short duel", False, f"the agent did not finish the game: {e}")
        return results
    slow = max(rec1.times) if rec1.times else 0.0
    record("short duel", not rec1.errors and not sc.get("forfeit") and len(rec1.actions) > 0,
           f"{len(rec1.actions)} decisions over {weeks} weeks; "
           + (f"errors: {rec1.errors[:2]}" if rec1.errors else f"score {sc['A']['score_cr']} cr vs baseline {sc['B']['score_cr']} cr"))
    bad = sc.get("bad_log") or []
    record("decision form", not bad, "every decision was in the documented form" if not bad else
           f"{len({w for w, _ in bad})} decisions had a part the game ignored (five forfeit a head-to-head game); "
           f"first, in week {bad[0][0]}: {bad[0][1]}")
    record("decision time", slow <= call_limit, f"slowest decision {slow:.2f} s (limit {call_limit:.0f} s)")

    rec2, _ = play(repo, image, seed, weeks, call_limit)
    diff = next((i + 1 for i, (a, b) in enumerate(zip(rec1.actions, rec2.actions)) if a != b), None)
    same = diff is None and len(rec1.actions) == len(rec2.actions)
    inform("repeatable", "the same game twice gave identical decisions" if same else
           f"decision {diff or min(len(rec1.actions), len(rec2.actions)) + 1} differs between two identical games "
           "(allowed; a fixed random seed such as random.Random(42) makes your results easier to compare)")

    if log_path:
        try:
            ok_n, total, first = replay_log(repo, image, log_path, call_limit, tolerance)
            share = ok_n / total if total else 0.0
            inform("match log", f"{ok_n}/{total} decisions the same as in the log, every number within {tolerance:.0%} ({share:.0%})"
                   + (f"; first difference at decision {first}" if first else ""))
        except Exception as e:
            inform("match log", f"could not replay {log_path}: {e}")

    passed = all(r["ok"] for r in results)
    out("\nAll checks passed: this repository should pass the official verification." if passed else
        "\nSome checks failed: fix them before the code freeze.")
    return results


def main(args):
    res = run_checks(args.path, container=args.container, log_path=args.log, seed=args.seed, weeks=args.weeks,
                     call_limit=args.call_limit, match_share=args.match_share, tolerance=args.tolerance)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2)
    return 0 if res and all(r["ok"] for r in res) else 1
