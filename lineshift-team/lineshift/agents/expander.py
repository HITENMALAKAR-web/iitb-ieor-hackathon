"""Example of a slightly smarter policy: the baseline plus capacity planning.

It shows how to use projects. It is deliberately naive (fixed thresholds, no forecasting
model, no cost comparison between sites) so teams have plenty of room to beat it.
"""
from .baseline import BaselineAgent


class ExpanderAgent(BaselineAgent):
    name = "expander"
    stock_weeks = 4.0        # four weeks of finished stock: orders are lumpy, and a missed delivery costs customers

    def reset(self, info):
        super().reset(info)
        self.requested = set()

    def act(self, obs):
        actions = super().act(obs)
        actions.setdefault("projects", [])
        P = self.info["products"]
        w = obs["week"]

        # demand trend: last 8 weeks vs the 8 before, per product
        recent, older = {p: 0.0 for p in P}, {p: 0.0 for p in P}
        for c in obs["customers"].values():
            if not c["active"]:
                continue
            for p, h in c["demand_history"].items():
                if len(h) >= 12:
                    recent[p] += sum(h[-6:]) / 6
                    older[p] += sum(h[-12:-6]) / 6
        rated = {p: 0.0 for p in P}
        for l in obs["lines"]:
            if l["status"] != "moving_out":
                rated[l["product"]] += P[l["product"]]["line"]["rate"]

        up = self.info["projects"]["capex_upfront_share"]
        # cash after paying the rest of every project already started
        cash = [obs["cash"] - sum(pr["cost"] * (1 - up) for pr in obs["projects"])]

        def affordable(cost):  # naive cash guard: never plan to use more than 30% of the credit line
            if cash[0] - cost < -0.3 * obs["credit_limit"]:
                return False
            cash[0] -= cost
            return True

        def free_slot(site):
            s = obs["sites"][site]
            return (s["open"] or s["opening_week"] is not None) and s["lines_used"] < s["max_lines"]

        # add a line when demand projected a year out exceeds 90% of rated capacity
        for p in P:
            if recent[p] <= 0 or w < 12:
                continue
            growth = max(0.0, recent[p] / max(older[p], 1e-9) - 1)
            projected = recent[p] * (1 + min(growth, 0.05)) ** 8
            if projected > 0.9 * rated[p] and (p, len(obs["lines"])) not in self.requested:
                # prefer the site with a free slot closest (cheapest wage) - naive
                options = [s for s in obs["sites"] if free_slot(s)]
                if not options and not any(pr["type"] == "open_site" for pr in obs["projects"]):
                    closed = [s for s, v in obs["sites"].items() if not v["open"] and v["opening_week"] is None]
                    if closed and affordable(self.info["sites"][closed[0]]["open_cost"]):
                        actions["projects"].append({"type": "open_site", "site": closed[0]})
                    continue
                if options and affordable(P[p]["line"]["cost"]):
                    site = min(options, key=lambda s: obs["sites"][s]["wage_weekly"])
                    actions["projects"].append({"type": "add_line", "site": site, "product": p})
                    self.requested.add((p, len(obs["lines"])))
                    obs["sites"][site]["lines_used"] += 1

        # a mandate to vacate: move the line to the cheapest site with a slot
        for m in obs["mandates"]:
            if m["type"] != "vacate" or m["status"] != "announced":
                continue
            for l in obs["lines"]:
                if l["site"] == m["site"] and l["product"] == m["product"] and l["status"] != "moving_out":
                    options = [s for s in obs["sites"] if s != m["site"] and free_slot(s)]
                    if options:
                        actions["projects"].append({"type": "move_line", "line": l["id"],
                                                    "to": min(options, key=lambda s: obs["sites"][s]["wage_weekly"])})
                    elif not any(pr["type"] == "open_site" for pr in obs["projects"]):
                        closed = [s for s, v in obs["sites"].items() if not v["open"] and v["opening_week"] is None]
                        if closed:
                            actions["projects"].append({"type": "open_site", "site": closed[0]})
        return actions
