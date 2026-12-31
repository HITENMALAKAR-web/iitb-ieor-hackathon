"""Your LineShift agent. Start here.

Everything is wired up: this file already plays a full 20-year game, exactly like the baseline.
To improve it, change one of the five functions marked IMPROVE ME, run a duel against the
baseline (see starter.ipynb or README.md), and keep what wins.

    1. forecast()     how many units per week customers will order next quarter, as a range
    2. stock()        how many finished units each plant keeps ready
    3. purchasing()   when to reorder steel, aluminium and electronics, and how much
    4. hiring()       how many people each plant hires
    5. capacity()     when to build, move or close lines and plants (the baseline never does)

act() collects the five answers into the plan the simulator runs for the next 13 weeks. You may
change the rest of this file too, and what act() does: for example to use overtime or a wage premium. Keep the
class Agent and its methods reset() and act(). Everything a plan can contain is in docs/GAME.md.

Rules for the repository:
- `agent.py` at the top level with a class `Agent` (methods `reset(info)` and `act(obs)`).
- Optional `requirements.txt` with packages from the allowed list only (numpy, scipy, pandas,
  scikit-learn, statsmodels, pulp, ortools, networkx), optionally pinned with ==.
- Other files (models, data you computed) may sit next to agent.py; read them relative to this file.
- On the server (verification and final): no network access, no writing outside /tmp, 2 GB memory, 1 CPU,
  30 seconds per quarterly decision. Check with: python -m lineshift check .
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))


class Agent:
    name = "my_team"

    def reset(self, info):
        """Called once before the game: products, bills of materials, sites, customers."""
        self.info = info
        self.P = info["products"]
        # e.g. load a model trained offline: open(os.path.join(HERE, "model.json"))

    # ------------------------------------------------------------ IMPROVE ME 1: forecasting
    def forecast(self, obs):
        """Expected orders per product, units per week over the coming quarter, as an 80% range.

        Baseline: last quarter's average weekly orders, with a fixed +-15% band.
        Ideas: remove the season (rail peaks January to March), add the trend, use the news,
        size the band from your own past errors.
        """
        if obs["week"] == 0:   # no history yet: use the contract volumes
            mid = {p: sum(c["demand"].get(p, 0) for c in self.info["customers"].values()) for p in self.P}
        else:
            mid = {p: 0.0 for p in self.P}
            for c in obs["customers"].values():
                if c["active"]:
                    for p, h in c["demand_history"].items():
                        if h[-13:]:
                            mid[p] += sum(h[-13:]) / len(h[-13:])
        return {p: {"p10": 0.85 * v, "p50": v, "p90": 1.15 * v} for p, v in mid.items()}

    # ------------------------------------------------------------ IMPROVE ME 2: stock buffers
    def stock(self, obs, fc):
        """Finished units each plant keeps ready, per product: {site: {product: units}}.

        The plants always make what customers ordered; this is the extra buffer on top.
        Baseline: two weeks of expected orders, split by each plant's share of capacity.
        Ideas: size it from the gap between p50 and p90; more before the peak, less after it.
        """
        cap = self._capacity_by_product(obs)
        out = {}
        for sid, s in obs["sites"].items():
            out[sid] = {p: 2 * fc[p]["p50"] * (c / cap[p] if cap[p] else 0) for p, c in s["capacity"].items()}
        return out

    # ------------------------------------------------------------ IMPROVE ME 3: purchasing
    def purchasing(self, obs, fc):
        """Standing (s, S) reorder rules: when stock + orders at a plant falls below s, order up to S.

        Returns a list of {"site", "commodity", "below": s, "up_to": S} in kg (units for electronics).
        Baseline: s = (lead time + 3 weeks) of use, S = (lead time + 7 weeks) of use.
        Ideas: size s from the high end of the forecast; buy ahead of rumoured price rises or duty hikes.
        """
        cap = self._capacity_by_product(obs)
        rules = []
        for sid, s in obs["sites"].items():
            if not s["open"]:
                continue
            for m in self.info["commodities"]:
                use = sum(self.P[p]["bom"].get(m, 0) * fc[p]["p50"] * (c / cap[p] if cap[p] else 0) * 1.05
                          for p, c in s["capacity"].items())
                if use > 0:
                    lead = obs["lead_weeks"][m]
                    rules.append({"site": sid, "commodity": m, "below": round(use * (lead + 3)), "up_to": round(use * (lead + 7))})
        return rules

    # ------------------------------------------------------------ IMPROVE ME 4: people
    def hiring(self, obs, fc):
        """New hires per plant: {site: n}. Hires arrive after 3 weeks and need 16 weeks to reach full speed.

        Baseline: the crews the lines need + 5%, plus the resignations expected this quarter.
        Ideas: hire ahead of new lines; use transfers, overtime or a wage premium (see docs/GAME.md).
        """
        out = {}
        for sid, s in obs["sites"].items():
            if not s["open"]:
                continue
            quits = s["headcount"] * self.info["sites"][sid]["attrition_annual"] * obs["decision_weeks"] / 52
            gap = s["required_crew"] * 1.05 + quits - (s["headcount"] - s["in_notice"] + s["pending_hires"])
            if gap > 0:
                out[sid] = int(gap + 0.999)
        return out

    # ------------------------------------------------------------ IMPROVE ME 5: lines and plants
    def capacity(self, obs, fc):
        """Projects to start this quarter: add, move or close lines; open or close plants (see docs/GAME.md).

        Baseline: none, ever. It is the biggest gap: a line takes 12-20 weeks to build plus ramp-up,
        so it has to be ordered well before the forecast says it is needed.
        Example: [{"type": "add_line", "site": "CHN", "product": "MRB"}]
        """
        return []

    # ------------------------------------------------------------ the plan (you may change this too)
    def act(self, obs):
        fc = self.forecast(obs)
        plan = {
            "forecast": {p: {k: round(v, 1) for k, v in r.items()} for p, r in fc.items()},
            "produce": {sid: {p: {"stock_target": round(v, 1)} for p, v in per.items()} for sid, per in self.stock(obs, fc).items()},
            "reorder": self.purchasing(obs, fc),
            "hire": self.hiring(obs, fc),
            "projects": self.capacity(obs, fc),
            "rfq": self.tenders(obs, fc),
            "priority": self.priority(obs),
        }
        # more is possible (see docs/GAME.md), e.g. overtime for every plant: plan["overtime"] = {sid: 0.1 for sid in obs["sites"]}
        # the two companies you play start with different plants open, so take the plant names from obs["sites"]
        return plan

    # ------------------------------------------------------------ smaller decisions you may also change
    def tenders(self, obs, fc):
        """Accept a new customer's tender if capacity is 20% above expected orders plus the new volume."""
        cap = self._capacity_by_product(obs)
        return {r["id"]: ("accept" if all(cap.get(p, 0) >= 1.2 * (fc.get(p, {"p50": 0})["p50"] + q) for p, q in r["weekly_qty"].items())
                          else "decline") for r in obs["rfqs"]}

    def priority(self, obs):
        """When stock is short, serve the biggest active customers first."""
        size = {cid: sum(sum(h[-13:]) * self.P[p]["price"] for p, h in c["demand_history"].items())
                for cid, c in obs["customers"].items() if c["active"]}
        return sorted(size, key=lambda cid: -size[cid])

    def _capacity_by_product(self, obs):
        return {p: sum(s["capacity"].get(p, 0) for s in obs["sites"].values()) for p in self.P}
