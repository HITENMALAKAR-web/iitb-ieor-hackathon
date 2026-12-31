"""House agents of graded strength: the arena's sparring partners in practice matches and when
few teams are online.

They are all one rule-based policy with different settings, so reading this file shows exactly what
each one does. From weakest to strongest (round robin on 4 worlds of the kind rated matches are played
on: 40 twenty-year duels each, every opponent met from both sides on every world):

    BaselineAgent   (baseline.py) never builds                                              1 of 40 duels won
    RushAgent       builds far ahead of demand, on credit                                   7
    BuilderAgent    builds a little early                                                  16
    ExpanderAgent   (expander.py) builds when demand a year or two out nears capacity      24
    BalancedAgent   builds when demand two years out reaches capacity                      32
    ChampionAgent   builds late, only when demand a year out would overrun capacity by 10% 40

When to add capacity separates them most. Stock matters too once orders come in lumps: the agents that
build keep four weeks of finished stock, the baseline two. None of them forecasts, reads the news,
compares sites or plans cash properly, so all of them can be beaten.
"""


class HouseAgent:
    name = "house"
    stock_weeks = 4.0        # finished-stock target, in weeks of last quarter's demand
    mat_below = 3            # reorder when stock + open orders < (lead time + mat_below) weeks of use
    mat_up_to = 7            # ... up to (lead time + mat_up_to) weeks
    crew_margin = 1.05       # staff the lines need, times this, plus expected resignations
    rfq_spare = 1.2          # accept a quote if capacity >= this x (demand + quote); None = decline all
    expand = False           # build lines / open sites when demand nears capacity
    expand_at = 0.9          # ... when projected demand > this share of rated capacity
    horizon_q = 8            # ... projected this many quarters ahead
    growth_cap = 0.05        # ... at most this quarterly growth
    credit_use = 0.3         # never plan to use more than this share of the credit line

    def reset(self, info):
        self.info = info
        self.requested = set()

    def demand(self, obs, weeks=13):
        d = {p: 0.0 for p in self.info["products"]}
        for c in obs["customers"].values():
            if c["active"]:
                for p, h in c["demand_history"].items():
                    tail = h[-weeks:]
                    if tail:
                        d[p] += sum(tail) / len(tail)
        return d

    def act(self, obs):
        P, Q = self.info["products"], obs["decision_weeks"]
        a = {"produce": {}, "reorder": [], "hire": {}, "rfq": {}, "projects": []}
        demand = self.demand(obs)
        if obs["week"] == 0:
            demand = {p: sum(c["demand"].get(p, 0) for c in self.info["customers"].values()) for p in P}
        cap = {p: sum(s["capacity"].get(p, 0) for s in obs["sites"].values()) for p in P}

        use = {}
        for sid, s in obs["sites"].items():
            a["produce"][sid] = {}
            for p, c in s["capacity"].items():
                share = c / cap[p] if cap[p] else 0
                a["produce"][sid][p] = {"stock_target": round(demand[p] * share * self.stock_weeks, 1)}
                for m, b in P[p]["bom"].items():
                    use[(sid, m)] = use.get((sid, m), 0) + b * demand[p] * share * 1.05
        for sid, s in obs["sites"].items():
            if not s["open"]:
                continue
            for m in self.info["commodities"]:
                u = use.get((sid, m), 0)
                if u > 0:
                    lead = obs["lead_weeks"][m]
                    a["reorder"].append({"site": sid, "commodity": m, "below": round(u * (lead + self.mat_below)),
                                         "up_to": round(u * (lead + self.mat_up_to))})
            quits = s["headcount"] * self.info["sites"][sid]["attrition_annual"] * Q / 52
            gap = s["required_crew"] * self.crew_margin + quits - (s["headcount"] - s["in_notice"] + s["pending_hires"])
            if gap > 0:
                a["hire"][sid] = int(gap + 0.999)

        for r in obs["rfqs"]:
            ok = self.rfq_spare is not None and all(cap.get(p, 0) >= self.rfq_spare * (demand[p] + q)
                                                    for p, q in r["weekly_qty"].items())
            a["rfq"][r["id"]] = "accept" if ok else "decline"
        a["forecast"] = {p: {"p10": round(0.85 * v, 1), "p50": round(v, 1), "p90": round(1.15 * v, 1)} for p, v in demand.items()}
        size = {cid: sum(sum(h[-13:]) * P[p]["price"] for p, h in c["demand_history"].items())
                for cid, c in obs["customers"].items() if c["active"]}
        a["priority"] = sorted(size, key=lambda cid: -size[cid])
        if self.expand:
            self._expand(obs, a)
        return a

    def _expand(self, obs, a):
        P, w = self.info["products"], obs["week"]
        recent, older = {p: 0.0 for p in P}, {p: 0.0 for p in P}
        for c in obs["customers"].values():
            if c["active"]:
                for p, h in c["demand_history"].items():
                    if len(h) >= 12:
                        recent[p] += sum(h[-6:]) / 6
                        older[p] += sum(h[-12:-6]) / 6
        rated = {p: 0.0 for p in P}
        for l in obs["lines"]:
            if l["status"] != "moving_out":
                rated[l["product"]] += P[l["product"]]["line"]["rate"]
        up = self.info["projects"]["capex_upfront_share"]
        cash = [obs["cash"] - sum(pr["cost"] * (1 - up) for pr in obs["projects"])]

        def affordable(cost):
            if cash[0] - cost < -self.credit_use * obs["credit_limit"]:
                return False
            cash[0] -= cost
            return True

        def free_slot(site):
            s = obs["sites"][site]
            return (s["open"] or s["opening_week"] is not None) and s["lines_used"] < s["max_lines"]

        def closed_sites():
            return [s for s, v in obs["sites"].items() if not v["open"] and v["opening_week"] is None]

        for p in P:
            if recent[p] <= 0 or w < 12:
                continue
            growth = max(0.0, recent[p] / max(older[p], 1e-9) - 1)
            projected = recent[p] * (1 + min(growth, self.growth_cap)) ** self.horizon_q
            if projected > self.expand_at * rated[p] and (p, len(obs["lines"])) not in self.requested:
                options = [s for s in obs["sites"] if free_slot(s)]
                if not options:
                    closed = closed_sites()
                    if closed and not any(pr["type"] == "open_site" for pr in obs["projects"]) \
                            and affordable(self.info["sites"][closed[0]]["open_cost"]):
                        a["projects"].append({"type": "open_site", "site": closed[0]})
                    continue
                if affordable(P[p]["line"]["cost"]):
                    site = min(options, key=lambda s: obs["sites"][s]["wage_weekly"])
                    a["projects"].append({"type": "add_line", "site": site, "product": p})
                    self.requested.add((p, len(obs["lines"])))
                    obs["sites"][site]["lines_used"] += 1

        for m in obs["mandates"]:
            if m["type"] != "vacate" or m["status"] != "announced":
                continue
            for l in obs["lines"]:
                if l["site"] == m["site"] and l["product"] == m["product"] and l["status"] != "moving_out":
                    options = [s for s in obs["sites"] if s != m["site"] and free_slot(s)]
                    if options:
                        a["projects"].append({"type": "move_line", "line": l["id"],
                                              "to": min(options, key=lambda s: obs["sites"][s]["wage_weekly"])})
                    elif closed_sites() and not any(pr["type"] == "open_site" for pr in obs["projects"]):
                        a["projects"].append({"type": "open_site", "site": closed_sites()[0]})


class RushAgent(HouseAgent):
    """Builds far ahead of demand and borrows to do it: a lot of capacity, often too soon."""
    name = "rush"
    expand, expand_at, horizon_q, growth_cap, credit_use = True, 0.8, 12, 0.08, 0.5


class BuilderAgent(HouseAgent):
    """Builds a little earlier than the expander."""
    name = "builder"
    expand, expand_at, credit_use = True, 0.85, 0.4


class BalancedAgent(HouseAgent):
    """Builds when demand two years out reaches today's capacity."""
    name = "balanced"
    expand, expand_at = True, 1.0


class ChampionAgent(HouseAgent):
    """Builds late: only when demand a year out would overrun capacity by 10%."""
    name = "champion"
    expand, expand_at, horizon_q = True, 1.1, 4
