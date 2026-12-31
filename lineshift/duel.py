"""Head-to-head mode: two companies, each run by its own agent, compete for one market.

Two fictitious makers of rail and truck components compete: CRS (Coach & Road Supplies,
company A) starts with plants in Faridabad, Pune and Chennai; SSI (Standard Supplies India,
company B) starts with the same lines in Sanand, Hosur and Nagpur. Both may open plants anywhere
else, including in each other's towns. Plants, customers and all numbers are synthetic.

The market is twice the size of the solo game. The two companies start identical: every customer
splits its demand 50/50 between them. At each quarterly review every customer moves up to 5 points
of its business towards the supplier that served it better over the quarter (on-time delivery,
and a nearby plant), so one good quarter turns 50/50 into 55/45. Customers keep at least 10% with
each supplier. Customers grow or shrink over the years and their total is split by these shares.
New customers invite bids that both companies can accept; the better supplier wins.

Each company plans at the same quarterly reviews and sees only what a real firm sees of its
rival: plants and lines (they are visible from the road), market shares, the rival's on-time
rate and trailing revenue, and news of its building projects and contract wins.

Weather hits whoever has a plant in the town. Equipment failures are mirrored, so both companies
lose a comparable line at the same time.

The starting conditions move a little with the seed (vary_world): starting cash, customers' demand and
each town's wages, costs, hiring pool and staff turnover. SSI's home towns cost the same to run as the
CRS towns they mirror before that variation (level_towns), so neither company is systematically cheaper;
the towns still lie in different places and have room for a different number of lines. SSI's towns are
further from most customers and in return stop less often for weather (scenario.INLAND_WEATHER). The
companies are therefore close but not identical (with the same agent on both, SSI ended ahead in 45 of 96
duels, CRS in 41), so a match is two duels on one seed with the companies swapped, won on the total value
of both.
"""
import builtins
import copy
import random
import time as _time

from .engine import Game, public_info, too_deep, _ev, CR
from .scenario import generate
from .seeds import key, stream
from .world import load_world, week_date

COMPANIES = {"A": {"name": "CRS", "short": "CRS", "full": "Coach & Road Supplies", "color": "#0f5190"},
             "B": {"name": "SSI", "short": "SSI", "full": "Standard Supplies India", "color": "#e8730c"}}
MIRROR = {"FBD": "SND", "SND": "FBD", "PUN": "HSR", "HSR": "PUN", "CHN": "NGP", "NGP": "CHN", "VZG": "VZG"}
B_OPEN = {"FBD": (850_000_000, 30), "PUN": (800_000_000, 30), "CHN": (700_000_000, 26)}
MARKET_SCALE = 2.0      # the duel market is twice the solo market
START_SHARE = 0.5       # both companies start with half of every customer
QUARTER_STEP = 0.05     # most share a customer moves at one quarterly review
SHARE_FLOOR = 0.10      # a customer keeps at least this much with each supplier
BAD_DECISION_LIMIT = 5  # this many decisions with a part not in the documented form forfeit the game


# How far the starting conditions of a duel move with its seed (each value is drawn evenly within +/- this share).
VARY = {"start_cash": 0.15, "demand": 0.10, "wage_weekly": 0.05, "fixed_cost_weekly": 0.08, "hire_pool_weekly": 0.20,
        "attrition_annual": 0.15}


def vary_world(world, seed):
    """A copy of the world with its starting conditions moved a little, the same way for every game on this
    seed: starting cash, each customer's and prospect's demand, and each town's wages, fixed costs, hiring pool
    and staff turnover. Both companies of a duel, and both games of a match, get the same varied world, so it
    stays a like-for-like comparison; but no two matches start from quite the same position, so an agent
    cannot rely on numbers it has memorised and has to read its starting position from `info`."""
    W, rng = copy.deepcopy(world), stream(seed, 104729, 17)
    move = lambda key: 1 + rng.uniform(-VARY[key], VARY[key])
    W["start_cash"] = round(W["start_cash"] * move("start_cash"), -5)
    for group in ("customers", "prospects"):
        for cid in sorted(W.get(group, {})):
            k = move("demand")
            W[group][cid]["demand"] = {p: round(q * k, 1) for p, q in W[group][cid]["demand"].items()}
    for sid in sorted(W["sites"]):
        s = W["sites"][sid]
        s["wage_weekly"] = round(s["wage_weekly"] * move("wage_weekly"), -1)
        s["fixed_cost_weekly"] = round(s["fixed_cost_weekly"] * move("fixed_cost_weekly"), -3)
        s["hire_pool_weekly"] = max(1, round(s["hire_pool_weekly"] * move("hire_pool_weekly")))
        s["attrition_annual"] = round(s["attrition_annual"] * move("attrition_annual"), 4)
    return W


# What a town costs to run. In a duel each of SSI's home towns takes these from the CRS town it mirrors, so
# neither company starts with systematically cheaper plants; where the towns are, and how many lines fit,
# still differ. The seed's variation (vary_world) is then drawn for every town separately, so in any one
# match the towns do differ a little, sometimes in one company's favour and sometimes in the other's.
LEVELLED = ("wage_weekly", "fixed_cost_weekly", "attrition_annual", "hire_pool_weekly")


def level_towns(world):
    W = copy.deepcopy(world)
    for sid, s in world["sites"].items():
        if s["existing"]:
            for k in LEVELLED:
                W["sites"][MIRROR[sid]][k] = s[k]
    return W


def duel_worlds(world=None):
    W = world or load_world()
    A, B = copy.deepcopy(W), copy.deepcopy(W)
    for sid, s in B["sites"].items():
        if W["sites"].get(MIRROR.get(sid, ""), {}).get("existing") and not W["sites"][sid]["existing"]:
            src = W["sites"][MIRROR[sid]]
            s.update(existing=True, open_cost=0, open_weeks=0, book_value=src["book_value"])
        elif W["sites"][sid]["existing"]:
            cost, weeks = B_OPEN.get(sid, (800_000_000, 30))
            s.update(existing=False, open_cost=cost, open_weeks=weeks, book_value=0)
    B["initial_lines"] = [{"site": MIRROR[l["site"]], "product": l["product"]} for l in W["initial_lines"]]
    A["name"], B["name"] = COMPANIES["A"]["name"], COMPANIES["B"]["name"]
    return A, B


def mirror_scenario(S):
    """Company B's view of the shared scenario: same market and weather, mirrored equipment failures and mandates."""
    T = dict(S)
    T["breakdowns"] = [dict(b, site=MIRROR.get(b["site"], b["site"]), line=None) for b in S.get("breakdowns", [])]
    T["mandates"] = [dict(m, site=MIRROR.get(m["site"], m["site"])) for m in S.get("mandates", [])]
    news = []
    for n in S["news"]:
        if n.get("tags", {}).get("mandate"):
            site = MIRROR.get(n["tags"].get("site"), n["tags"].get("site"))
            n = dict(n, headline=n["headline"].replace("Faridabad", "Sanand"),
                     body=n["body"].replace("Faridabad", "Sanand"), tags=dict(n["tags"], site=site))
        news.append(n)
    T["news"] = news
    return T


class Duel:
    def __init__(self, seed=0, round=1, weeks=None, offset=None, world=None, budget=None, vary=True, demand=None,
                 insolvency_forfeit=False):
        """insolvency_forfeit: a company that goes insolvent forfeits the game (both in the same week: values decide).
        vary: move the starting conditions a little with the seed (see vary_world); False plays the plain world.
        demand: name of the stored pool of demand worlds to draw from (see demand_model.py); None = the default pool."""
        world = level_towns(world or load_world())
        if vary:
            world = vary_world(world, seed)
        self.budget = budget            # seconds of thinking time per agent for the whole game (None = unlimited)
        self.act_time = {"A": 0.0, "B": 0.0}
        self.forfeit = None             # "A" or "B": who lost the game outright (time budget, bad decisions, insolvency)
        self.insolvency_forfeit = insolvency_forfeit
        self.WA, self.WB = duel_worlds(world)
        S = generate(seed, self.WA, round_no=round, weeks=weeks, pool=demand)
        self.S = S
        self.g = {"A": Game(seed, round, S["weeks"], self.WA, S, offset=offset),
                  "B": Game(seed, round, S["weeks"], self.WB, mirror_scenario(S), offset=offset)}
        self.g["B"].rng.seed(key(seed, 7919, 18))   # independent attrition draws for the second company
        for g in self.g.values():
            g.market_scale = MARKET_SCALE
        self.weeks = S["weeks"]
        self.s = {cid: START_SHARE for cid in self.WA["customers"]}   # company A's share of each customer
        self.share_hist = []
        self.value_hist = []            # (week, company value of A, of B) at every quarterly review, for the replay
        self._ev_seen = {"A": 0, "B": 0}
        self.done = False
        self.result = None
        self._apply_shares()

    # ------------------------------------------------------------ market
    def _apply_shares(self):
        self.g["A"].share = {cid: MARKET_SCALE * s for cid, s in self.s.items()}
        self.g["B"].share = {cid: MARKET_SCALE * (1 - s) for cid, s in self.s.items()}

    def _service(self, g, cid):
        c = g.customers.get(cid)
        recent = [r for r in (c["resolved"] if c else []) if r[0] > g.week - 13]
        if sum(r[1] for r in recent) > 0:
            return g._service(c)
        hist = g.kpi_hist[-13:]
        return sum(k["service"] for k in hist) / len(hist) if hist else 0.9

    def _distance(self, g, cid):
        d = [g.dist[sid][cid] for sid, s in g.sites.items() if s["open"] and cid in g.dist[sid]]
        return min(d) if d else 3000.0

    def _attract(self, key, cid):
        g = self.g[key]
        return max(0.01, self._service(g, cid)) ** 6 / (1 + self._distance(g, cid) / 1500)

    def _quarter_shift(self):
        """At each review, every customer moves up to QUARTER_STEP of its business to the better supplier."""
        w = self.g["A"].week
        for cid in list(self.s):
            ca = self.g["A"].customers.get(cid)
            if ca is None or w < ca["start_week"] + 4:
                continue
            aA, aB = self._attract("A", cid), self._attract("B", cid)
            s = self.s[cid]
            move = max(-QUARTER_STEP, min(QUARTER_STEP, aA / (aA + aB) - s))
            lo, hi = min(SHARE_FLOOR, s), max(1 - SHARE_FLOOR, s)
            self.s[cid] = round(min(hi, max(lo, s + move)), 4)
        self._apply_shares()

    # ------------------------------------------------------------ information about the rival
    def _rival_info(self, key):
        other = "B" if key == "A" else "A"
        g = self.g[other]
        hist = g.kpi_hist[-52:]
        plants = {}
        for sid, s in g.sites.items():
            if s["open"] or s["opening_week"] is not None:
                plants[sid] = {"open": s["open"], "under_construction": not s["open"],
                               "lines": sorted(l["product"] for l in g.lines if l["site"] == sid and l["status"] != "closed")}
        share = {cid: round(1 - v if other == "B" else v, 3) for cid, v in self.s.items()}
        return {"name": COMPANIES[other]["name"], "full_name": COMPANIES[other]["full"], "plants": plants,
                "on_time_13w": round(sum(k["service"] for k in hist[-13:]) / max(1, len(hist[-13:])), 3),
                "revenue_52w": round(sum(k["revenue"] for k in hist)), "market_share": share}

    def observe(self, key):
        obs = self.g[key].observe()
        obs["company"] = COMPANIES[key]["name"]
        obs["market_share"] = {cid: round(v if key == "A" else 1 - v, 3) for cid, v in self.s.items()}
        obs["rival"] = self._rival_info(key)
        return obs

    def _forward_news(self):
        """The rival's visible moves (construction, plant openings, contract wins) appear in your news."""
        for key, other in (("A", "B"), ("B", "A")):
            src, dst = self.g[key], self.g[other]
            for e in src.events[self._ev_seen[key]:]:
                if e["kind"] in ("internal", "rfq") and any(k in e["headline"] for k in ("Construction", "plant is open", "Building", "Moving", "Contract won")):
                    dst.events.append(_ev(e["week"], "competitor", f"{COMPANIES[key]['short']}: {e['headline']}", **e.get("tags", {})))
            self._ev_seen[key] = len(src.events)

    def _resolve_bids(self, acts):
        """When both accept the same bid, the better supplier for that customer wins it."""
        gA = self.g["A"]
        for rid, r in gA.rfqs.items():
            if r["status"] != "pending":
                continue
            rfq = {k: acts[k].get("rfq") if isinstance(acts[k].get("rfq"), dict) else {} for k in "AB"}
            ok = {k: str(rfq[k].get(rid, "")).lower() in ("accept", "yes", "true", "1") for k in "AB"}
            if ok["A"] and ok["B"]:
                cid = r["prospect"]
                win = "A" if self._attract("A", cid) >= self._attract("B", cid) else "B"
                lose = "B" if win == "A" else "A"
                acts[lose].setdefault("rfq", {})[rid] = "decline"
                self._pending_win = getattr(self, "_pending_win", []) + [(rid, win)]
            elif ok["A"] or ok["B"]:
                self._pending_win = getattr(self, "_pending_win", []) + [(rid, "A" if ok["A"] else "B")]

    def _settle_bids(self):
        for rid, win in getattr(self, "_pending_win", []):
            lose = "B" if win == "A" else "A"
            gw, gl = self.g[win], self.g[lose]
            r = gw.rfqs.get(rid)
            if not r or r["status"] != "accepted":
                continue
            cid = r["prospect"]
            if cid not in gl.customers:
                pr = gl.W["prospects"][cid]
                gl.customers[cid] = gl._new_customer(cid, pr, r["demand"], r["price_factor"], r["start_week"])
            gl.rfqs[rid]["status"] = "lost"
            self.s[cid] = 1.0 if win == "A" else 0.0
            gl.events.append(_ev(gl.week, "competitor", f"{COMPANIES[win]['short']} wins the {r['name']} contract", customer=cid))
        self._pending_win = []
        self._apply_shares()

    # ------------------------------------------------------------ play
    def step(self, agents):
        gA, gB = self.g["A"], self.g["B"]
        acts, raw = {"A": None, "B": None}, {}
        if gA.is_review():
            self.value_hist.append((gA.week, gA.score()["score_cr"], gB.score()["score_cr"]))
            if gA.week > 0:
                self._quarter_shift()
            for k in "AB":
                try:
                    obs = self.observe(k)
                    t0 = _time.perf_counter()
                    try:
                        acts[k] = agents[k].act(obs) or {}
                    finally:             # time spent counts against the budget even when the call fails
                        self.act_time[k] += _time.perf_counter() - t0
                except Exception as e:   # a crashing agent changes nothing this quarter
                    self.g[k]._warn(f"agent error: {e!r}")
                    acts[k] = {}
                    if getattr(e, "fatal", False):   # the agent process hung or died: forfeit
                        self.forfeit = k
                        self.done = True
                        return
                if too_deep(acts[k]):
                    acts[k] = "nested too deeply"
                if not isinstance(acts[k], dict):     # handed to the engine as it is, which counts it as a bad decision
                    raw[k], acts[k] = acts[k], {}
                for bad in ("winback",):
                    acts[k].pop(bad, None)
            if self.budget is not None:
                over = [k for k in "AB" if self.act_time[k] > self.budget]
                if over:   # the slower agent forfeits the game
                    self.forfeit = max(over, key=lambda k: self.act_time[k])
                    self.done = True
                    return
            self._resolve_bids(acts)
        gA.step(raw.get("A", acts["A"]))
        gB.step(raw.get("B", acts["B"]))
        over = [k for k in "AB" if self.g[k].bad_decisions >= BAD_DECISION_LIMIT]
        if len(over) == 1:      # too many decisions not in the documented form: that company forfeits (both: play on)
            self.forfeit = over[0]
            self.done = True
            return
        self._settle_bids()
        self._forward_news()
        self.share_hist.append(dict(self.s))
        if gA.done or gB.done:
            self.done = True
            broke = [k for k in "AB" if self.g[k].bankrupt_week is not None]
            if self.insolvency_forfeit and len(broke) == 1:
                self.forfeit = broke[0]

    def play(self, agentA, agentB):
        agents = {"A": agentA, "B": agentB}
        for k, a in agents.items():
            if hasattr(a, "reset"):
                info = public_info(self.g[k].W)
                info["company"] = COMPANIES[k]["name"]
                a.reset(info)
        try:
            while not self.done:
                self.step(agents)
        finally:
            for a in agents.values():   # stop agent processes or containers
                if hasattr(a, "close"):
                    try:
                        a.close()
                    except Exception:
                        pass
        return self.score()

    def score(self):
        sa, sb = self.g["A"].score(), self.g["B"].score()
        revA = sum(k["revenue"] for k in self.g["A"].kpi_hist[-52:])
        revB = sum(k["revenue"] for k in self.g["B"].kpi_hist[-52:])
        win = "A" if sa["score_cr"] > sb["score_cr"] else "B" if sb["score_cr"] > sa["score_cr"] else None
        if self.forfeit:
            win = "B" if self.forfeit == "A" else "A"
        return {"A": sa, "B": sb, "winner": win, "gap_cr": round(sa["score_cr"] - sb["score_cr"], 2),
                "final_market_share_A": round(revA / max(1, revA + revB), 3), "forfeit": self.forfeit,
                "think_seconds": {k: round(v, 2) for k, v in self.act_time.items()}}

    # ------------------------------------------------------------ replay
    def replay(self, nameA="A", nameB="B"):
        gA, gB = self.g["A"], self.g["B"]
        sites = {}
        for k, g in (("A", gA), ("B", gB)):
            for sid, v in g.W["sites"].items():
                lat, lon = v["lat"], v["lon"]
                if k == "B":   # place the rival's lot beside any lot in the same town
                    lat, lon = lat - 0.55, lon + 0.75
                sites[f"{k}:{sid}"] = {"name": v["name"], "lat": lat, "lon": lon, "existing": v["existing"],
                                       "max_lines": v["max_lines"], "company": k}
        base = gA.replay(nameA)
        meta = base["meta"]
        meta.update(sites=sites, agent=f"{nameA} vs {nameB}",
                    duel={k: dict(COMPANIES[k], agent=n) for k, n in (("A", nameA), ("B", nameB))})
        frames = []
        n = min(len(gA.frames), len(gB.frames))
        for i in range(n):
            fa, fb = gA.frames[i], gB.frames[i]
            w = fa["w"]
            st = {f"A:{s}": v for s, v in fa["sites"].items()}
            st.update({f"B:{s}": v for s, v in fb["sites"].items()})
            flows = [[f"A:{x[0]}"] + x[1:] for x in fa["flows"]] + [[f"B:{x[0]}"] + x[1:] for x in fb["flows"]]
            share = self.share_hist[i] if i < len(self.share_hist) else self.s
            cust = {}
            for cid in set(fa["customers"]) | set(fb["customers"]):
                ca, cb = fa["customers"].get(cid), fb["customers"].get(cid)
                both = [c for c in (ca, cb) if c]
                sA = share.get(cid, 0.5)
                svc = (ca["service"] if ca else 1) * sA + (cb["service"] if cb else 1) * (1 - sA)
                cust[cid] = {"active": any(c["active"] for c in both), "started": any(c["started"] for c in both),
                             "service": round(svc, 3), "strikes": max(c["strikes"] for c in both),
                             "demand_value": sum(c["demand_value"] for c in both), "backlog": sum(c["backlog"] for c in both),
                             "share": round(sA, 3)}
            news = [{k2: x[k2] for k2 in ("kind", "headline", "body", "confidence", "tags")} for x in gA.S["news"] if x["week"] == w]
            for k, g in (("A", gA), ("B", gB)):
                for e in g.events:
                    if e["week"] == w and e["kind"] != "competitor":
                        news.append({"kind": e["kind"], "headline": f"{COMPANIES[k]['short']}: {e['headline']}", "body": e["body"],
                                     "confidence": e["confidence"], "tags": dict(e["tags"], company=k)})
            frames.append({"w": w, "review": fa["review"], "date": fa["date"], "cash": fa["cash"], "revenue": fa["revenue"],
                           "ebit": fa["ebit"], "service": fa["service"], "lost": fa["lost"], "headcount": fa["headcount"],
                           "rival": {"cash": fb["cash"], "revenue": fb["revenue"], "ebit": fb["ebit"], "service": fb["service"],
                                     "headcount": fb["headcount"]},
                           "prices": fa["prices"], "sites": st, "customers": cust, "flows": flows, "news": news,
                           "actions": [f"{COMPANIES['A']['short']}: {a}" for a in fa["actions"]] + [f"{COMPANIES['B']['short']}: {a}" for a in fb["actions"]]})
        sc = self.score()
        return {"meta": meta, "frames": frames, "score": sc, "quarters": self.quarters()}

    def quarters(self):
        """For the replay: how each company did in every quarter (between two reviews): money, deliveries,
        and per product what it forecast against the orders that came, and what its lines could and did make."""
        gA = self.g["A"]
        n = min(len(gA.frames), len(self.g["B"].frames))
        starts = [i for i in range(n) if i == 0 or gA.frames[i]["review"]]
        value = {w: (a, b) for w, a, b in self.value_hist}
        value[n] = (gA.score()["score_cr"], self.g["B"].score()["score_cr"])
        out = {}
        for i, (k, g) in enumerate(self.g.items()):
            forecast = {(w, p): [round(lo, 1), round(mid, 1), round(hi, 1)] for w, p, lo, mid, hi in g.m["forecasts"]}
            rows = []
            for a, b in zip(starts, starts[1:] + [n]):
                if b <= a:
                    continue
                kpi, dl, fr, wk = g.kpi_hist[a:b], g.m["delivery"][a:b], g.frames[a:b], b - a
                total, late_value = sum(x[2] for x in dl), sum(x[3] for x in dl)
                products = {}
                for p in g.W["products"]:
                    lines = [l for f in fr for s in f["sites"].values() for l in s["lines"] if l["product"] == p]
                    row = {"demand": round(sum(g.m["demand_units"][p][a:b]) / wk, 1), "capacity": round(sum(l["cap"] for l in lines) / wk, 1),
                           "made": round(sum(l["out"] for l in lines) / wk, 1), "forecast": forecast.get((a, p))}
                    if row["demand"] or row["capacity"] or row["forecast"]:
                        products[p] = row
                rows.append({"from": a, "to": b, "revenue": sum(x["revenue"] for x in kpi), "ebit": sum(x["ebit"] for x in kpi),
                             "lost": sum(x["lost_sales"] for x in kpi), "orders": sum(x[0] for x in dl), "late": sum(x[1] for x in dl),
                             "late_value": late_value, "on_time": round(1 - late_value / total, 4) if total else None,
                             "value_start": value.get(a, (None, None))[i], "value_end": value.get(b, (None, None))[i],
                             "products": products})
            out[k] = rows
        return out


def run_duel(agentA, agentB, seed=0, round=1, weeks=None, offset=None, world=None, budget=None, vary=True):
    d = Duel(seed=seed, round=round, weeks=weeks, offset=offset, world=world, budget=budget, vary=vary)
    d.play(agentA, agentB)
    return d


def _play_one(job):
    """One duel, run in a worker process. job = (agent_a, agent_b, seed, round, weeks, offset_spec[, budget])."""
    import time
    from .scoring import load_agent, review_offset
    x, y, seed, rnd, weeks, off = job[:6]
    budget = job[6] if len(job) > 6 else None
    t0 = time.time()
    try:
        d = run_duel(load_agent(x), load_agent(y), seed=seed, round=rnd, weeks=weeks, offset=review_offset(off, seed), budget=budget)
        sc = d.score()
        return {"a": x, "b": y, "seed": seed, "score_a": sc["A"]["score_cr"], "score_b": sc["B"]["score_cr"],
                "winner": sc["winner"], "gap_cr": sc["gap_cr"], "share_a": sc["final_market_share_A"],
                "bankrupt_a": sc["A"]["bankrupt_week"], "bankrupt_b": sc["B"]["bankrupt_week"], "forfeit": sc.get("forfeit"),
                "seconds": builtins.round(time.time() - t0, 1), "error": None}
    except Exception as e:   # e.g. an agent file that does not load
        return {"a": x, "b": y, "seed": seed, "error": repr(e), "seconds": builtins.round(time.time() - t0, 1)}


def tournament_jobs(specs, seeds, round=1, weeks=None, offset=None, budget=None):
    """Every pair of agents, every seed, both sides: n(n-1)/2 pairings x seeds x 2 games."""
    jobs = []
    for i, a in enumerate(specs):
        for b in specs[i + 1:]:
            for seed in seeds:
                jobs.append((a, b, seed, round, weeks, offset, budget))   # a plays CRS
                jobs.append((b, a, seed, round, weeks, offset, budget))   # and then SSI
    return jobs


def standings(results, specs):
    """Points table and head-to-head matrix from game results. 3 points a win, 1 a draw."""
    table = {s: {"played": 0, "won": 0, "drawn": 0, "lost": 0, "points": 0, "gap_cr": 0.0, "share": 0.0, "insolvent": 0} for s in specs}
    matrix = {s: {o: 0 for o in specs if o != s} for s in specs}
    for r in results:
        if r.get("error") or r["a"] not in table or r["b"] not in table:
            continue
        for side, me, other in (("A", r["a"], r["b"]), ("B", r["b"], r["a"])):
            row = table[me]
            row["played"] += 1
            row["gap_cr"] += r["gap_cr"] if side == "A" else -r["gap_cr"]
            row["share"] += r["share_a"] if side == "A" else 1 - r["share_a"]
            row["insolvent"] += 1 if (r["bankrupt_a"] if side == "A" else r["bankrupt_b"]) is not None else 0
            pts = 1 if r["winner"] is None else 3 if r["winner"] == side else 0
            row["points"] += pts
            matrix[me][other] += pts
            row["won" if pts == 3 else "drawn" if pts == 1 else "lost"] += 1
    for row in table.values():
        if row["played"]:
            row["gap_cr"] = builtins.round(row["gap_cr"] / row["played"], 1)
            row["share"] = builtins.round(row["share"] / row["played"], 3)
    order = sorted(table, key=lambda s: (-table[s]["points"], -table[s]["gap_cr"]))
    return {s: dict(table[s], rank=i + 1) for i, s in enumerate(order)}, {s: matrix[s] for s in order}


def tournament(specs, seeds, round=1, weeks=None, offset=None, verbose=True, workers=1, results_path=None, budget=None):
    """Full round robin: every agent plays every other agent on every seed, once from each side.

    workers > 1 runs games in parallel processes. With results_path, every finished game is
    appended to that JSON-lines file and a rerun skips the games already there, so a long
    tournament can be stopped and resumed. budget: thinking seconds per agent per game (over it = forfeit).
    """
    import json
    import os
    import time
    jobs = tournament_jobs(specs, seeds, round, weeks, offset, budget)
    results = []
    if results_path and os.path.exists(results_path):
        with open(results_path, encoding="utf-8") as f:
            results = [json.loads(line) for line in f if line.strip()]
    done = {(r["a"], r["b"], r["seed"]) for r in results if not r.get("error")}
    results = [r for r in results if not r.get("error")]
    todo = [j for j in jobs if (j[0], j[1], j[2]) not in done]
    n = len(specs)
    if verbose:
        print(f"{n} agents: {n * (n - 1) // 2} pairings x {len(seeds)} seeds x 2 sides = {len(jobs)} games; "
              f"{len(jobs) - len(todo)} already played, {len(todo)} to play on {max(1, workers)} worker(s)")
    out = open(results_path, "a", encoding="utf-8") if results_path else None
    t0, finished = time.time(), 0

    def record(r):
        nonlocal finished
        finished += 1
        results.append(r)
        if out:
            out.write(json.dumps(r) + "\n")
            out.flush()
        if verbose:
            eta = (time.time() - t0) / finished * (len(todo) - finished)
            msg = (f"ERROR {r['error']}" if r.get("error") else
                   f"{r['score_a']:.0f} - {r['score_b']:.0f} cr, share {r['share_a']:.0%}")
            seed = r["seed"] if abs(r["seed"]) < 10 ** 12 else "(hidden) .." + str(r["seed"])[-4:]
            print(f"[{finished}/{len(todo)}] seed {seed}: {r['a']} (CRS) vs {r['b']} (SSI): {msg}  | eta {eta / 60:.0f} min")

    try:
        if workers and workers > 1:
            from concurrent.futures import ProcessPoolExecutor, as_completed
            with ProcessPoolExecutor(max_workers=workers) as pool:
                for fut in as_completed([pool.submit(_play_one, j) for j in todo]):
                    record(fut.result())
        else:
            for j in todo:
                record(_play_one(j))
    finally:
        if out:
            out.close()
    table, matrix = standings(results, specs)
    errors = [r for r in results if r.get("error")]
    return {"table": table, "matrix": matrix, "games": len([r for r in results if not r.get("error")]), "errors": errors}
