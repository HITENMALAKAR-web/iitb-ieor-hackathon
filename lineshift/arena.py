"""LineShift arena: a live server that ranks agents by Elo from head-to-head duels.

All day long the arena picks two agents, plays a 20-year duel on a hidden seed (random quarter
calendar, random sides), updates both Elo ratings and publishes a live leaderboard with replays.

    python -m lineshift arena --dir arena --agents lineshift.agents:BaselineAgent,... --workers 13 --port 8800

Team submissions are either container images built from a pinned GitHub commit and listed in
<dir>/teams.json (python -m lineshift build-agent; every match then runs the agent with no network,
a read-only file system and resource limits), or, for trusted local testing, files in <dir>/agents/:
<team>.py or <team>/agent.py, each with a class `Agent`. The arena rescans the folder every minute. A changed file is a new version: it starts
from its team's current rating, with a provisional (faster-moving) rating for its first games, and
the old version stops playing.

Rules of a match:
- A match is two duels (games) on the same hidden seed: agent a runs CRS and b runs SSI, then the
  sides are swapped. Each agent's company values from the two games are added up, and the higher
  total wins the match (1 point); totals within 1% are a draw (half a point each). Each agent has
  run each company once on the same scenario, so an advantage one company has cancels out.
  One Elo update per match.
- An agent that uses more than its thinking budget for the game forfeits it. An agent that does
  not load, or a match that hangs past the hard time limit, is logged and not rated, except that a
  load failure is a forfeit for the agent that failed to load.
- Elo: expected = 1 / (1 + 10^((Rb - Ra) / 400)); K = 40 for the first 20 games, then 20.
"""
import gzip
import hashlib
import json
import math
import multiprocessing as mp
import os
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
START_RATING = 1200.0
PROVISIONAL_GAMES = 20
DRAW_MARGIN = 0.01
KEEP_REPLAYS = 40


# ---------------------------------------------------------------- Elo
def expected(ra, rb):
    return 1.0 / (1.0 + 10 ** ((rb - ra) / 400.0))


def k_factor(games):
    return 40.0 if games < PROVISIONAL_GAMES else 20.0


def elo_update(ra, rb, score_a, games_a, games_b):
    """score_a = 1 win, 0.5 draw, 0 loss. Returns the new ratings."""
    ea = expected(ra, rb)
    return ra + k_factor(games_a) * (score_a - ea), rb + k_factor(games_b) * ((1 - score_a) - (1 - ea))


def match_score(result):
    """1 / 0.5 / 0 for company A from a duel score dict."""
    if result.get("forfeit"):
        return 0.0 if result["forfeit"] == "A" else 1.0
    a, b = result["A"]["score_cr"], result["B"]["score_cr"]
    if abs(a - b) <= DRAW_MARGIN * max(1.0, (abs(a) + abs(b)) / 2):
        return 0.5
    return 1.0 if a > b else 0.0


def combined_score(legs):
    """1 / 0.5 / 0 for agent a from the games of a match. legs: for each game (a's company value in crore,
    b's company value, who forfeited it: "a", "b" or None). The higher total value wins; totals within
    DRAW_MARGIN are a draw. A forfeited game loses the match (one each: a draw)."""
    lost = [l[2] for l in legs if l[2]]
    if lost:
        fa, fb = lost.count("a"), lost.count("b")
        return 0.5 if fa == fb else (0.0 if fa > fb else 1.0)
    a, b = sum(l[0] for l in legs), sum(l[1] for l in legs)
    if abs(a - b) <= DRAW_MARGIN * max(1.0, (abs(a) + abs(b)) / 2):
        return 0.5
    return 1.0 if a > b else 0.0


def pick_pair(entries, rng, busy=()):
    """Weighted random pair: agents with fewer games are picked more often; opponents with a close
    rating are preferred but anyone can meet anyone."""
    pool = [e for e in entries if e["active"] and e["id"] not in busy]
    if len(pool) < 2:
        pool = [e for e in entries if e["active"]]
    if len(pool) < 2:
        return None
    w1 = [1.0 / (1 + e["games"]) ** 0.5 for e in pool]
    a = rng.choices(pool, weights=w1)[0]
    rest = [e for e in pool if e["id"] != a["id"]]
    w2 = [0.25 + math.exp(-abs(e["rating"] - a["rating"]) / 300.0) for e in rest]
    b = rng.choices(rest, weights=w2)[0]
    return (a, b) if rng.random() < 0.5 else (b, a)


# ---------------------------------------------------------------- one match (child process)
def _match_worker(job, queue):
    import sys
    sys.setrecursionlimit(10000)
    from .duel import run_duel
    from .scoring import load_agent
    out = {"id": job["id"], "a": job["a"]["id"], "b": job["b"]["id"], "seed": job["seed"], "offset": job["offset"],
           "round": job["round"], "started": job["started"]}
    agents = {}
    for side in ("a", "b"):
        try:
            agents[side] = load_agent(job[side]["spec"])
        except Exception as e:
            out.update(error=f"load failed for {job[side]['id']}: {e!r}", forfeit="A" if side == "a" else "B")
            queue.put(out)
            return
    # A match is two duels on the same seed with sides swapped: leg 1 agent a runs CRS, leg 2 it runs
    # SSI. The match goes to the higher total company value over both, which cancels any advantage one
    # company has.
    try:
        legs, skills = [], {"a": {}, "b": {}}
        for leg, (pa, pb) in enumerate((("a", "b"), ("b", "a")), 1):
            fresh = {side: (agents[side] if leg == 1 else load_agent(job[side]["spec"])) for side in ("a", "b")}
            d = run_duel(fresh[pa], fresh[pb], seed=job["seed"], round=job["round"], weeks=job["weeks"],
                         offset=job["offset"], budget=job["budget"])
            sc = d.score()
            res = {"A": {k: sc["A"][k] for k in ("score_cr", "cash_cr", "avg_service", "bankrupt_week")},
                   "B": {k: sc["B"][k] for k in ("score_cr", "cash_cr", "avg_service", "bankrupt_week")},
                   "forfeit": sc["forfeit"], "share_A": sc["final_market_share_A"], "think": sc["think_seconds"]}
            s_comp_a = match_score(res)                       # 1 / 0.5 / 0 for company A (CRS)
            legs.append({"crs": job[pa]["id"], "ssi": job[pb]["id"], "result": res,
                         "score_a": s_comp_a if pa == "a" else 1 - s_comp_a})
            for side, comp in ((pa, "A"), (pb, "B")):
                for k, v in sc[comp]["skills"].items():
                    if v["grade"] is not None:
                        skills[side].setdefault(k, []).append(v["grade"])
            if job.get("replay_path"):
                path = job["replay_path"].replace(".json.gz", f"_leg{leg}.json.gz")
                rep = d.replay(job[pa]["team"], job[pb]["team"])
                with gzip.open(path, "wt", encoding="utf-8") as f:
                    json.dump(rep, f, separators=(",", ":"))
                legs[-1]["replay"] = os.path.basename(path)
        comp = {"a": ("A", "B"), "b": ("B", "A")}       # leg -> (a's company, b's company), by who runs CRS
        totals = [(l["result"][comp[pa][0]]["score_cr"], l["result"][comp[pa][1]]["score_cr"],
                   {"A": pa, "B": "b" if pa == "a" else "a"}.get(l["result"]["forfeit"]))
                  for l, pa in zip(legs, ("a", "b"))]
        out.update(legs=legs, score_a=combined_score(totals), value_a=round(sum(t[0] for t in totals), 2),
                   value_b=round(sum(t[1] for t in totals), 2),
                   skills={("A" if s == "a" else "B"): {k: sum(v) / len(v) for k, v in g.items()} for s, g in skills.items()})
    except Exception as e:
        out["error"] = f"match failed: {e!r}"
    queue.put(out)


# ---------------------------------------------------------------- arena
class Arena:
    def __init__(self, root, house=(), workers=2, round=1, weeks=None, budget=1200.0, hard_limit=None, salt="", seed=None):
        self.root = os.path.abspath(root)
        self.agent_dir = os.path.join(self.root, "agents")
        self.replay_dir = os.path.join(self.root, "replays")
        for d in (self.root, self.agent_dir, self.replay_dir):
            os.makedirs(d, exist_ok=True)
        self.state_path = os.path.join(self.root, "state.json")
        self.log_path = os.path.join(self.root, "matches.jsonl")
        self.house = list(house)
        self.workers = max(1, int(workers))
        self.round, self.weeks, self.budget = round, weeks, budget
        self.hard_limit = hard_limit or (2 * (budget or 300) + 600)
        self.rng = random.Random(seed if seed is not None else hashlib.sha256((salt or str(time.time())).encode()).hexdigest())
        self.salt = salt
        self.lock = threading.Lock()
        self.running = {}            # match id -> {process, job, started}
        self.queue = mp.get_context("spawn").Queue()
        self.stop = threading.Event()
        self.load_state()
        self.scan()

    # ------------------------------------------------------------ state
    def load_state(self):
        if os.path.exists(self.state_path):
            with open(self.state_path, encoding="utf-8") as f:
                s = json.load(f)
            self.entries, self.matches, self.counter, self.started = s["entries"], s["matches"], s["counter"], s.get("started", time.time())
        else:
            self.entries, self.matches, self.counter, self.started = {}, [], 0, time.time()

    def save_state(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"entries": self.entries, "matches": self.matches[-300:], "counter": self.counter, "started": self.started}, f)
        os.replace(tmp, self.state_path)

    def _add(self, eid, team, spec, digest, house):
        prev = [e for e in self.entries.values() if e["team"] == team and e["active"]]
        rating = prev[0]["rating"] if prev else START_RATING
        for e in prev:
            e["active"] = False
        self.entries[eid] = {"id": eid, "team": team, "spec": spec, "hash": digest, "house": house, "active": True,
                             "rating": rating, "games": 0, "won": 0, "drawn": 0, "lost": 0, "forfeits": 0,
                             "history": [[round(time.time()), round(rating, 1)]], "form": [], "skills": {}, "skill_n": {},
                             "added": time.time()}

    def scan(self):
        """Register house agents and every team file in <root>/agents (new or changed versions)."""
        with self.lock:
            for spec in self.house:
                team = spec.split(":")[-1].replace("Agent", "").lower() or spec
                eid = f"house:{team}"
                if eid not in self.entries:
                    self._add(eid, team, spec, "", True)
                self.entries[eid]["active"] = True
            seen = set()
            for name in sorted(os.listdir(self.agent_dir)):
                path = os.path.join(self.agent_dir, name)
                if os.path.isdir(path):
                    path, team = os.path.join(path, "agent.py"), name
                elif name.endswith(".py"):
                    team = name[:-3]
                else:
                    continue
                if not os.path.exists(path):
                    continue
                with open(path, "rb") as f:
                    digest = hashlib.sha256(f.read()).hexdigest()[:8]
                eid = f"{team}@{digest}"
                seen.add(team)
                if eid not in self.entries:
                    self._add(eid, team, f"{path}:Agent", digest, False)
                elif not self.entries[eid]["active"] and not any(e["team"] == team and e["active"] for e in self.entries.values()):
                    self.entries[eid]["active"] = True
            # container images built from GitHub commits (python -m lineshift build-agent ... --arena <dir>)
            tj = os.path.join(self.root, "teams.json")
            if os.path.exists(tj):
                with open(tj, encoding="utf-8") as f:
                    for t in json.load(f):
                        if not t.get("built"):
                            continue
                        eid = f"{t['team']}@{t['commit'][:8]}"
                        seen.add(t["team"])
                        if eid not in self.entries:
                            self._add(eid, t["team"], f"container:{t['image']}", t["commit"][:8], False)
            for e in self.entries.values():
                if not e["house"] and e["team"] not in seen:
                    e["active"] = False   # the team removed its file
            self.save_state()

    # ------------------------------------------------------------ matches
    def _launch(self):
        with self.lock:
            busy = {x for r in self.running.values() for x in (r["job"]["a"]["id"], r["job"]["b"]["id"])}
            pair = pick_pair(list(self.entries.values()), self.rng, busy)
            if not pair:
                return False
            a, b = pair
            self.counter += 1
            mid = f"m{self.counter:06d}"
            job = {"id": mid, "a": {k: a[k] for k in ("id", "team", "spec")}, "b": {k: b[k] for k in ("id", "team", "spec")},
                   "seed": self.rng.randrange(10 ** 9), "offset": self.rng.randint(0, 12), "round": self.round,
                   "weeks": self.weeks, "budget": self.budget, "started": time.time(),
                   "replay_path": os.path.join(self.replay_dir, f"{mid}.json.gz")}
        p = mp.get_context("spawn").Process(target=_match_worker, args=(job, self.queue), daemon=True)
        p.start()
        with self.lock:
            self.running[mid] = {"process": p, "job": job}
        return True

    def _record(self, out):
        with self.lock:
            run = self.running.pop(out["id"], None)
            if run is None:          # already recorded (e.g. timed out); ignore a late message
                return
            ea, eb = self.entries.get(out["a"]), self.entries.get(out["b"])
            rec = {"id": out["id"], "a": out["a"], "b": out["b"], "team_a": ea["team"] if ea else out["a"],
                   "team_b": eb["team"] if eb else out["b"], "finished": time.time(),
                   "seconds": round(time.time() - out["started"], 1), "replay": out.get("replay")}
            if out.get("error") and not out.get("forfeit"):
                rec.update(status="void", note=out["error"])
            elif ea and eb:
                if out.get("legs"):
                    s = out["score_a"]
                    legs = out["legs"]
                    rec.update(legs=[{k: l[k] for k in ("crs", "ssi", "score_a")} | {
                        "value_crs": l["result"]["A"]["score_cr"], "value_ssi": l["result"]["B"]["score_cr"],
                        "share_crs": l["result"]["share_A"], "forfeit": l["result"].get("forfeit"),
                        "replay": l.get("replay")} for l in legs])
                    rec["replay"] = legs[0].get("replay")
                    # a forfeit in either leg counts against that agent
                    f = [("A" if l["crs"] == out["a"] else "B") if l["result"].get("forfeit") == "A"
                         else ("B" if l["crs"] == out["a"] else "A") if l["result"].get("forfeit") == "B" else None for l in legs]
                    if any(f):
                        rec["forfeit"] = next(x for x in f if x)
                else:
                    s = 0.0 if out["forfeit"] == "A" else 1.0
                    rec.update(forfeit=out["forfeit"], note=out.get("error"))
                ra, rb = ea["rating"], eb["rating"]
                na, nb = elo_update(ra, rb, s, ea["games"], eb["games"])
                for e, new, sc, side in ((ea, na, s, "A"), (eb, nb, 1 - s, "B")):
                    e["rating"] = new
                    e["games"] += 1
                    e["won" if sc > 0.5 else "drawn" if sc == 0.5 else "lost"] += 1
                    if rec.get("forfeit") == side:
                        e["forfeits"] += 1
                    e["form"] = (e["form"] + ["W" if sc > 0.5 else "D" if sc == 0.5 else "L"])[-10:]
                    e["history"] = (e["history"] + [[round(time.time()), round(new, 1)]])[-200:]
                    for k, g in (out.get("skills", {}).get(side) or {}).items():
                        if g is not None:
                            n = e["skill_n"].get(k, 0)
                            e["skills"][k] = round((e["skills"].get(k, 0) * n + g) / (n + 1), 1)
                            e["skill_n"][k] = n + 1
                rec.update(status="rated", score_a=s, value_a=out.get("value_a"), value_b=out.get("value_b"), elo_a=[round(ra, 1), round(na, 1)], elo_b=[round(rb, 1), round(nb, 1)])
            else:
                rec.update(status="void", note="agent no longer registered")
            self.matches.append(rec)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
            self._prune_replays()
            self.save_state()

    def _prune_replays(self):
        files = sorted(f for f in os.listdir(self.replay_dir) if f.endswith(".json.gz"))
        for f in files[:-KEEP_REPLAYS]:
            try:
                os.remove(os.path.join(self.replay_dir, f))
            except OSError:
                pass

    def _reap(self):
        while True:
            try:
                out = self.queue.get_nowait()
            except Exception:
                break
            self._record(out)
        now = time.time()
        for mid, r in list(self.running.items()):
            p, job = r["process"], r["job"]
            if not p.is_alive() and now - job["started"] > 5 and mid in self.running:
                p.join(0.1)
                if mid in self.running and p.exitcode not in (0, None):
                    self._record({"id": mid, "a": job["a"]["id"], "b": job["b"]["id"], "started": job["started"],
                                  "error": f"match process ended with code {p.exitcode}"})
            elif now - job["started"] > self.hard_limit:
                p.terminate()
                self._record({"id": mid, "a": job["a"]["id"], "b": job["b"]["id"], "started": job["started"],
                              "error": f"match exceeded the hard time limit of {self.hard_limit:.0f} s"})

    def run(self, max_matches=None):
        last_scan = time.time()
        launched = 0
        while not self.stop.is_set():
            self._reap()
            while len(self.running) < self.workers and (max_matches is None or launched < max_matches):
                if not self._launch():
                    break
                launched += 1
            if max_matches is not None and launched >= max_matches and not self.running:
                break
            if time.time() - last_scan > 60:
                self.scan()
                last_scan = time.time()
            time.sleep(0.5)

    # ------------------------------------------------------------ views
    def snapshot(self):
        with self.lock:
            rated = [m for m in self.matches if m.get("status") == "rated"]
            hour = [m for m in rated if m["finished"] > time.time() - 3600]
            board = sorted((e for e in self.entries.values() if e["active"]), key=lambda e: -e["rating"])
            return {"now": time.time(), "started": self.started, "round": self.round, "games": len(rated),
                    "games_last_hour": len(hour), "workers": self.workers, "budget": self.budget,
                    "board": [{k: e[k] for k in ("id", "team", "house", "rating", "games", "won", "drawn", "lost", "forfeits",
                                                 "form", "history", "skills")} for e in board],
                    "playing": [{"id": mid, "a": self.entries[r["job"]["a"]["id"]]["team"], "b": self.entries[r["job"]["b"]["id"]]["team"],
                                 "since": r["job"]["started"]} for mid, r in self.running.items()
                                if r["job"]["a"]["id"] in self.entries and r["job"]["b"]["id"] in self.entries],
                    "recent": list(reversed(self.matches[-40:]))}


# ---------------------------------------------------------------- web server
def make_handler(arena):
    page_path = os.path.join(HERE, "viewer", "arena.html")
    viewer_path = os.path.join(HERE, "viewer", "viewer3d.html")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                with open(page_path, encoding="utf-8") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if path == "/api/state":
                return self._send(200, json.dumps(arena.snapshot()), "application/json")
            if path.startswith("/replay/"):
                name = os.path.basename(path[len("/replay/"):])
                fp = os.path.join(arena.replay_dir, name + ".json.gz")
                if not name.startswith("m") or not os.path.exists(fp):
                    return self._send(404, "Replay not kept any more (only the latest are stored).", "text/plain")
                with gzip.open(fp, "rt", encoding="utf-8") as f:
                    data = f.read()
                with open(viewer_path, encoding="utf-8") as f:
                    html = f.read()
                html = html.replace("/*__REPLAY_JSON__*/null", data.replace("</", "<\\/"))
                return self._send(200, html, "text/html; charset=utf-8")
            return self._send(404, "not found", "text/plain")
    return H


def serve(arena, host="127.0.0.1", port=8800, max_matches=None):
    httpd = ThreadingHTTPServer((host, port), make_handler(arena))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    print(f"LineShift arena: leaderboard at http://{host}:{port}/  ({arena.workers} parallel matches)")
    try:
        arena.run(max_matches=max_matches)
        if max_matches is not None:
            print("demo finished; leaderboard stays up (Ctrl+C to stop)")
            while True:
                time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        arena.stop.set()
        httpd.shutdown()
