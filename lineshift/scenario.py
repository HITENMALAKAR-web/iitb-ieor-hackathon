"""Scenario generator.

A scenario is everything that happens *to* the company, fixed in advance by a seed:
demand, commodity prices, import duty, supplier lead times, labour market, wages,
disruptions, request-for-quotes and the news feed. Agents never see the scenario,
only the news and the market data the engine shows them week by week.

The draws are correlated on purpose:
- a strong rail year (high growth) tightens the labour market, which raises wage
  settlements and attrition;
- commodity shocks drag commercial-vehicle demand down for a few months;
- many real events are preceded by a rumour, early enough to act on; about one rumour in four never comes true.
"""
import math
import random

from .seeds import stream
from .world import week_date

# Weather in the inland towns: town -> (kind, wording for the news, month it can start in, chance a year, shortest and
# longest stop in weeks). Tuned so that, with the same agent running both companies of a duel, neither comes out ahead:
# these towns lie further from the customers than Faridabad, Pune and Chennai, and in return stop less often.
INLAND_WEATHER = {"SND": ("flood", "monsoon flooding", 7, 0.25, 1, 3),
                  "HSR": ("water shortage", "a water shortage", 4, 0.20, 1, 2),
                  "NGP": ("heat wave", "a heat wave", 5, 0.30, 1, 2)}

MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# Rumours: unconfirmed news that comes before some events. They come early enough to be read at a quarterly review
# before the event, and most, not all, come true. Shares are chances; leads are weeks before the event.
RUMOUR = {"market_told": 0.75, "market_lead": (14, 26), "market_false": 0.12,   # price moves; false ones per year
          "plant_notice": (14, 22), "plant_told": 0.6, "plant_lead": (8, 20), "plant_false": 0.06,   # rival plants
          "monsoon_told": 0.8, "monsoon_false": 0.15, "flood_heavy": 0.8, "flood_normal": 0.25}       # Chennai floods


def _news(week, kind, headline, body="", confidence="confirmed", **tags):
    return {"week": int(week), "kind": kind, "headline": headline, "body": body,
            "confidence": confidence, "tags": tags}


def _season(world, week, segment):
    m = week_date(world, week).month
    if segment == "rail":  # financial-year-end push, slow start of the year
        return {1: 1.12, 2: 1.15, 3: 1.18, 4: 0.90, 5: 0.94}.get(m, 1.0)
    return {6: 0.95, 7: 0.94, 10: 1.07, 11: 1.08}.get(m, 1.0)


def generate(seed, world, round_no=1, weeks=None, texture=None, pool=None):
    """texture: optional {customer or prospect id: {product: [weekly index around 1.0, ...]}}. Where given, it
    replaces the generated week-to-week scatter of that demand series; trend, market and events stay as generated,
    and so does everything else of the seed's scenario. Without one, the optional demand model supplies it
    (demand_model.py; pool names its stored pool of worlds)."""
    weeks = int(weeks or world.get("horizon_weeks", 1040))
    R = stream(seed, 1_000_003, round_no * 97)
    if texture is None:                     # optional fitted demand model (demand_model.py); None without its table
        from .demand_model import make_texture
        texture = make_texture(seed, world, weeks, pool=pool)
    years = max(1.0, weeks / 52)
    ny = int(math.ceil(weeks / 52)) + 1

    def rint(a, b):  # randint that tolerates short games
        return R.randint(a, max(a, b))
    news = []
    sites = list(world["sites"])
    existing = [s for s, v in world["sites"].items() if v["existing"]]

    # ---------- macro drivers ----------
    # rail market growth year by year: persistent around a long-run trend, with occasional downturn years
    rail_mu = R.gauss(0.055, 0.015)
    growth_y, g_prev = [], rail_mu + R.gauss(0, 0.04)
    for _ in range(ny):
        g = rail_mu + 0.6 * (g_prev - rail_mu) + R.gauss(0, 0.04)
        if R.random() < 0.08:
            g -= R.uniform(0.08, 0.15)
        growth_y.append(g)
        g_prev = g
    cv_trend_y = [0.035 + R.gauss(0, 0.02) for _ in range(ny)]
    tight_y = [max(0.0, g - 0.07) for g in growth_y]   # labour market heat follows the rail boom
    rail_growth = sum(growth_y[:int(years)]) / int(years)
    tightness = sum(tight_y[:int(years)]) / int(years)
    cv_amp = R.uniform(0.08, 0.28)
    cv_period = R.uniform(110, 200)
    cv_phase = R.uniform(0, 2 * math.pi)
    product_bias = {"FLK": 0.05, "PST": 0.02, "IPN": 0.0, "LGR": -0.03}

    # ---------- commodity prices (log mean-reverting with correlated noise and jumps) ----------
    com = world["commodities"]
    shocks = []
    for _ in range(_poisson(R, 0.55 * years)):
        c = R.choice(list(com))
        shocks.append({"commodity": c, "week": rint(6, weeks - 10),
                       "size": R.choice([-1, 1, 1]) * R.uniform(0.15, 0.40)})
    price = {}
    common = [R.gauss(0, 1) for _ in range(weeks)]
    for c, cfg in com.items():
        mu0 = math.log(cfg["base_price"])
        x = mu0
        rho = 0.6 if c in ("steel", "aluminium") else 0.2
        series = []
        for w in range(weeks):
            mu_w = mu0 + 0.04 * w / 52  # 4% annual inflation drift; shocks decay with a ~30-week half-life
            for s in shocks:
                if s["commodity"] == c and w >= s["week"]:
                    if w == s["week"]:
                        x += s["size"]
                    mu_w += s["size"] * (0.5 ** ((w - s["week"]) / 30))
            eps = rho * common[w] + math.sqrt(1 - rho * rho) * R.gauss(0, 1)
            x = x + 0.08 * (mu_w - x) + cfg["weekly_vol"] * eps
            series.append(round(math.exp(x), 2))
        price[c] = series
    for s in shocks:
        cname = com[s["commodity"]]["name"]
        up = s["size"] > 0
        hl = (f"{cname} prices jump {abs(s['size'])*100:.0f}% after supply squeeze" if up
              else f"{cname} prices slide {abs(s['size'])*100:.0f}% on weak global demand")
        news.append(_news(s["week"], "market", hl, commodity=s["commodity"]))
        if R.random() < RUMOUR["market_told"]:  # most shocks are talked about first, a quarter or two ahead:
            lead = rint(*RUMOUR["market_lead"])  # early enough to be read at a review before the move
            if s["week"] - lead >= 1:
                news.append(_news(s["week"] - lead, "market",
                                  f"Traders expect {cname.lower()} prices to {'rise' if up else 'fall'} sharply",
                                  "Unconfirmed market talk: expected within the next six months.", confidence="rumour",
                                  commodity=s["commodity"], direction="up" if up else "down"))
    for _ in range(_poisson(R, RUMOUR["market_false"] * years)):  # rumours that never happen
        c = R.choice(list(com))
        way = R.choice(["rise", "fall"])
        news.append(_news(rint(4, weeks - 4), "market",
                          f"Traders expect {com[c]['name'].lower()} prices to {way} sharply",
                          "Unconfirmed market talk: expected within the next six months.", confidence="rumour",
                          commodity=c, direction="up" if way == "rise" else "down"))

    # commodity shocks drag CV demand (customers delay truck purchases)
    cv_drag = [1.0] * weeks
    for s in shocks:
        if s["size"] > 0:
            for w in range(s["week"], min(weeks, s["week"] + 20)):
                cv_drag[w] *= 1 - 0.6 * s["size"] * (1 - (w - s["week"]) / 20)

    # ---------- import duty and supplier lead times ----------
    duty = {c: [0.10 if cfg["imported"] else 0.0] * weeks for c, cfg in com.items()}
    lead = {c: [cfg["lead_weeks"]] * weeks for c, cfg in com.items()}
    for w in range(weeks):
        d = week_date(world, w)
        if d.month == 2 and d.day <= 7 and R.random() < 0.6:   # union budget in the first week of February
            delta = R.choice([-0.05, 0.05, 0.10, 0.15])
            eff = w + 8
            for c, cfg in com.items():
                if cfg["imported"]:
                    new = min(0.30, max(0.0, duty[c][w] + delta))
                    for k in range(min(eff, weeks), weeks):
                        duty[c][k] = new
                    news.append(_news(w, "policy",
                                      f"Budget {'raises' if delta > 0 else 'cuts'} import duty on {cfg['name'].lower()}s to {new*100:.0f}%",
                                      f"Effective from week {eff}.", commodity=c, effective_week=eff))
    for _ in range(_poisson(R, 0.18 * years)):
        c = "electronics"
        w0 = rint(10, weeks - 30)
        extra, dur = rint(4, 8), rint(8, 16)
        for w in range(w0, min(weeks, w0 + dur)):
            lead[c][w] += extra
        news.append(_news(w0, "supply", f"Fire at a key module supplier: electronics lead times +{extra} weeks",
                          f"Expected to last about {dur} weeks.", commodity=c))

    # ---------- labour market and wages ----------
    labour = {s: [1.0 + 2.0 * tight_y[w // 52] for w in range(weeks)] for s in sites}
    wage_index = {s: [1.0] * weeks for s in sites}
    for _ in range(_poisson(R, 0.23 * years)):
        s = R.choice(sites)
        ann = rint(8, weeks - 60)
        start, dur = ann + rint(*RUMOUR["plant_notice"]), rint(30, 50)   # announced more than a quarter ahead
        for w in range(start, min(weeks, start + dur)):
            labour[s][w] *= 1.8
        news.append(_news(ann, "labour", f"Rival manufacturer to open a large plant near {world['sites'][s]['name']}",
                          f"Hiring expected to start around week {start}; skilled workers may be poached.", site=s))
        if R.random() < RUMOUR["plant_told"]:   # and often talked about before it is announced
            talk = ann - rint(*RUMOUR["plant_lead"])
            if talk >= 1:
                news.append(_news(talk, "labour", f"Talk of a new auto-parts plant near {world['sites'][s]['name']}",
                                  "Unconfirmed.", confidence="rumour", site=s))
    for _ in range(_poisson(R, RUMOUR["plant_false"] * years)):  # false labour rumours
        s = R.choice(sites)
        news.append(_news(rint(8, weeks - 8), "labour",
                          f"Talk of a new auto-parts plant near {world['sites'][s]['name']}",
                          "Unconfirmed.", confidence="rumour", site=s))
    for s in sites:
        idx = 1.0
        for w in range(weeks):
            d = week_date(world, w)
            if d.month == 4 and d.day <= 7 and w > 0:
                raise_ = 0.05 + 0.4 * tight_y[w // 52] + R.gauss(0, 0.01)
                idx *= 1 + raise_
                if s in existing:
                    news.append(_news(w, "labour", f"{world['sites'][s]['name']}: annual wage settlement +{raise_*100:.1f}%", site=s))
            wage_index[s][w] = round(idx, 4)

    # ---------- disruptions ----------
    disruptions = []
    for w in range(weeks):
        d = week_date(world, w)
        if d.month == 7 and d.day <= 7:     # the long-range forecast for the north-east monsoon, three months ahead
            heavy = R.random() < 0.5         # it is right more often than not, and a flood can still come unannounced
            told = R.random() < (RUMOUR["monsoon_told"] if heavy else RUMOUR["monsoon_false"])
            flood = R.random() < (RUMOUR["flood_heavy"] if heavy else RUMOUR["flood_normal"])
            first, dur = rint(2, 9), rint(2, 5)
            if told:
                news.append(_news(w, "disruption", "Weather office long-range forecast: a heavy north-east monsoon for Tamil Nadu",
                                  "Coastal plants may face flooding in October to December.", confidence="rumour", site="CHN"))
            if flood:
                start = w + 13 + first       # the first week of October, plus 2 to 9 weeks
                disruptions.append({"site": "CHN", "kind": "flood", "start": start, "end": start + dur})
        if d.month == 11 and d.day <= 7 and R.random() < 0.4:
            start = w + rint(0, 3)
            disruptions.append({"site": "FBD", "kind": "air-quality ban", "start": start, "end": start + rint(1, 3)})
        if "VZG" in world["sites"] and d.month == 11 and d.day <= 7 and R.random() < 0.3:   # Bay of Bengal cyclone
            start = w + rint(0, 4)
            disruptions.append({"site": "VZG", "kind": "cyclone", "start": start, "end": start + rint(1, 3)})
        if d.month == 7 and d.day <= 7 and R.random() < 0.35:
            start = w + rint(0, 6)
            disruptions.append({"site": "PUN", "kind": "landslide", "start": start, "end": start + rint(2, 4)})
    # The inland towns: milder and rarer than the coast and the north (see INLAND_WEATHER). Drawn from their own
    # random stream, so the rest of a seed's scenario is the same with or without them.
    R2 = stream(seed, 1_000_003, round_no * 97 + 55)
    for w in range(weeks):
        d = week_date(world, w)
        for sid, (kind, _why, month, chance, lo, hi) in INLAND_WEATHER.items():
            if sid in world["sites"] and d.month == month and d.day <= 7 and R2.random() < chance:
                start = w + R2.randint(0, 5)
                disruptions.append({"site": sid, "kind": kind, "start": start, "end": start + R2.randint(lo, hi)})
    disruptions.sort(key=lambda x: x["start"])
    for dsr in disruptions:
        why = {"CHN": "flooding", "FBD": "an air-quality construction and industry ban", "PUN": "landslides cutting road access",
               "VZG": "a cyclone", **{k: v[1] for k, v in INLAND_WEATHER.items()}}.get(dsr["site"], "severe weather")
        news.append(_news(dsr["start"], "disruption",
                          f"{world['sites'][dsr['site']]['name']} plant stopped by {why}",
                          f"Expected back in week {dsr['end']}.", site=dsr["site"]))

    # ---------- line breakdowns: a major equipment failure stops the lines of one product at one plant ----------
    # Drawn for plant/product pairs, mostly the starting ones. The engine reports one only if such a line
    # exists when it strikes (so lines you build later can fail too), and only at the next quarterly review.
    breakdowns = []
    pairs0 = sorted({(ln["site"], ln["product"]) for ln in world["initial_lines"]})
    pairs_all = [(s, p) for s in sites for p in world["products"]]
    for _ in range(_poisson(R, 0.5 * years)):
        s, p = R.choice(pairs0) if R.random() < 0.7 else R.choice(pairs_all)
        for _try in range(5):
            start, dur = rint(30, weeks - 10), rint(3, 6)  # never in the first 30 weeks: time to build buffers
            if not any(b["site"] == s and b["product"] == p and start < b["end"] + 4 and b["start"] < start + dur + 4 for b in breakdowns):
                breakdowns.append({"line": None, "site": s, "product": p, "start": start, "end": start + dur})
                break

    # ---------- product demand multipliers ----------
    product_mult = {}
    for p, cfg in world["products"].items():
        seg = cfg["segment"]
        bias = product_bias.get(p, 0) * 0.5 + R.gauss(0, 0.015)
        series, level = [], 1.0
        for w in range(weeks):
            g = (growth_y[w // 52] + bias) if seg == "rail" else cv_trend_y[w // 52]
            level *= (1 + g) ** (1 / 52)
            m = level * _season(world, w, seg)
            if seg == "cv":
                m *= (1 + cv_amp * math.sin(2 * math.pi * w / cv_period + cv_phase)) * cv_drag[w]
            series.append(m)
        product_mult[p] = series

    # ---------- customers ----------
    def customer_series(cust, start_week=0, extra_events=True, cid=""):
        tex_c = (texture or {}).get(cid) or {}
        mult = [1.0] * weeks
        if extra_events:
            for _ in range(_poisson(R, 0.08 * years)):
                e = rint(20, weeks - 20)
                size = R.uniform(0.2, 0.5)
                for w in range(e, weeks):
                    mult[w] *= 1 + size
                ann = max(1, e - rint(8, 16))
                news.append(_news(ann, "customer", f"{cust['name']} wins a large programme; volumes to rise ~{size*100:.0f}%",
                                  f"Call-offs expected from week {e}.", customer=cid))
            for _ in range(_poisson(R, 0.06 * years)):
                e = rint(20, weeks - 20)
                size = R.uniform(0.2, 0.4)
                for w in range(e, weeks):
                    mult[w] *= 1 - size
                if R.random() < 0.6:
                    news.append(_news(max(1, e - rint(2, 6)), "customer",
                                      f"{cust['name']} cuts production plans by ~{size*100:.0f}%", customer=cid))
        demand = {}
        for p, base in cust["demand"].items():
            x, out = 0.0, []
            sigma = 0.12 if cust["segment"] == "cv" else 0.18
            for w in range(weeks):
                x = 0.6 * x + R.gauss(0, sigma)
                if w < start_week:
                    out.append(0)
                    continue
                tex = tex_c.get(p)
                q = base * product_mult[p][w] * mult[w] * (tex[w % len(tex)] if tex else math.exp(x - sigma * sigma / 2))
                out.append(int(q) + (1 if R.random() < q - int(q) else 0))
            demand[p] = out
        return demand

    demand = {cid: customer_series(c, cid=cid) for cid, c in world["customers"].items()}

    # ---------- requests for quotation ----------
    rfqs = []
    prospects = list(world["prospects"])
    R.shuffle(prospects)
    for i, pid in enumerate(prospects[:min(len(prospects), 2 + _poisson(R, 2.0))]):
        pr = world["prospects"][pid]
        offered = rint(6, weeks - 40)
        window = max(4, world.get("decision_weeks", 13))   # open long enough to reach one quarterly review
        start = offered + window + rint(6, 18)
        scale = R.uniform(0.7, 1.4)
        cust = dict(pr)
        cust["demand"] = {p: q * scale for p, q in pr["demand"].items()}
        rid = f"RFQ{i+1:02d}"
        rfqs.append({"id": rid, "prospect": pid, "name": pr["name"], "segment": pr["segment"],
                     "offered_week": offered, "deadline_week": offered + window, "start_week": start,
                     "price_factor": round(R.uniform(0.92, 1.08), 3),
                     "weekly_qty": {p: round(q, 1) for p, q in cust["demand"].items()},
                     "demand": customer_series(cust, start_week=start, extra_events=False, cid=pid)})
        news.append(_news(offered, "rfq", f"{pr['name']} invites bids (respond by week {offered+window})",
                          "Volumes: " + ", ".join(f"{p} {q:.0f}/wk" for p, q in cust["demand"].items())
                          + f"; supply from week {start}; price {rfqs[-1]['price_factor']*100:.0f}% of list.",
                          rfq=rid))

    # ---------- round-2 mandate ----------
    mandates = []
    if round_no >= 2:
        ann = rint(40, 70)
        by = ann + rint(40, 52)
        mandates.append({"id": "M01", "type": "vacate", "site": "FBD", "product": "MRB", "announced_week": ann,
                         "by_week": by, "fine": 250_000_000})
        news.append(_news(ann, "policy", "Faridabad: landlord will not renew the lease on the pressing shop",
                          f"The MRB line must leave Faridabad by week {by}. After that the line is shut and a "
                          f"penalty of 25 crore applies.", site="FBD", product="MRB", mandate="M01"))

    news.sort(key=lambda n: n["week"])
    return {"seed": seed, "round": round_no, "weeks": weeks,
            "drivers": {"rail_growth": rail_growth, "tightness": tightness, "cv_amp": cv_amp},
            "price": price, "duty": duty, "lead": lead, "labour": labour, "wage_index": wage_index,
            "disruptions": disruptions, "breakdowns": breakdowns, "product_mult": product_mult, "demand": demand,
            "rfqs": rfqs, "mandates": mandates, "news": news}


def _poisson(R, lam):
    k, p, L = 0, 1.0, math.exp(-lam)
    while True:
        p *= R.random()
        if p < L:
            return k
        k += 1
