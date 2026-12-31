"""LineShift simulation engine.

The world moves in weeks, but the agent plans once a quarter (every 13 weeks, `decision_weeks`
in the world file). At each quarterly review the agent sees the state of the company plus a
report of the quarter just ended, and returns a plan for the next quarter. Between reviews the
plan runs on its own: the shop floor follows the production rules, the purchasing rules reorder
materials, and nothing reacts to resignations, breakdowns or news until the next review.

One call to Game.step(actions) is one week (actions only in review weeks). Each week:
  1. in a review week, the agent has seen the quarterly report and returned its plan;
  2. the plan is validated and applied (purchases, hiring, projects, standing rules, ...);
  3. arrivals, project completions and mandates are processed;
  4. customers place orders, plants produce, orders are shipped;
  5. service levels, churn, attrition and costs are updated;
  6. a replay frame is recorded.

All money is in rupees. The engine only uses the standard library.
"""
import copy
import json
import math
import random

from .scenario import generate
from .seeds import stream
from .world import distance_table, load_world, road_km, week_date

CR = 1e7  # one crore
_ATOMS = (str, int, float, bool, type(None))


def _copy(x):
    """Deep copy of plain JSON-like data (much faster than copy.deepcopy); anything else falls back to it."""
    t = type(x)
    if t is dict:
        return {k: _copy(v) for k, v in x.items()}
    if t is list:
        return [_copy(v) for v in x]
    if t in _ATOMS:
        return x
    if t is tuple:
        return tuple(_copy(v) for v in x)
    return copy.deepcopy(x)


def _quantity(x):
    """A number from a decision. 'nan', 'inf' and absurdly large values are numbers to Python but not quantities:
    they would reach the cash account and stop the game, so they are refused like text would be."""
    x = float(x)
    if not abs(x) <= 1e12:      # also false for nan
        raise ValueError(f"{x} is not a usable quantity")
    return x


def too_deep(x, limit=20):
    """Is this decision nested deeper than any real one (about 4 levels)? Hundreds of brackets inside each other
    can stop Python itself, so such a decision is never looked at further. Does not recurse."""
    level = [x]
    for _ in range(limit):
        level = [v for y in level if isinstance(y, (dict, list, tuple)) for v in (y.values() if isinstance(y, dict) else y)]
        if not level:
            return False
    return True


class Game:
    def __init__(self, seed=0, round=1, weeks=None, world=None, scenario=None, cadence=None, offset=None):
        self.W = world or load_world()
        weeks = weeks or self.W.get("horizon_weeks", 1040)
        self.cadence = int(cadence or self.W.get("decision_weeks", 13))
        # review calendar: the first plan at week 0, then every `cadence` weeks counted from `offset`
        # (offset 6 = quarters that end about 45 days later than the standard calendar)
        self.offset = int(self.W.get("review_offset_weeks", 0) if offset is None else offset) % self.cadence
        self.S = scenario or generate(seed, self.W, round_no=round, weeks=weeks)
        self.weeks = self.S["weeks"]
        self.week = 0
        self.rng = stream(self.S["seed"], 7919, 17)
        self.dist = distance_table(self.W)
        self.port_dist = {s: v["port_km"] for s, v in self.W["sites"].items()}
        self.frames = []
        self.events = []        # engine-generated news, merged with scenario news
        self.warnings = []
        self.bad_decisions = 0      # decisions with a part that was not in the documented form (see apply_actions)
        self.rejected = []          # what was ignored from the last decision, shown to the agent at the next review
        self.bad_log = []           # (week, what was ignored) over the whole game
        self.done = False
        self.bankrupt_week = None
        # caches: the scenario never changes during a game, so its lookups are indexed once
        self._dis_cache = (None, frozenset())      # (week, sites stopped by a disruption that week)
        self._bd_cache = (None, [])                # (week, breakdowns active that week)
        self._svc_cache = {}                       # id(customer) -> (deliveries list, week, length, on-time rate)
        self._news_by_week = {}
        for n in self.S["news"]:
            self._news_by_week.setdefault(n["week"], []).append(n)
        self._init_state()

    # ------------------------------------------------------------------ state
    def _init_state(self):
        W = self.W
        self.cash = float(W["start_cash"])
        self.week_pl = {}
        self.pending_capex = []  # [label, amount still to pay on completion]
        self.assets = []        # [cost, start_week, label] straight-line depreciation
        self.sites = {}
        self.lines = []
        self._line_seq = {}
        for sid, s in W["sites"].items():
            self.sites[sid] = {
                "open": s["existing"], "opening_week": None,
                "cohorts": [],            # [hire_week, count]
                "notice": [],             # [leave_week, count]
                "pending": [],            # [arrive_week, count, hire_week]
                "overtime": 0.0, "premium": 0.0,
                "rm": {c: 0.0 for c in W["commodities"]},
                "rm_cost": {c: W["commodities"][c]["base_price"] for c in W["commodities"]},
                "fg": {p: 0.0 for p in W["products"]},
                "fg_cost": {p: self._std_cost(p, sid) for p in W["products"]},
                "plan": {},               # product -> production rule (see _target); missing = run at capacity
            }
            if s["existing"] and s["book_value"]:
                self.assets.append([s["book_value"], -260, f"site {sid}"])
        for ln in W["initial_lines"]:
            line = self._new_line(ln["site"], ln["product"], status="running", ready_week=-100)
            self.assets.append([W["products"][ln["product"]]["line"]["cost"] * 0.5, -260, line["id"]])
        # workforce = crews + 5%, experienced; materials = lead time + 4 weeks of use; finished goods = 1 week of demand
        for sid, site in self.sites.items():
            crew = sum(W["products"][l["product"]]["line"]["crew"] for l in self.lines if l["site"] == sid)
            if crew:
                site["cohorts"].append([-104, int(math.ceil(crew * 1.05))])
        base_demand = {p: 0.0 for p in W["products"]}
        for c in W["customers"].values():
            for p, q in c["demand"].items():
                base_demand[p] += q
        for sid, site in self.sites.items():
            for l in [l for l in self.lines if l["site"] == sid]:
                p = l["product"]
                rate = W["products"][p]["line"]["rate"]
                share = rate / max(1e-9, self._total_rate(p))
                site["fg"][p] += base_demand[p] * share
                for c, q in W["products"][p]["bom"].items():
                    site["rm"][c] += q * base_demand[p] * share * (W["commodities"][c]["lead_weeks"] + 4)
        self.customers = {}
        for cid, c in W["customers"].items():
            self.customers[cid] = self._new_customer(cid, c, self.S["demand"][cid], 1.0)
        self.rfqs = {r["id"]: dict(r, status="pending") for r in self.S["rfqs"]}
        self.pos = []           # purchase orders in transit
        self._hit_weeks = {}    # (site, product) -> weeks a breakdown actually stopped a line
        self.priority = []      # customer ids served first when stock is short
        self.share = None       # head-to-head only: customer id -> this company's demand multiplier
        self.market_scale = 1.0 # head-to-head only: a customer's total demand relative to the solo series
        self.scheduled = []     # purchase orders the plan placed for a later week of the quarter
        self.reorder = []       # standing reorder rules, run every week by the purchasing system
        self.projects = []
        self.mandates = {m["id"]: dict(m, status="announced") for m in self.S["mandates"]}
        self.kpi_hist = []      # per-week summaries for agents
        self.last = {}
        # raw material for the skill profile (see skills())
        self.m = {"demand_units": {p: [0.0] * self.weeks for p in W["products"]}, "demand_value": 0.0,
                  "rated_units": {p: 0.0 for p in W["products"]}, "made_units": {p: 0.0 for p in W["products"]},
                  "staff_short_value": 0.0, "material_short_value": 0.0, "lost_value": 0.0, "churned_value": 0.0,
                  "purchases": [], "forecasts": [], "quits": 0, "headcount_weeks": 0, "crew_weeks": 0,
                  "disruption_service": [],
                  "delivery": []}     # per week: (orders settled, of them late, their value, value of the late ones)
        self.ledger = {k: 0.0 for k in ("revenue", "material", "labour", "fixed", "logistics", "holding",
                                        "penalties", "depreciation", "one_off", "interest")}

    def _new_customer(self, cid, c, demand, price_factor, start_week=0):
        return {"id": cid, "name": c["name"], "segment": c["segment"], "lat": c["lat"], "lon": c["lon"],
                "demand": demand, "price_factor": price_factor, "active": True, "start_week": start_week,
                "orders": [], "resolved": [], "strikes": 0, "history": {p: [] for p in demand}}

    def _new_line(self, site, product, status, ready_week, ramp_weeks=None):
        n = self._line_seq.get((site, product), 0) + 1
        self._line_seq[(site, product)] = n
        cfg = self.W["products"][product]["line"]
        line = {"id": f"{site}-{product}-{n}", "site": site, "product": product, "status": status,
                "ready_week": ready_week, "ramp_weeks": ramp_weeks or cfg["ramp_weeks"], "stop_week": None,
                "last_output": 0.0, "last_capacity": 0.0}
        self.lines.append(line)
        return line

    def _total_rate(self, product):
        return sum(self.W["products"][product]["line"]["rate"] for l in self.lines if l["product"] == product)

    def _std_cost(self, p, sid):
        cfg = self.W["products"][p]
        return cfg["other_cost"] + sum(q * self._landed(c, sid, 0) for c, q in cfg["bom"].items())

    def _landed(self, c, sid, week):
        cfg = self.W["commodities"][c]
        w = min(week, self.weeks - 1)
        base = self.S["price"][c][w] * (1 + self.S["duty"][c][w])
        return base + cfg["freight_per_unit_100km"] * self.port_dist[sid] / 100

    def wage(self, sid, week=None):
        w = min(self.week if week is None else week, self.weeks - 1)
        return self.W["sites"][sid]["wage_weekly"] * self.S["wage_index"][sid][w]

    def price(self, p, cust=None):
        esc = (1 + self.W.get("price_escalation_annual", 0.03)) ** (self.week // 52)  # contractual escalation each April
        pf = cust["price_factor"] if cust else 1.0
        return self.W["products"][p]["price"] * esc * pf

    # ------------------------------------------------------------ workforce
    def _productivity(self, tenure):
        wf = self.W["workforce"]
        if tenure >= wf["training_weeks"]:
            return 1.0
        s = wf["trainee_start_productivity"]
        return s + (1 - s) * max(0, tenure) / wf["training_weeks"]

    def headcount(self, sid):
        return sum(c for _, c in self.sites[sid]["cohorts"])

    def effective_workers(self, sid):
        return sum(c * self._productivity(self.week - h) for h, c in self.sites[sid]["cohorts"])

    def _remove_workers(self, sid, n, oldest_first=True):
        cohorts = sorted(self.sites[sid]["cohorts"], key=lambda x: x[0], reverse=not oldest_first)
        left = n
        for c in cohorts:
            take = min(c[1], left)
            c[1] -= take
            left -= take
            if left <= 0:
                break
        self.sites[sid]["cohorts"] = [c for c in self.sites[sid]["cohorts"] if c[1] > 0]
        return n - left

    # ----------------------------------------------------------- capacity
    def line_factor(self, line, week=None):
        w = self.week if week is None else week
        if line["status"] == "closed":
            return 0.0
        if line["stop_week"] is not None and w > line["stop_week"]:
            return 0.0
        if w < line["ready_week"]:
            return 0.0
        if self.broken(line, w):
            return 0.0
        t = w - line["ready_week"]
        if t >= line["ramp_weeks"]:
            return 1.0
        return 0.3 + 0.7 * t / line["ramp_weeks"]

    def _breakdowns_at(self, w):
        if self._bd_cache[0] != w:
            self._bd_cache = (w, [b for b in self.S.get("breakdowns", []) if b["start"] <= w < b["end"]])
        return self._bd_cache[1]

    def broken(self, line, week=None):
        w = self.week if week is None else week
        if line["status"] == "closed" or w < line["ready_week"]:
            return False
        for b in self._breakdowns_at(w):
            if b.get("line") == line["id"] or (not b.get("line") and b["site"] == line["site"] and b["product"] == line["product"]):
                return True
        return False

    def inflation(self, week=None):
        """Cost index for fixed costs and investment: compounding yearly inflation."""
        w = self.week if week is None else week
        return (1 + self.W.get("cost_inflation_annual", 0.0)) ** (w / 52)

    def line_overhead(self, line):
        """Weekly running cost of an installed line (energy, maintenance, indirect staff), used or not."""
        if line["status"] == "closed" or self.week < line["ready_week"]:
            return 0.0
        return (self.W["products"][line["product"]]["line"]["cost"] * self.W["projects"].get("line_overhead_weekly_share", 0.0)
                * self.inflation())

    def required_crew(self, sid):
        return sum(self.W["products"][l["product"]]["line"]["crew"] for l in self.lines
                   if l["site"] == sid and (self.line_factor(l) > 0 or self.broken(l)))

    def is_review(self, w=None):
        w = self.week if w is None else w
        return w == 0 or (w >= self.offset and (w - self.offset) % self.cadence == 0)

    def prev_review(self, w=None):
        """The review before week w (-1 if none)."""
        w = self.week if w is None else w
        for k in range(w - 1, -1, -1):
            if self.is_review(k):
                return k
        return -1

    def next_review(self, w=None):
        w = self.week if w is None else w
        k = w + 1
        while not self.is_review(k):
            k += 1
        return k

    def _disruption_report(self):
        """Plant stoppages and line breakdowns that began since the last review or are still going on.

        Agents learn about floods, landslides, bans and breakdowns only here, at the review after
        they start; the only advance warning is a rumour in the news feed (see scenario.RUMOUR).
        """
        w, lo, out = self.week, self.prev_review(), []
        for d in self.S["disruptions"]:
            if d["start"] <= w and (d["start"] > lo or d["end"] > w):
                out.append({"site": d["site"], "line": None, "kind": d.get("kind", "plant stopped"), "start_week": d["start"],
                            "ended_week": d["end"] if d["end"] <= w else None, "expected_end_week": d["end"]})
        for b in self.S.get("breakdowns", []):
            if b["start"] <= w and (b["start"] > lo or b["end"] > w) and b["start"] in self._hit_weeks.get((b["site"], b["product"]), ()):
                out.append({"site": b["site"], "product": b["product"], "kind": "equipment failure", "start_week": b["start"],
                            "ended_week": b["end"] if b["end"] <= w else None, "expected_end_week": b["end"]})
        return out

    def disrupted(self, sid):
        w = self.week
        if self._dis_cache[0] != w:
            self._dis_cache = (w, frozenset(d["site"] for d in self.S["disruptions"] if d["start"] <= w < d["end"]))
        return sid in self._dis_cache[1]

    def site_capacity(self, sid):
        """Units per product this week, after staffing, overtime, ramp-up and disruption."""
        site = self.sites[sid]
        out = {}
        if not site["open"] or self.disrupted(sid):
            return out, 0.0
        req = self.required_crew(sid)
        # overtime lets a fully staffed site run above rated output, and covers for missing staff
        ot = site["overtime"]
        staff = 1.0 + ot if req == 0 else min(1.0 + ot, self.effective_workers(sid) * (1 + ot) / req)
        for l in self.lines:
            if l["site"] != sid:
                continue
            f = self.line_factor(l)
            if f > 0:
                out[l["product"]] = out.get(l["product"], 0) + self.W["products"][l["product"]]["line"]["rate"] * f * staff
        return out, staff

    # ------------------------------------------------------------ observe
    def observe(self):
        w = self.week
        W = self.W
        lo = self.prev_review()    # everything that happened since the last review
        wi = min(w, self.weeks - 1)   # after the last week, market data stays at the final week
        news = ([n for wk in range(lo + 1, w + 1) for n in self._news_by_week.get(wk, ())]
                + [n for n in self.events if lo < n["week"] <= w])
        news.sort(key=lambda n: n["week"])
        sites = {}
        for sid, s in self.sites.items():
            cap, staff = self.site_capacity(sid)
            sites[sid] = {
                "open": s["open"], "opening_week": s["opening_week"], "disrupted": self.disrupted(sid),
                "headcount": self.headcount(sid), "effective_workers": round(self.effective_workers(sid), 1),
                "in_notice": sum(c for _, c in s["notice"]), "pending_hires": sum(c for _, c, _ in s["pending"]),
                "required_crew": self.required_crew(sid), "staffing": round(staff, 3),
                "wage_weekly": round(self.wage(sid)), "overtime": s["overtime"], "wage_premium": s["premium"],
                "lines_used": len([l for l in self.lines if l["site"] == sid and l["status"] != "closed"]),
                "max_lines": W["sites"][sid]["max_lines"],
                "rm": {c: round(q, 1) for c, q in s["rm"].items()},
                "rm_on_order": {c: round(sum(p["qty"] for p in self.pos if p["site"] == sid and p["commodity"] == c), 1)
                                for c in W["commodities"]},
                "fg": {p: round(q, 1) for p, q in s["fg"].items() if q > 0.05},
                "capacity": {p: round(q, 1) for p, q in cap.items()},
                "landed_cost": {c: round(self._landed(c, sid, w), 2) for c in W["commodities"]},
            }
        customers = {}
        for cid, c in self.customers.items():
            customers[cid] = {
                "name": c["name"], "segment": c["segment"], "active": c["active"],
                "demand_history": {p: h[-26:] for p, h in c["history"].items()},
                "backlog": self._backlog(c), "service_8w": round(self._service(c), 3),
                "strikes": c["strikes"], "price_factor": c["price_factor"],
            }
        return {
            "week": w, "weeks_total": self.weeks, "quarter": sum(1 for k in range(w + 1) if self.is_review(k)), "date": str(week_date(W, w)),
            "cash": round(self.cash), "credit_limit": W["credit_limit"],
            "commodity_price": {c: self.S["price"][c][wi] for c in W["commodities"]},
            "commodity_history": {c: self.S["price"][c][max(0, wi - 26):wi + 1] for c in W["commodities"]},
            "import_duty": {c: self.S["duty"][c][wi] for c in W["commodities"]},
            "lead_weeks": {c: self.S["lead"][c][wi] for c in W["commodities"]},
            "product_price": {p: round(self.price(p)) for p in W["products"]},
            "sites": sites,
            "lines": [{"id": l["id"], "site": l["site"], "product": l["product"], "status": self._line_status(l),
                       "ready_week": l["ready_week"], "stop_week": l["stop_week"],
                       "capacity_factor": round(self.line_factor(l), 3), "last_output": round(l["last_output"], 1)}
                      for l in self.lines if l["status"] != "closed"],
            "customers": customers,
            "rfqs": [{k: v for k, v in r.items() if k != "demand"} for r in self.rfqs.values()
                     if r["status"] == "pending" and r["offered_week"] <= w <= r["deadline_week"]],
            "projects": [dict(p) for p in self.projects if p["status"] == "active"],
            "mandates": [dict(m) for m in self.mandates.values() if m["announced_week"] <= w],
            "news": _copy(news),
            "disruptions": self._disruption_report(),
            "last_week": _copy(self.last),
            "history": _copy(self.kpi_hist[-52:]),
            "decision_weeks": self.cadence, "next_review_week": self.next_review(), "review_offset": self.offset,
            "reorder_rules": _copy(self.reorder), "scheduled_purchases": _copy(self.scheduled),
            # parts of your last decision that were ignored because they were not in the documented form, and how
            # many of your decisions so far had such a part (in a duel, BAD_DECISION_LIMIT of them forfeit the game)
            "rejected": list(self.rejected), "bad_decisions": self.bad_decisions,
        }

    def _line_status(self, l):
        w = self.week
        if l["status"] == "closed":
            return "closed"
        if l["stop_week"] is not None:
            return "moving_out"
        if w < l["ready_week"]:
            return "building"
        if self.broken(l):
            return "breakdown"
        if w - l["ready_week"] < l["ramp_weeks"]:
            return "ramping"
        return "running"

    def _backlog(self, c):
        out = {}
        for o in c["orders"]:
            out[o["product"]] = out.get(o["product"], 0) + o["qty"]
        return {p: round(q, 1) for p, q in out.items()}

    def _service(self, c):
        # deliveries are only ever appended (or the list replaced), so (list, week, length) identifies the answer
        lst = c["resolved"]
        hit = self._svc_cache.get(id(c))
        if hit is not None and hit[0] is lst and hit[1] == self.week and hit[2] == len(lst):
            return hit[3]
        recent = [r for r in lst if r[0] > self.week - self.W["service"]["window_weeks"]]
        tot = sum(r[1] for r in recent)
        v = 1.0 if tot <= 0 else sum(r[1] for r in recent if r[2]) / tot
        self._svc_cache[id(c)] = (lst, self.week, len(lst), v)
        return v

    # -------------------------------------------------------------- actions
    def _warn(self, msg):
        self.warnings.append({"week": self.week, "msg": msg})

    def _pay(self, amount, bucket):
        self.cash -= amount
        self.week_pl[bucket] = self.week_pl.get(bucket, 0) + amount

    # the parts of a decision, in the order they are applied
    ACTION_PARTS = ("forecast", "produce", "purchase", "reorder", "overtime", "wage_premium", "hire", "transfer",
                    "projects", "priority", "rfq")

    def apply_actions(self, a):
        """Validate and apply one week of actions. Anything invalid is skipped with a warning. A part of the decision
        that is not in the documented form at all (text where a number belongs, a list where a dict belongs, ...)
        is ignored from the point of the fault, and the decision counts as a bad one (see Duel: too many forfeit)."""
        self.week_actions = []
        if a is None:               # no decision this week (between reviews)
            return
        self.rejected = bad = []
        try:
            a = json.loads(json.dumps(a))       # detach from agent objects
        except (TypeError, ValueError) as e:
            bad.append(f"the decision is not plain JSON data ({e})")
            a = {}
        if not isinstance(a, dict):
            bad.append(f"the decision is a {type(a).__name__}, not a JSON object")
            a = {}
        for part in self.ACTION_PARTS:
            if part in a:
                try:
                    self._apply_part({part: a[part]})
                except Exception as e:      # noqa: BLE001 -- whatever the shape, it must not stop the game
                    bad.append(f"'{part}' ignored: not in the form GAME.md describes ({type(e).__name__}: {e})"[:240])
        for msg in bad:
            self._warn(msg)
        if bad:
            self.bad_decisions += 1
            self.bad_log += [(self.week, m) for m in bad]

    def _apply_part(self, a):
        """One part of a decision ({part: value}); raises when the value is not in the documented form."""
        W, w = self.W, self.week
        # optional forecast of this company's orders, units per week averaged over the coming quarter,
        # per product, as a range: {"p10": low, "p50": expected, "p90": high}. A plain number is read as
        # a point forecast (p10 = p50 = p90), which the quantile loss treats as full confidence.
        for p, v in (a.get("forecast") or {}).items():
            try:
                if p not in W["products"] or v is None:
                    continue
                if isinstance(v, dict):
                    q = (float(v.get("p10", v["p50"])), float(v["p50"]), float(v.get("p90", v["p50"])))
                else:
                    q = (float(v),) * 3
                q = tuple(_quantity(x) for x in q)
                if min(q) < 0 or not q[0] <= q[1] <= q[2]:
                    raise ValueError("need 0 <= p10 <= p50 <= p90")
                self.m["forecasts"].append((w, p) + q)
            except (TypeError, ValueError, KeyError):
                self._warn(f"bad forecast {p}={v}")
        # production rules (persist until changed): number = fixed weekly target, list = week-by-week
        # targets for the quarter, {"stock_target": u, "cap": u} = make to order plus a finished-stock buffer
        for sid, plan in (a.get("produce") or {}).items():
            if sid in self.sites and isinstance(plan, dict):
                for p, q in plan.items():
                    if p not in W["products"]:
                        continue
                    try:
                        if q is None:
                            spec = None
                        elif isinstance(q, (list, tuple)):
                            spec = {"list": [max(0.0, float(x)) for x in q] or [0.0], "start": w}
                        elif isinstance(q, dict):
                            spec = {"stock_target": max(0.0, float(q.get("stock_target", 0) or 0)),
                                    "cap": None if q.get("cap") is None else max(0.0, float(q["cap"]))}
                        else:
                            spec = max(0.0, float(q))
                        self.sites[sid]["plan"][p] = spec
                    except (TypeError, ValueError):
                        self._warn(f"bad production rule {sid} {p}={q}")
        # purchases
        for po in a.get("purchase") or []:
            sid, c, qty = po.get("site"), po.get("commodity"), _quantity(po.get("qty", 0) or 0)
            if sid not in self.sites or c not in W["commodities"] or qty <= 0:
                self._warn(f"bad purchase {po}")
                continue
            if not self.sites[sid]["open"] and self.sites[sid]["opening_week"] is None:
                self._warn(f"purchase for closed site {sid}")
                continue
            off = int(po.get("week", 0) or 0)
            if 0 < off < self.cadence:
                self.scheduled.append({"week": w + off, "site": sid, "commodity": c, "qty": qty})
                self.week_actions.append(f"schedule {qty:,.0f} {c} for {sid} in week {w + off}")
            else:
                self._place_po(sid, c, qty)
        # standing reorder rules replace the previous set when the key is present
        if "reorder" in a:
            rules = []
            for r in a.get("reorder") or []:
                try:
                    sid, c, lo, hi = r.get("site"), r.get("commodity"), _quantity(r.get("below")), _quantity(r.get("up_to"))
                except (TypeError, ValueError, AttributeError):
                    self._warn(f"bad reorder rule {r}")
                    continue
                if sid not in self.sites or c not in W["commodities"] or lo < 0 or hi <= lo:
                    self._warn(f"bad reorder rule {r}")
                    continue
                rules.append({"site": sid, "commodity": c, "below": lo, "up_to": hi})
            self.reorder = rules
        wf = W["workforce"]
        # overtime and wage premium
        for sid, v in (a.get("overtime") or {}).items():
            if sid in self.sites:
                self.sites[sid]["overtime"] = min(wf["max_overtime"], max(0.0, float(v)))
        for sid, v in (a.get("wage_premium") or {}).items():
            if sid in self.sites:
                self.sites[sid]["premium"] = min(wf["max_wage_premium"], max(0.0, float(v)))
        # hiring: limited by the local labour pool per arrival week
        for sid, n in (a.get("hire") or {}).items():
            n = int(n or 0)
            if sid not in self.sites or n <= 0:
                continue
            s = self.sites[sid]
            if not s["open"] and s["opening_week"] is None:
                self._warn(f"hire at unopened site {sid}")
                continue
            pool = W["sites"][sid]["hire_pool_weekly"]
            wk = max(w + wf["hire_lead_weeks"], (s["opening_week"] or 0) - 2)
            left = n
            while left > 0 and wk < self.weeks + 10:
                booked = sum(c for aw, c, _ in s["pending"] if aw == wk)
                lab = self.S["labour"][sid][min(wk, self.weeks - 1)]
                room = max(0, int(pool / max(1.0, lab ** 0.5)) - booked)  # tight markets fill slower
                take = min(room, left)
                if take:
                    s["pending"].append([wk, take, wk])
                    left -= take
                wk += 1
            booked_n = n - left
            self._pay(booked_n * wf["recruit_cost"], "one_off")
            if booked_n:
                self.week_actions.append(f"hire {booked_n} at {sid}")
        # headcount only falls through natural attrition and transfers; there is no action to cut staff
        # transfers between sites (experienced staff, partial acceptance)
        for t in a.get("transfer") or []:
            src, dst, n = t.get("from"), t.get("to"), int(t.get("n", 0) or 0)
            if src not in self.sites or dst not in self.sites or src == dst or n <= 0:
                self._warn(f"bad transfer {t}")
                continue
            n = min(n, self.headcount(src))
            accepted = sum(1 for _ in range(n) if self.rng.random() < wf["transfer_accept_rate"])
            moved = self._remove_workers(src, accepted, oldest_first=True)
            if moved:
                arrive = max(w + wf["transfer_weeks"], (self.sites[dst]["opening_week"] or 0))
                self.sites[dst]["pending"].append([arrive, moved, w - 104])
                self._pay(moved * wf["transfer_cost"], "one_off")
                self.week_actions.append(f"transfer {moved} {src}->{dst}")
        # projects
        for pr in a.get("projects") or []:
            self._start_project(pr)
        # customer priority when stock is short (kept until changed); unknown ids are ignored
        if "priority" in a:
            self.priority = [c for c in (a.get("priority") or []) if isinstance(c, str)]
        # RFQ answers
        for rid, ans in (a.get("rfq") or {}).items():
            r = self.rfqs.get(rid)
            if not r or r["status"] != "pending" or not (r["offered_week"] <= w <= r["deadline_week"]):
                continue
            if str(ans).lower() in ("accept", "yes", "true", "1"):
                r["status"] = "accepted"
                cid = r["prospect"]
                if r.get("winback"):   # a former customer returns on the new contract terms
                    c = self.customers[cid]
                    c.update(active=True, strikes=0, resolved=[], orders=[], price_factor=r["price_factor"], start_week=r["start_week"])
                else:
                    pr = self.W["prospects"][r["prospect"]]
                    self.customers[cid] = self._new_customer(cid, pr, r["demand"], r["price_factor"], r["start_week"])
                self.events.append(_ev(w, "rfq", f"Contract won: {r['name']} (supply from week {r['start_week']})", customer=cid))
                self.week_actions.append(f"accept {rid}")
            elif str(ans).lower() in ("decline", "no", "false", "0"):
                r["status"] = "declined"

    def _place_po(self, sid, c, qty, auto=False):
        w = self.week
        if not self.sites[sid]["open"] and self.sites[sid]["opening_week"] is None:
            return
        unit = self._landed(c, sid, w)
        self._pay(qty * unit, "purchases")
        self.m["purchases"].append((w, sid, c, qty, unit))
        self.pos.append({"site": sid, "commodity": c, "qty": qty, "unit_cost": unit,
                         "arrive_week": w + self.S["lead"][c][min(w, self.weeks - 1)]})
        self.week_actions.append(f"{'auto-reorder' if auto else 'buy'} {qty:,.0f} {c} for {sid}")

    def _run_purchasing(self):
        """Scheduled orders that fall due, then the standing reorder rules (inventory position = stock + on order)."""
        w = self.week
        for po in [x for x in self.scheduled if x["week"] <= w]:
            self._place_po(po["site"], po["commodity"], po["qty"])
        self.scheduled = [x for x in self.scheduled if x["week"] > w]
        coming, seen = {}, 0        # (site, commodity) -> units on order, added up once however many rules there are
        for r in self.reorder:
            for p in self.pos[seen:]:
                k = (p["site"], p["commodity"])
                coming[k] = coming.get(k, 0) + p["qty"]
            seen = len(self.pos)
            s = self.sites[r["site"]]
            pos = s["rm"][r["commodity"]] + coming.get((r["site"], r["commodity"]), 0)
            if pos < r["below"]:
                self._place_po(r["site"], r["commodity"], r["up_to"] - pos, auto=True)

    def _target(self, sid, p, cap, backlog, share):
        """This week's production target for one product at one site under the current rule."""
        spec = self.sites[sid]["plan"].get(p)
        if spec is None:
            return cap
        if isinstance(spec, dict) and "list" in spec:
            lst = spec["list"]
            return min(cap, lst[min(len(lst) - 1, self.week - spec["start"])])
        if isinstance(spec, dict):
            need = max(0.0, backlog * share + spec["stock_target"] - self.sites[sid]["fg"][p])
            return min(cap, need if spec["cap"] is None else min(need, spec["cap"]))
        return min(cap, spec)

    def _schedule_winback(self, cid, c, w):
        """A lost customer re-tenders two to four years later; the plan can bid to win it back."""
        off = w + self.rng.randint(104, 208)
        if off + self.cadence + 8 >= self.weeks:
            return
        rid = f"WB-{cid}-{w}"
        start = off + self.cadence + 8
        qty = {p: round(sum(s[max(0, off - 13):off]) / 13, 1) for p, s in c["demand"].items()}
        self.rfqs[rid] = {"id": rid, "prospect": cid, "name": c["name"], "segment": c["segment"], "winback": True,
                          "offered_week": off, "deadline_week": off + self.cadence, "start_week": start,
                          "price_factor": round(0.9 + 0.08 * self.rng.random(), 3), "weekly_qty": qty, "status": "pending"}
        self.events.append(_ev(off, "rfq", f"{c['name']} invites bids again (respond by week {off + self.cadence})",
                               "Volumes: " + ", ".join(f"{p} {q:.0f}/wk" for p, q in qty.items()) + f"; supply from week {start}.",
                               rfq=rid, customer=cid))

    def _start_project(self, pr):
        W, w = self.W, self.week
        t = pr.get("type")
        up = W["projects"]["capex_upfront_share"]
        if t == "open_site":
            sid = pr.get("site")
            s = self.sites.get(sid)
            if not s or s["open"] or s["opening_week"] is not None:
                return self._warn(f"cannot open {sid}")
            cfg = W["sites"][sid]
            ready = w + cfg["open_weeks"]
            cost = cfg["open_cost"] * self.inflation()
            if s.get("closed_week") is not None:      # reopening a plant you closed is never free
                ready = w + max(cfg["open_weeks"], W["projects"].get("reopen_weeks", 26))
                cost = max(cost, cfg.get("book_value", 0) * W["projects"].get("reopen_cost_share", 0.6) * self.inflation())
            s["opening_week"] = ready
            self._capex(cost, up, f"site {sid}")
            self.projects.append({"id": f"OPEN-{sid}", "type": t, "site": sid, "start_week": w, "ready_week": ready,
                                  "cost": cost, "status": "active"})
            self.events.append(_ev(w, "internal", f"Construction starts on the new {cfg['name']} plant (ready week {ready})", site=sid))
            self.week_actions.append(f"open site {sid}")
        elif t in ("add_line", "move_line"):
            if t == "add_line":
                sid, p, src = pr.get("site"), pr.get("product"), None
            else:
                src = next((l for l in self.lines if l["id"] == pr.get("line") and l["status"] != "closed"
                            and l["stop_week"] is None), None)
                if not src:
                    return self._warn(f"cannot move {pr.get('line')}")
                sid, p = pr.get("to"), src["product"]
                if sid == src["site"]:
                    return self._warn("move to the same site")
            if sid not in self.sites or p not in W["products"]:
                return self._warn(f"bad project {pr}")
            if any(m["type"] == "vacate" and m["site"] == sid and m["product"] == p and m["announced_week"] <= w
                   for m in self.mandates.values()):
                return self._warn(f"{p} may not be placed at {sid} (mandate)")
            s = self.sites[sid]
            if not s["open"] and s["opening_week"] is None:
                return self._warn(f"{sid} is not open or being built")
            if s.get("closing_week") is not None:
                return self._warn(f"{sid} is closing")
            used = len([l for l in self.lines if l["site"] == sid and l["status"] != "closed" and l["stop_week"] is None])
            if used >= W["sites"][sid]["max_lines"]:
                return self._warn(f"{sid} has no free line slot")
            lc = W["products"][p]["line"]
            if t == "add_line":
                ready = max(w + lc["build_weeks"], s["opening_week"] or 0)
                cost, ramp = lc["cost"] * self.inflation(), lc["ramp_weeks"]
            else:
                ready = max(w + W["projects"]["move_setup_weeks"], s["opening_week"] or 0)
                cost = lc["cost"] * W["projects"]["move_cost_share"] * self.inflation()
                ramp = max(2, int(round(lc["ramp_weeks"] * W["projects"]["move_ramp_share"])))
                src["stop_week"] = w + W["projects"]["move_runout_weeks"]
            line = self._new_line(sid, p, status="building", ready_week=ready, ramp_weeks=ramp)
            self._capex(cost, up, line["id"])
            self.projects.append({"id": f"{t.upper()}-{line['id']}", "type": t, "site": sid, "product": p,
                                  "line": line["id"], "from_line": src["id"] if src else None,
                                  "start_week": w, "ready_week": ready, "cost": cost, "status": "active"})
            verb = "Moving" if src else "Building"
            frm = f" from {W['sites'][src['site']]['name']}" if src else ""
            self.events.append(_ev(w, "internal", f"{verb} a {p} line{frm} to {W['sites'][sid]['name']} (ready week {ready})",
                                   site=sid, product=p))
            self.week_actions.append(f"{t} {p} -> {sid}")
        elif t == "close_line":
            l = next((l for l in self.lines if l["id"] == pr.get("line") and l["status"] != "closed"), None)
            if not l:
                return self._warn(f"cannot close {pr.get('line')}")
            l["status"] = "closed"
            self.week_actions.append(f"close {l['id']}")
        elif t == "close_site":
            sid, dst = pr.get("site"), pr.get("to")
            s, d = self.sites.get(sid), self.sites.get(dst)
            if not s or not s["open"] or s.get("closing_week") is not None:
                return self._warn(f"cannot close {sid}")
            if not d or dst == sid or (not d["open"] and d["opening_week"] is None) or d.get("closing_week") is not None:
                return self._warn(f"close {sid}: 'to' must be another open site")
            if any(l["site"] == sid and l["status"] != "closed" and l["stop_week"] is None for l in self.lines):
                return self._warn(f"close {sid}: close or move its lines first")
            if any(p["status"] == "active" and p.get("site") == sid for p in self.projects):
                return self._warn(f"close {sid}: a project is still running there")
            ready = w + W["projects"].get("close_weeks", 13)
            s["closing_week"] = ready
            self.projects.append({"id": f"CLOSE-{sid}", "type": t, "site": sid, "to": dst, "start_week": w,
                                  "ready_week": ready, "cost": 0.0, "status": "active"})
            self.events.append(_ev(w, "internal", f"{W['sites'][sid]['name']} plant will close in week {ready}; "
                                                  f"staff are offered jobs at {W['sites'][dst]['name']}", site=sid))
            self.week_actions.append(f"close site {sid} -> {dst}")
        else:
            self._warn(f"unknown project {pr}")

    def _close_site(self, sid, dst):
        """Plant closure at the end of the wind-down: stock moves, staff are offered jobs at `dst`,
        the land and buildings are sold, and the site stops costing anything."""
        W, w, wf = self.W, self.week, self.W["workforce"]
        s, d = self.sites[sid], self.sites[dst]
        for key, cost in (("fg", "fg_cost"), ("rm", "rm_cost")):
            for k, q in s[key].items():
                if q > 0:
                    d[cost][k] = (d[key][k] * d[cost][k] + q * s[cost][k]) / max(1e-9, d[key][k] + q)
                    d[key][k] += q
                    s[key][k] = 0.0
        for po in self.pos:                       # deliveries still on the way go to the new site
            if po["site"] == sid:
                po["site"] = dst
        staff = self.headcount(sid) + sum(c for _, c, _ in s["pending"])
        moved = sum(1 for _ in range(staff) if self.rng.random() < wf["transfer_accept_rate"])
        if moved:
            d["pending"].append([max(w + wf["transfer_weeks"], d["opening_week"] or 0), moved, w - 104])
        stay = staff - moved
        self._pay(moved * wf["transfer_cost"] + stay * self.wage(sid) * W["projects"].get("closure_pay_weeks", 12), "one_off")
        s["cohorts"], s["pending"], s["notice"] = [], [], []
        s["overtime"] = s["premium"] = 0.0
        sale = 0.0
        for a in [a for a in self.assets if a[2] == f"site {sid}"]:
            sale += a[0] * max(0.0, 1 - max(0, w - a[1]) / W["depreciation_weeks"]) * W["projects"].get("site_sale_share", 0.5)
            self.assets.remove(a)
        self.cash += sale
        s["open"], s["opening_week"], s["closing_week"], s["closed_week"] = False, None, None, w
        self.events.append(_ev(w, "internal", f"{W['sites'][sid]['name']} plant is closed: {moved} staff move to "
                                              f"{W['sites'][dst]['name']}, {stay} take the closure package; site sold for "
                                              f"{sale / CR:.0f} cr", site=sid))

    def _capex(self, cost, upfront_share, label):
        self._pay(cost * upfront_share, "capex")
        self.pending_capex = getattr(self, "pending_capex", [])
        self.pending_capex.append([label, cost * (1 - upfront_share)])
        self.assets.append([cost, self.week, label])

    # ----------------------------------------------------------------- step
    def step(self, actions=None):
        if self.done:
            return
        W, w = self.W, self.week
        self.week_pl = {}
        self.apply_actions(actions)
        self._run_purchasing()
        self._wk = {sid: {"quits": 0, "arrived": 0} for sid in self.sites}

        # arrivals
        for po in [p for p in self.pos if p["arrive_week"] <= w]:
            s = self.sites[po["site"]]
            c = po["commodity"]
            old = s["rm"][c]
            s["rm_cost"][c] = (old * s["rm_cost"][c] + po["qty"] * po["unit_cost"]) / max(1e-9, old + po["qty"])
            s["rm"][c] += po["qty"]
        self.pos = [p for p in self.pos if p["arrive_week"] > w]
        for sid, s in self.sites.items():
            for p in [p for p in s["pending"] if p[0] <= w]:
                s["cohorts"].append([p[2], p[1]])
                self._wk[sid]["arrived"] += p[1]
            s["pending"] = [p for p in s["pending"] if p[0] > w]
            for n in [n for n in s["notice"] if n[0] <= w]:
                self._remove_workers(sid, n[1], oldest_first=True)
            s["notice"] = [n for n in s["notice"] if n[0] > w]

        # project completions
        for pr in self.projects:
            if pr["status"] == "active" and pr["ready_week"] <= w:
                pr["status"] = "done"
                if pr["type"] == "close_site":
                    self._close_site(pr["site"], pr["to"])
                    continue
                label = pr.get("line") or f"site {pr['site']}"
                rest = next((x for x in getattr(self, "pending_capex", []) if x[0] == label), None)
                if rest:
                    self._pay(rest[1], "capex")
                    self.pending_capex.remove(rest)
                if pr["type"] == "open_site":
                    self.sites[pr["site"]]["open"] = True
                    self.events.append(_ev(w, "internal", f"New {W['sites'][pr['site']]['name']} plant is open", site=pr["site"]))
                else:
                    ln = next((l for l in self.lines if l["id"] == pr["line"]), None)
                    if ln and ln["status"] == "building":
                        ln["status"] = "running"
                    self.events.append(_ev(w, "internal", f"{pr['product']} line at {W['sites'][pr['site']]['name']} starts ramping up",
                                           site=pr["site"], product=pr["product"]))
        for l in self.lines:
            if l["stop_week"] is not None and w > l["stop_week"] and l["status"] != "closed":
                l["status"] = "closed"
                # finished goods left at a site with no line stay there and can still ship

        # breakdowns that strike this week (reported to the agent at the next review, like all news)
        for b in self.S.get("breakdowns", []):
            if b["start"] == w:
                hit = [l for l in self.lines if self.broken(l, w)]
                hit = [l for l in hit if (b.get("line") == l["id"]) or (not b.get("line") and l["site"] == b["site"] and l["product"] == b["product"])]
                if hit:
                    self._hit_weeks.setdefault((b["site"], b["product"]), set()).add(w)
                    self.events.append(_ev(w, "disruption", f"{W['sites'][b['site']]['name']}: major equipment failure stops the {b['product']} line",
                                           f"Repairs expected to take about {b['end'] - b['start']} weeks.", site=b["site"], product=b["product"]))

        # mandates
        for m in self.mandates.values():
            if m["type"] == "vacate" and m["status"] == "announced" and w >= m["by_week"]:
                bad = [l for l in self.lines if l["site"] == m["site"] and l["product"] == m["product"]
                       and l["status"] != "closed" and (l["stop_week"] is None or l["stop_week"] >= w)]
                if bad:
                    for l in bad:
                        l["status"] = "closed"
                    self._pay(m["fine"], "penalties")
                    m["status"] = "breached"
                    self.events.append(_ev(w, "policy", f"Lease ended: {m['product']} line at {W['sites'][m['site']]['name']} "
                                                        f"shut down and fined", site=m["site"]))
                else:
                    m["status"] = "met"

        # orders
        for cid, c in self.customers.items():
            for p, series in c["demand"].items():
                sh = 1.0 if self.share is None else self.share.get(cid, 0.0)
                if not c["active"] and w >= c["start_week"]:
                    self.m["churned_value"] += series[w] * sh * self.price(p, c)  # business that walked away
                q = series[w] * sh if (c["active"] and w >= c["start_week"]) else 0
                if self.share is not None:
                    q = round(q, 2)
                c["history"][p].append(q)
                self.m["demand_units"][p][w] += q
                self.m["demand_value"] += q * self.price(p, c)
                if q > 0:
                    c["orders"].append({"week": w, "product": p, "qty": float(q), "unit_price": self.price(p, c)})

        # production
        produced, util = {}, {}
        backlog_now = {}
        for c in self.customers.values():
            for o in c["orders"]:
                backlog_now[o["product"]] = backlog_now.get(o["product"], 0.0) + o["qty"]
        total_cap = {}
        site_caps = {sid: self.site_capacity(sid) for sid in self.sites}   # nothing below changes it this week
        for sid in self.sites:
            for p, q in site_caps[sid][0].items():
                total_cap[p] = total_cap.get(p, 0.0) + q
        short = {p: [0.0, 0.0] for p in W["products"]}   # units lost this week to [missing staff, missing material]
        for sid, s in self.sites.items():
            cap, staff = site_caps[sid]
            if s["open"] and not self.disrupted(sid):
                for l in self.lines:
                    if l["site"] != sid:
                        continue
                    f = self.line_factor(l)
                    if f > 0:
                        rate = W["products"][l["product"]]["line"]["rate"] * f
                        self.m["rated_units"][l["product"]] += rate
                        short[l["product"]][0] += max(0.0, rate * (1 + s["overtime"]) - rate * staff)
            plan = {p: self._target(sid, p, cap[p], backlog_now.get(p, 0.0), cap[p] / max(1e-9, total_cap.get(p, 0.0)))
                    for p in cap}
            need = {}
            for p, q in plan.items():
                for c, b in W["products"][p]["bom"].items():
                    need[c] = need.get(c, 0) + b * q
            ratio = {c: (1.0 if need[c] <= 1e-9 else min(1.0, s["rm"][c] / need[c])) for c in need}
            produced[sid] = {}
            for p, q in plan.items():
                f = min([ratio[c] for c, b in W["products"][p]["bom"].items() if b > 0] or [1.0])
                made = q * f
                short[p][1] += q - made
                self.m["made_units"][p] += made
                if made <= 0:
                    continue
                unit = W["products"][p]["other_cost"] * self.inflation()
                for c, b in W["products"][p]["bom"].items():
                    s["rm"][c] = max(0.0, s["rm"][c] - b * made)
                    unit += b * s["rm_cost"][c]
                old = s["fg"][p]
                s["fg_cost"][p] = (old * s["fg_cost"][p] + made * unit) / max(1e-9, old + made)
                s["fg"][p] += made
                self._pay(made * W["products"][p]["other_cost"] * self.inflation(), "material")
                produced[sid][p] = made
            tot_cap = sum(cap.values())
            util[sid] = {"staffing": staff, "cap": cap}
            for l in self.lines:
                if l["site"] == sid:
                    f = self.line_factor(l)
                    lc = W["products"][l["product"]]["line"]["rate"] * f * staff if sid in util and f > 0 else 0
                    l["last_capacity"] = lc if not self.disrupted(sid) else 0
                    share = lc / cap[l["product"]] if cap.get(l["product"]) else 0
                    l["last_output"] = produced[sid].get(l["product"], 0) * share

        # shipping: oldest orders first, from the cheapest site that has stock
        revenue = cogs = ship_cost = penalties = 0.0
        flows = {}
        lost_value = 0.0
        for p, pcfg in W["products"].items():
            seg = W["segments"][pcfg["segment"]]
            rank = {cid: i for i, cid in enumerate(self.priority)}   # customers the plan protects first, then oldest orders
            orders = sorted([(o["week"], cid, o) for cid, c in self.customers.items() for o in c["orders"]
                             if o["product"] == p], key=lambda x: (rank.get(x[1], len(rank)), x[0], x[1]))
            for ow, cid, o in orders:
                c = self.customers[cid]
                srcs = sorted([sid for sid, s in self.sites.items() if s["fg"][p] > 1e-6 and not self.disrupted(sid)],
                              key=lambda sid: self.dist[sid][cid])
                for sid in srcs:
                    if o["qty"] <= 1e-9:
                        break
                    q = min(o["qty"], self.sites[sid]["fg"][p])
                    s = self.sites[sid]
                    s["fg"][p] -= q
                    o["qty"] -= q
                    late = max(0, w - (ow + seg["due_weeks"] - 1))
                    val = q * o["unit_price"]
                    revenue += val
                    cogs += q * s["fg_cost"][p]
                    sc = q * pcfg["ship_cost_per_100km"] * self.dist[sid][cid] / 100 * self.inflation()
                    ship_cost += sc
                    pen = val * seg["late_penalty_weekly"] * late
                    penalties += pen
                    c["resolved"].append((w, val, late == 0))
                    key = (sid, cid, p)
                    f = flows.setdefault(key, [0.0, 0.0])
                    f[0] += q
                    f[1] += val
            for c in self.customers.values():
                keep = []
                for o in c["orders"]:
                    if o["product"] != p:
                        keep.append(o)
                    elif o["qty"] <= 1e-9:
                        continue
                    elif w - o["week"] >= seg["max_backlog_weeks"] - 1 or not c["active"]:
                        c["resolved"].append((w, o["qty"] * o["unit_price"], False))
                        lost_value += o["qty"] * o["unit_price"]
                    else:
                        keep.append(o)
                c["orders"] = keep
        self.cash += revenue
        self.cash -= ship_cost + penalties
        self.week_pl["logistics"] = ship_cost
        # shortfalls only count when customers were actually left waiting for that product
        for p in W["products"]:
            unmet = sum(o["qty"] for c in self.customers.values() for o in c["orders"] if o["product"] == p)
            price = self.price(p)
            self.m["staff_short_value"] += min(unmet, short[p][0]) * price
            self.m["material_short_value"] += min(unmet, short[p][1]) * price
        self.week_pl["penalties"] = self.week_pl.get("penalties", 0) + penalties

        # customer satisfaction and churn
        for cid, c in self.customers.items():
            if not c["active"] or w < c["start_week"]:
                continue
            sc = W["service"]
            c["resolved"] = [r for r in c["resolved"] if r[0] > w - sc["window_weeks"]]
            sv = self._service(c)
            thr = W["segments"][c["segment"]]["service_threshold"]
            if sv < thr:
                c["strikes"] += 1
                if c["strikes"] == sc["escalate_strikes"]:
                    self.events.append(_ev(w, "customer", f"{c['name']} escalates late deliveries (service {sv*100:.0f}%)", customer=cid))
                if self.share is None and c["strikes"] >= sc["churn_strikes"] and self.rng.random() < sc["churn_hazard_weekly"]:
                    c["active"] = False
                    for o in c["orders"]:
                        lost_value += o["qty"] * o["unit_price"]
                    c["orders"] = []
                    self.events.append(_ev(w, "customer", f"{c['name']} moves its business to a competitor", customer=cid))
                    self._schedule_winback(cid, c, w)
            else:
                c["strikes"] = max(0, c["strikes"] - 1)

        # attrition with notice period
        wf = W["workforce"]
        labour_cost = 0.0
        for sid, s in self.sites.items():
            hc = self.headcount(sid)
            if hc == 0:
                continue
            p = (W["sites"][sid]["attrition_annual"] / 52 * self.S["labour"][sid][w]
                 * (1 + 3 * s["overtime"]) * math.exp(-5 * s["premium"]))
            already = sum(c for _, c in s["notice"])
            rnd = self.rng.random
            quits = sum(1 for _ in range(max(0, hc - already)) if rnd() < p)
            self.m["quits"] += quits
            self._wk[sid]["quits"] = quits
            self.m["headcount_weeks"] += hc
            self.m["crew_weeks"] += self.required_crew(sid)
            if quits:
                s["notice"].append([w + wf["notice_weeks"], quits])
                if quits >= 3:
                    self.events.append(_ev(w, "labour", f"{W['sites'][sid]['name']}: {quits} resignations this week "
                                                        f"(leaving in {wf['notice_weeks']} weeks)", site=sid))
            wage = self.wage(sid) * (1 + s["premium"])
            labour_cost += hc * wage + self.effective_workers(sid) * s["overtime"] * wage * wf["overtime_premium"]
        self._pay(labour_cost, "labour")

        # fixed costs, holding, interest, depreciation (non-cash)
        fixed = (sum(W["sites"][sid]["fixed_cost_weekly"] * self.inflation() for sid, s in self.sites.items() if s["open"])
                 + sum(self.line_overhead(l) for l in self.lines))
        self._pay(fixed, "fixed")
        inv_value = self.inventory_value()
        self._pay(inv_value * W["holding_rate_weekly"], "holding")
        rate = W["interest_debit_annual"] if self.cash < 0 else W["interest_credit_annual"]
        interest = self.cash * rate / 52
        self.cash += interest
        dep = sum(a[0] / W["depreciation_weeks"] for a in self.assets if 0 <= w - a[1] < W["depreciation_weeks"])

        all_penalties = self.week_pl.get("penalties", 0)   # late-delivery damages plus any mandate fine
        ebit = (revenue - cogs - labour_cost - fixed - ship_cost - all_penalties - inv_value * W["holding_rate_weekly"]
                - self.week_pl.get("one_off", 0) - dep)
        # purchases are cash when ordered; the P&L charges material cost (COGS) when goods ship
        for k, v in (("revenue", revenue), ("material", cogs), ("labour", labour_cost), ("fixed", fixed),
                     ("logistics", ship_cost), ("holding", inv_value * W["holding_rate_weekly"]),
                     ("penalties", all_penalties), ("depreciation", dep),
                     ("one_off", self.week_pl.get("one_off", 0)), ("interest", interest)):
            self.ledger[k] += v

        all_resolved = [r for c in self.customers.values() for r in c["resolved"] if r[0] == w]
        tot = sum(r[1] for r in all_resolved)
        service = 1.0 if tot <= 0 else sum(r[1] for r in all_resolved if r[2]) / tot
        self.m["delivery"].append((len(all_resolved), sum(1 for r in all_resolved if not r[2]), round(tot),
                                   round(sum(r[1] for r in all_resolved if not r[2]))))
        self.m["lost_value"] += lost_value
        if (any(d["start"] <= w < d["end"] + 4 for d in self.S["disruptions"])
                or any(b["start"] <= w < b["end"] + 4 and b["start"] in self._hit_weeks.get((b["site"], b["product"]), ())
                       for b in self.S.get("breakdowns", []))):
            self.m["disruption_service"].append(service)
        self.last = {"week": w, "revenue": round(revenue), "ebit": round(ebit), "cash": round(self.cash),
                     "service": round(service, 3), "lost_sales": round(lost_value),
                     "produced": {sid: {p: round(q, 1) for p, q in d.items()} for sid, d in produced.items()},
                     "shipped": {f"{k[0]}>{k[1]}>{k[2]}": round(v[0], 1) for k, v in flows.items()},
                     "actions": self.week_actions, "warnings": [x["msg"] for x in self.warnings if x["week"] == w]}
        self.kpi_hist.append({"week": w, "revenue": round(revenue), "ebit": round(ebit), "cash": round(self.cash),
                              "service": round(service, 3), "lost_sales": round(lost_value),
                              "sites": {sid: {"produced": {p: round(q, 1) for p, q in produced.get(sid, {}).items()},
                                              "resignations": self._wk[sid]["quits"], "hires_arrived": self._wk[sid]["arrived"],
                                              "headcount": self.headcount(sid)} for sid in self.sites}})
        self.frames.append(self._frame(flows, service, revenue, ebit, util, lost_value))

        if self.cash < -W["credit_limit"]:
            self.done = True
            self.bankrupt_week = w
            self.events.append(_ev(w, "internal", "Bank calls in the credit line: the company is insolvent"))
            self.frames[-1]["news"].append({"kind": "internal", "headline": "Insolvent: game over", "confidence": "confirmed", "tags": {}})
        self.week += 1
        if self.week >= self.weeks:
            self.done = True

    # ------------------------------------------------------------- valuation
    def inventory_value(self):
        v = 0.0
        for s in self.sites.values():
            v += sum(q * s["rm_cost"][c] for c, q in s["rm"].items())
            v += sum(q * s["fg_cost"][p] for p, q in s["fg"].items())
        v += sum(p["qty"] * p["unit_cost"] for p in self.pos)
        return v

    def book_value(self):
        W, w = self.W, self.week
        total = 0.0
        for cost, start, _ in self.assets:
            age = max(0, w - start)
            total += cost * max(0.0, 1 - age / W["depreciation_weeks"])
        total -= sum(x[1] for x in getattr(self, "pending_capex", []))  # unpaid capex is a liability
        return total

    def skills(self):
        """Skill profile: one 0-100 grade per competence, plus the raw measure behind it.

        The overall score decides the ranking; the profile shows *why*, so a team that
        forecasts well but plans capacity badly is visible as such. Bands are first-cut
        and should be recalibrated once real team agents exist.
        """
        W, m = self.W, self.m
        clamp = lambda x: max(0.0, min(100.0, x))
        played = max(1, self.week)
        out = {}

        # Forecasting, measured the way demand planners are: every forecast is made at a review for the
        # quarter that follows (three months ahead), per product, and compared in units with the orders
        # that came in.
        #   accuracy = 1 - sum of |forecast - actual| / sum of actual      (all products and quarters)
        #   bias     = sum of forecast / sum of actual - 1                  (+ = forecasting too high)
        # The grade is the accuracy (10% off in total = 90). The expected value (p50) is what is graded;
        # the p10-p90 range is optional and reported (quantile loss, share of actuals inside it).
        def pinball(q, f, a):
            return q * (a - f) if a >= f else (1 - q) * (f - a)
        losses, misses, inside = [], [], 0
        miss_u = fc_u = act_u = 0.0
        H = self.cadence
        for w, p, lo, mid, hi in m["forecasts"]:
            if w + H <= played:
                actual = sum(m["demand_units"][p][w:w + H]) / H
                miss_u += abs(mid - actual) * H
                fc_u += mid * H
                act_u += actual * H
                if actual > 0:
                    loss = pinball(0.1, lo, actual) + pinball(0.5, mid, actual) + pinball(0.9, hi, actual)
                    losses.append(loss / 1.5 / actual)
                    misses.append(abs(mid - actual) / actual)
                    inside += lo <= actual <= hi
        if losses and act_u > 0:
            ql = sum(losses) / len(losses)
            acc = max(0.0, 1 - miss_u / act_u)
            out["forecasting"] = {"grade": round(clamp(100 * acc)), "accuracy_pct": round(100 * acc, 1),
                                  "bias_pct": round(100 * (fc_u / act_u - 1), 1),
                                  "quantile_loss": round(ql, 3), "p50_error": round(sum(misses) / len(misses), 3),
                                  "inside_p10_p90_pct": round(100 * inside / len(losses), 1), "forecasts": len(losses)}
        else:
            out["forecasting"] = {"grade": None, "note": "no forecasts submitted"}

        # Procurement: price paid vs the average landed price in the 13 weeks either side of each order
        # (a rolling benchmark, so buying more as the business grows is not penalised for inflation),
        # and sales lost because material ran out
        paid = sum(q * u for _, _, _, q, u in m["purchases"])
        series = {}
        bench = 0.0
        for wk, sid, c, q, u in m["purchases"]:
            if (sid, c) not in series:
                series[(sid, c)] = [self._landed(c, sid, k) for k in range(self.weeks)]
            win = series[(sid, c)][max(0, wk - 13):wk + 14]
            bench += q * sum(win) / len(win)
        ratio = paid / bench if bench else 1.0
        mat_share = m["material_short_value"] / max(1.0, m["demand_value"])
        out["procurement"] = {"grade": round(clamp(50 - (ratio - 1) * 1000 - mat_share * 2000)),
                              "price_vs_average": round(ratio, 4), "sales_lost_to_material_pct": round(100 * mat_share, 2)}

        # Capacity planning: demand served vs lost, and how busy the installed lines were
        fill = 1 - (m["lost_value"] + m["churned_value"]) / max(1.0, m["demand_value"] + m["churned_value"])
        rated = sum(m["rated_units"][p] * W["products"][p]["price"] for p in W["products"])
        made = sum(m["made_units"][p] * W["products"][p]["price"] for p in W["products"])
        util = made / rated if rated else 0.0
        out["capacity"] = {"grade": round(clamp(0.7 * clamp((fill - 0.80) / 0.20 * 100) + 0.3 * clamp((util - 0.55) / 0.35 * 100))),
                           "demand_filled_pct": round(100 * fill, 2), "utilisation_pct": round(100 * util, 1)}

        # Workforce: sales lost to missing staff, people paid beyond what the lines need, and attrition
        staff_share = m["staff_short_value"] / max(1.0, m["demand_value"])
        attrition = m["quits"] / max(1.0, m["headcount_weeks"] / 52)
        excess = m["headcount_weeks"] / max(1.0, m["crew_weeks"]) - 1
        out["workforce"] = {"grade": round(clamp(100 - staff_share * 2500 - max(0.0, excess - 0.05) * 300
                                                 - max(0.0, attrition - 0.20) * 150)),
                            "sales_lost_to_staffing_pct": round(100 * staff_share, 2), "excess_headcount_pct": round(100 * excess, 1),
                            "attrition_annual_pct": round(100 * attrition, 1)}

        # Customer service: on-time delivery and customers kept
        svc = sum(k["service"] for k in self.kpi_hist) / max(1, len(self.kpi_hist))
        lost_c = sum(1 for c in self.customers.values() if not c["active"])
        out["service"] = {"grade": round(clamp((svc - 0.80) / 0.20 * 100 - 10 * lost_c)),
                          "on_time_pct": round(100 * svc, 1), "customers_lost": lost_c}

        # Resilience: on-time delivery during and just after disruptions
        ds = m["disruption_service"]
        if ds:
            dsvc = sum(ds) / len(ds)
            out["resilience"] = {"grade": round(clamp((dsvc - 0.75) / 0.25 * 100)), "on_time_in_disruptions_pct": round(100 * dsvc, 1),
                                 "disrupted_weeks": len(ds)}
        else:
            out["resilience"] = {"grade": None, "note": "no disruptions in this scenario"}

        # Financial result: EBIT margin over the game
        led = self.ledger
        ebit = (led["revenue"] - led["material"] - led["labour"] - led["fixed"] - led["logistics"] - led["holding"]
                - led["penalties"] - led["depreciation"] - led["one_off"])
        margin = ebit / led["revenue"] if led["revenue"] else -1.0
        out["finance"] = {"grade": round(clamp(margin / 0.18 * 100)), "ebit_margin_pct": round(100 * margin, 1)}
        return out

    def score(self):
        """Company value at the end, in crore. Higher is better."""
        sw = self.W.get("score", {})
        recent = sum(k["ebit"] for k in self.kpi_hist[-sw.get("terminal_ebit_weeks", 26):])
        terminal = sw.get("terminal_multiple", 2.0) * recent     # about one year of recent earnings
        value = (self.cash + sw.get("inventory_factor", 0.8) * self.inventory_value()
                 + sw.get("book_value_factor", 1.0) * self.book_value() + terminal)
        if self.bankrupt_week is not None:
            value = min(value, self.cash) - sw.get("insolvency_penalty", 100 * CR)
        served = [r for c in self.customers.values() for r in c["resolved"]]
        return {"score_cr": round(value / CR, 2), "cash_cr": round(self.cash / CR, 2),
                "inventory_cr": round(self.inventory_value() / CR, 2), "book_value_cr": round(self.book_value() / CR, 2),
                "terminal_cr": round(terminal / CR, 2), "bankrupt_week": self.bankrupt_week,
                "weeks_played": self.week,
                "avg_service": round(sum(k["service"] for k in self.kpi_hist) / max(1, len(self.kpi_hist)), 3),
                "customers_active": sum(1 for c in self.customers.values() if c["active"]),
                "customers_lost": sum(1 for c in self.customers.values() if not c["active"]),
                "skills": self.skills(),
                "ledger_cr": {k: round(v / CR, 2) for k, v in self.ledger.items()}}

    # ---------------------------------------------------------------- replay
    def _frame(self, flows, service, revenue, ebit, util, lost):
        W, w = self.W, self.week
        sites = {}
        for sid, s in self.sites.items():
            st = {"open": s["open"], "opening_week": s["opening_week"], "closing_week": s.get("closing_week"), "disrupted": self.disrupted(sid),
                  "headcount": self.headcount(sid), "in_notice": sum(c for _, c in s["notice"]),
                  "trainees": sum(c for h, c in s["cohorts"] if w - h < W["workforce"]["training_weeks"]),
                  "pending": sum(c for _, c, _ in s["pending"]), "staffing": round(util.get(sid, {}).get("staffing", 0), 3),
                  "wage": round(self.wage(sid) * (1 + s["premium"])), "overtime": s["overtime"],
                  "fg": {p: round(q) for p, q in s["fg"].items() if q >= 0.5},
                  "lines": []}
            for l in self.lines:
                if l["site"] != sid or (l["status"] == "closed" and (l["stop_week"] is None or w > l["stop_week"] + 6)):
                    continue
                prog = None
                if w < l["ready_week"]:
                    pr = next((p for p in self.projects if p.get("line") == l["id"]), None)
                    if pr:
                        prog = round((w - pr["start_week"]) / max(1, pr["ready_week"] - pr["start_week"]), 3)
                st["lines"].append({"id": l["id"], "product": l["product"], "status": self._line_status(l),
                                    "factor": round(self.line_factor(l), 3), "cap": round(l["last_capacity"], 1),
                                    "out": round(l["last_output"], 1), "progress": prog})
            if s["opening_week"] is not None and not s["open"]:
                pr = next((p for p in self.projects if p["id"] == f"OPEN-{sid}"), None)
                st["build_progress"] = round((w - pr["start_week"]) / max(1, pr["ready_week"] - pr["start_week"]), 3) if pr else 0
            st["rm"] = {c: round(q) for c, q in s["rm"].items()}
            sites[sid] = st
        cust = {}
        for cid, c in self.customers.items():
            dv = sum(c["history"][p][-1] * self.price(p, c) for p in c["history"] if c["history"][p])
            cust[cid] = {"active": c["active"], "started": w >= c["start_week"], "service": round(self._service(c), 3),
                         "strikes": c["strikes"], "demand_value": round(dv),
                         "backlog": round(sum(o["qty"] * o["unit_price"] for o in c["orders"]))}
        news = ([{k: n[k] for k in ("kind", "headline", "body", "confidence", "tags")} for n in self._news_by_week.get(w, ())]
                + [{k: n[k] for k in ("kind", "headline", "body", "confidence", "tags")} for n in self.events if n["week"] == w])
        return {"w": w, "review": self.is_review(w), "date": str(week_date(W, w)), "cash": round(self.cash), "revenue": round(revenue),
                "ebit": round(ebit), "service": round(service, 3), "lost": round(lost),
                "headcount": sum(self.headcount(s) for s in self.sites),
                "prices": {c: self.S["price"][c][w] for c in W["commodities"]},
                "sites": sites, "customers": cust,
                "flows": [[k[0], k[1], k[2], round(v[0], 1), round(v[1])] for k, v in flows.items()],
                "news": news, "actions": list(self.week_actions)}

    def replay(self, agent_name="agent"):
        W = self.W
        places = {}
        for cid, c in W["customers"].items():
            places[cid] = {"name": c["name"], "lat": c["lat"], "lon": c["lon"], "segment": c["segment"], "prospect": False}
        for pid, c in W["prospects"].items():
            places[pid] = {"name": c["name"], "lat": c["lat"], "lon": c["lon"], "segment": c["segment"], "prospect": True}
        return {
            "meta": {"game": W["name"], "agent": agent_name, "seed": self.S["seed"], "round": self.S["round"],
                     "weeks": self.weeks, "start_date": W["start_date"],
                     "sites": {s: {k: v[k] for k in ("name", "lat", "lon", "existing", "max_lines")} for s, v in W["sites"].items()},
                     "products": {p: {"name": v["name"], "segment": v["segment"], "rate": v["line"]["rate"]} for p, v in W["products"].items()},
                     "commodities": {c: {"name": v["name"], "unit": v["unit"]} for c, v in W["commodities"].items()},
                     "customers": places},
            "frames": self.frames,
            "score": self.score(),
        }


def _ev(week, kind, headline, body="", **tags):
    return {"week": week, "kind": kind, "headline": headline, "body": body, "confidence": "confirmed", "tags": tags}


def run(agent, seed=0, round=1, weeks=None, world=None, record=True, cadence=None, offset=None):
    """Play one full game with an agent object that has reset(info) and act(obs).

    The agent is asked for a plan at each quarterly review (week 0, 13, 26, ...); in the
    weeks between, the plan and its standing rules run without it.
    """
    g = Game(seed=seed, round=round, weeks=weeks, world=world, cadence=cadence, offset=offset)
    if hasattr(agent, "reset"):
        agent.reset(public_info(g.W))
    while not g.done:
        actions = None
        if g.is_review():
            obs = g.observe()
            try:
                actions = agent.act(obs)
            except Exception as e:  # a crashing agent changes nothing this quarter
                g._warn(f"agent error: {e!r}")
                actions = {}
        g.step(actions)
    return g


def public_info(world):
    """Static information an agent may use: the full world file plus distances."""
    info = copy.deepcopy(world)
    info["distances_km"] = distance_table(world)
    return info
