"""Scoring: play an agent over many scenarios and average the result.

The organisers keep the leaderboard and final seed lists secret. Teams can practise on
any seeds they like; the scenario code is public, the seeds are not.
"""
import importlib
import importlib.util
import json
import os
import statistics
import sys
import time

from .engine import run


def load_agent(spec):
    """'package.module:Class', 'path/to/file.py:Class', 'container:<image>' or 'cmd:<command>' -> a new agent."""
    if spec.startswith(("container:", "cmd:")):
        from .remote import agent_from_spec
        return agent_from_spec(spec)
    # split at the LAST colon so Windows paths (C:\\teams\\x.py:Agent) work; no class part means Agent
    mod_name, sep, cls_name = spec.rpartition(":")
    if not sep or "/" in cls_name or "\\" in cls_name or cls_name.endswith(".py"):
        mod_name, cls_name = spec, "Agent"
    cls_name = cls_name or "Agent"
    if mod_name.endswith(".py") or os.path.sep in mod_name or "/" in mod_name:
        path = os.path.abspath(mod_name)
        sys.path.insert(0, os.path.dirname(path))
        s = importlib.util.spec_from_file_location("team_agent", path)
        mod = importlib.util.module_from_spec(s)
        s.loader.exec_module(mod)
    else:
        mod = importlib.import_module(mod_name)
    return getattr(mod, cls_name)()


def parse_seeds(text):
    seeds = []
    for part in str(text).split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            seeds.extend(range(int(a), int(b) + 1))
        elif part:
            seeds.append(int(part))
    return seeds


def review_offset(spec, seed):
    """None/'0'/int -> that offset; 'random' -> a fixed pseudo-random offset per seed (hidden evaluation)."""
    if spec in (None, ""):
        return None
    if str(spec) == "random":
        import random
        return random.Random(seed * 31 + 7).randint(0, 12)
    return int(spec)


def evaluate(agent_spec, seeds, round=1, weeks=None, verbose=True, offset=None):
    rows = []
    for seed in seeds:
        t = time.time()
        g = run(load_agent(agent_spec), seed=seed, round=round, weeks=weeks, offset=review_offset(offset, seed))
        s = g.score()
        s["seed"] = seed
        s["seconds"] = round_(time.time() - t, 1)
        rows.append(s)
        if verbose:
            print(f"seed {seed:>4}: score {s['score_cr']:>9.1f} cr | cash {s['cash_cr']:>8.1f} | service {s['avg_service']:.3f}"
                  f" | customers lost {s['customers_lost']}" + (f" | BANKRUPT wk {s['bankrupt_week']}" if s["bankrupt_week"] is not None else "")
                  + f" | {s['seconds']}s")
    scores = [r["score_cr"] for r in rows]
    skills = {}
    for k in rows[0]["skills"]:
        g = [r["skills"][k]["grade"] for r in rows if r["skills"][k]["grade"] is not None]
        skills[k] = round_(statistics.mean(g), 1) if g else None
    summary = {"agent": agent_spec, "round": round, "runs": len(rows), "mean_score_cr": round_(statistics.mean(scores), 2),
               "stdev_cr": round_(statistics.pstdev(scores), 2), "min_cr": min(scores), "max_cr": max(scores),
               "mean_service": round_(statistics.mean(r["avg_service"] for r in rows), 3),
               "bankruptcies": sum(1 for r in rows if r["bankrupt_week"] is not None),
               "skill_profile": skills, "runs_detail": rows}
    return summary


def round_(x, n):
    return round(x, n)


if __name__ == "__main__":
    print(json.dumps(evaluate(sys.argv[1], parse_seeds(sys.argv[2])), indent=2))
