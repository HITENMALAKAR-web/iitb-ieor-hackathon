"""Baseline policy: simple quarterly rules, no forecasting model, never builds or moves anything.

It is asked for a plan once a quarter and must survive the 13 weeks that follow without
seeing what happens in between. So it plans with buffers and standing rules:
- Production: make to order, plus a finished-stock buffer of two weeks of last quarter's demand.
- Materials: standing reorder rules. When stock plus open orders falls below (lead time + 3)
  weeks of expected use, the purchasing system orders up to (lead time + 7) weeks.
- People: hire up to the crews the lines need plus 5%, plus the resignations it expects over
  the coming quarter at the site's normal attrition rate.
- Quotes: accept a request for quotation if current capacity has 20% spare for every product.
- Priority: when stock is short, serve the largest customers first.
- Forecast: last quarter's average weekly orders, with a fixed +-15% band as P10 / P90 (scored in
  the skill profile, not in the score).
"""


class BaselineAgent:
    stock_weeks = 2.0        # finished-stock target, in weeks of last quarter's demand

    name = "baseline"

    def reset(self, info):
        self.info = info

    def demand(self, obs, weeks=13):
        """Average weekly demand per product over the last `weeks` weeks, active customers only."""
        P = self.info["products"]
        d = {p: 0.0 for p in P}
        for c in obs["customers"].values():
            if not c["active"]:
                continue
            for p, h in c["demand_history"].items():
                tail = h[-weeks:]
                if tail:
                    d[p] += sum(tail) / len(tail)
        return d

    def act(self, obs):
        P = self.info["products"]
        Q = obs["decision_weeks"]
        actions = {"produce": {}, "reorder": [], "hire": {}, "rfq": {}}
        demand = self.demand(obs)
        if obs["week"] == 0:  # no history yet: use the contract volumes
            demand = {p: sum(c["demand"].get(p, 0) for c in self.info["customers"].values()) for p in P}
        cap = {p: sum(s["capacity"].get(p, 0) for s in obs["sites"].values()) for p in P}

        use = {}
        for sid, s in obs["sites"].items():
            actions["produce"][sid] = {}
            for p, c in s["capacity"].items():
                share = c / cap[p] if cap[p] else 0
                actions["produce"][sid][p] = {"stock_target": round(demand[p] * share * self.stock_weeks, 1)}
                for m, b in P[p]["bom"].items():
                    use[(sid, m)] = use.get((sid, m), 0) + b * demand[p] * share * 1.05

        for sid, s in obs["sites"].items():
            if not s["open"]:
                continue
            for m in self.info["commodities"]:
                u = use.get((sid, m), 0)
                if u <= 0:
                    continue
                lead = obs["lead_weeks"][m]
                actions["reorder"].append({"site": sid, "commodity": m, "below": round(u * (lead + 3)), "up_to": round(u * (lead + 7))})
            expected_quits = s["headcount"] * self.info["sites"][sid]["attrition_annual"] * Q / 52
            gap = s["required_crew"] * 1.05 + expected_quits - (s["headcount"] - s["in_notice"] + s["pending_hires"])
            if gap > 0:
                actions["hire"][sid] = int(gap + 0.999)

        for r in obs["rfqs"]:
            ok = all(cap.get(p, 0) >= 1.2 * (demand[p] + q) for p, q in r["weekly_qty"].items())
            actions["rfq"][r["id"]] = "accept" if ok else "decline"
        # the forecast as a range: last quarter's average, with a fixed +-15% band nobody has checked
        actions["forecast"] = {p: {"p10": round(0.85 * v, 1), "p50": round(v, 1), "p90": round(1.15 * v, 1)}
                               for p, v in demand.items()}
        # when stock is short, protect the biggest active customers rather than letting everyone run late
        size = {cid: sum(sum(h[-13:]) * self.info["products"][p]["price"] for p, h in c["demand_history"].items())
                for cid, c in obs["customers"].items() if c["active"]}
        actions["priority"] = sorted(size, key=lambda cid: -size[cid])
        return actions


class IdleAgent:
    """Does nothing at all. Useful as a floor when calibrating."""
    name = "idle"

    def reset(self, info):
        pass

    def act(self, obs):
        return {}
