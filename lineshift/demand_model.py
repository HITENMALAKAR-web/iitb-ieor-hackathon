"""Optional demand model: week-to-week order patterns drawn from a table of item types.

Without a table the game uses its built-in scatter (scenario.generate). With one, every customer's demand
for a product is a bundle of part numbers, each drawn week by week from five numbers:

    p            share of weeks with an order
    mu, sigma    lognormal size of an order week (mean 1/p, so the item averages 1.0)
    s, phi       slow swings: a quarter's level moves by a factor with spread s and persistence phi

The bundle (a random number of items with random weights) gives an index around 1.0 that replaces the
built-in scatter; trend, market cycles, customer events and all else still come from the seed. The same
seed gives the same demand. The table is found through the environment variable LINESHIFT_DEMAND_ITEMS
or as data/demand_items.json next to this package:

    {"strength": [0.2, 0.7], "bundle": [3, 40], "products": {product: family}, "families": {family: [[p, mu, sigma, s, phi], ...]}}

strength scales the pattern: index = 1 + strength x (pattern - 1); 0 is flat, 1 is the full pattern. A
range [low, high] draws one strength per world from the seed, so some worlds are calm and some are rough, and
an agent has to read from its own order history which kind it is in.

Stored worlds. Instead of the table, the patterns can come ready-made from a pool of stored worlds, found
through LINESHIFT_DEMAND_WORLDS or as data/demand_worlds/ next to this package:

    demand_worlds/<pool>/manifest.json    {"n", "weeks", "scale", "keys": [[id, product], ...], "per_shard"}
    demand_worlds/<pool>/shard_0000.zip   one entry per world: its series as little-endian 16-bit integers

The seed picks one world of the pool and disguises it: the series of a product are dealt to the customers in
a new order and each starts at a different week, so a world seen before does not look the same again. Pools
by name: "public" comes with the team repository (practice and local play), the arena keeps "rated" for
rated matches, and "final" is kept for the final. A pool that is not there falls back to "public", then to
the table, then to the built-in scatter.
"""
import array
import json
import math
import os
import random
import sys
import zipfile

from .seeds import stream

QUARTER = 13
_cache = {}


def load_items(path=None):
    path = path or os.environ.get("LINESHIFT_DEMAND_ITEMS") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "demand_items.json")
    if path not in _cache:
        _cache[path] = json.load(open(path, encoding="utf-8")) if os.path.isfile(path) else None
    return _cache[path]


def _item(R, item, weeks):
    p, mu, sg, s, phi = item
    out = [0.0] * weeks
    sz = math.sqrt(math.log(1 + s * s)) if s > 0 else 0.0
    z = R.gauss(0, sz) if sz else 0.0
    step = sz * math.sqrt(max(0.0, 1 - phi * phi))
    lvl = 1.0
    for w in range(weeks):
        if w % QUARTER == 0:
            if sz:
                if w:
                    z = phi * z + R.gauss(0, step)
                lvl = math.exp(z - sz * sz / 2)
        pt = min(1.0, p * lvl)
        if R.random() < pt:
            out[w] = R.lognormvariate(mu, sg) * (p * lvl / pt)
    return out


def bundle(R, pool, weeks, sizes=(3, 40)):
    """One customer's index for one product: the weighted sum of k items, scaled so that it averages 1.0 in expectation."""
    k = int(round(math.exp(R.uniform(math.log(sizes[0]), math.log(sizes[1])))))
    tot, sw = [0.0] * weeks, 0.0
    for _ in range(k):
        wt = R.lognormvariate(0, 1.0)
        sw += wt
        for w, v in enumerate(_item(R, R.choice(pool), weeks)):
            if v:
                tot[w] += wt * v
    return [v / sw for v in tot]


def worlds_root():
    return os.environ.get("LINESHIFT_DEMAND_WORLDS") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "demand_worlds")


def load_pool(name, root=None):
    """The manifest of a stored pool (with its folder as "dir"), or None."""
    d = os.path.join(root or worlds_root(), name)
    if d not in _cache:
        m = None
        if os.path.isfile(os.path.join(d, "manifest.json")):
            m = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
            m["dir"] = d
        _cache[d] = m
    return _cache[d]


def pool_texture(seed, world, weeks, pool, index=None):
    """One stored world of the pool, picked and disguised by the seed, as a texture. index: play that world of the
    pool instead of the seed's pick (the arena plays each rated world once); the disguise still comes from the seed."""
    R = stream(seed, 2_147_483_629, 79)
    idx = R.randrange(pool["n"])
    if index is not None:
        idx = int(index) % pool["n"]
    per, n_w = pool["per_shard"], pool["weeks"]
    with zipfile.ZipFile(os.path.join(pool["dir"], f"shard_{idx // per:04d}.zip")) as z:
        raw = array.array("H")
        raw.frombytes(z.read(str(idx % per)))
    if sys.byteorder == "big":
        raw.byteswap()
    by_product = {}
    for i, (_, p) in enumerate(pool["keys"]):
        by_product.setdefault(p, []).append(i)
    for rows in by_product.values():
        R.shuffle(rows)
    used, tex, scale = {}, {}, float(pool["scale"])
    for group in ("customers", "prospects"):
        for cid in sorted(world.get(group, {})):
            tex[cid] = {}
            for p in sorted(world[group][cid]["demand"]):
                rows = by_product.get(p)
                if not rows:
                    continue
                i = rows[used.get(p, 0) % len(rows)]
                used[p] = used.get(p, 0) + 1
                start = R.randrange(n_w)
                tex[cid][p] = [raw[i * n_w + (start + w) % n_w] / scale for w in range(weeks)]
    return tex


def make_texture(seed, world, weeks, items=None, pool=None):
    """{customer or prospect id: {product: [index per week]}} for scenario.generate(texture=...), or None when there is
    neither a stored pool nor a table. pool: the pool's name (default: LINESHIFT_DEMAND_POOL, else "public")."""
    if items is None:
        pool, _, index = (pool or "").partition("#")         # "rated#1234": world 1234 of the rated pool
        for name in (pool or os.environ.get("LINESHIFT_DEMAND_POOL") or "public", "public"):
            stored = load_pool(name)
            if stored:
                return pool_texture(seed, world, weeks, stored, index=int(index) if index and name == pool else None)
    items = items if items is not None else load_items()
    if not items:
        return None
    R = stream(seed, 2_147_483_629, 71)
    strength = items.get("strength", 1.0)
    if isinstance(strength, (list, tuple)):     # its own draw, so the pattern of a seed does not depend on the range
        strength = stream(seed, 2_147_483_629, 73).uniform(float(strength[0]), float(strength[1]))
    strength = float(strength)
    sizes = tuple(items.get("bundle", (3, 40)))
    tex = {}
    for group in ("customers", "prospects"):
        for cid in sorted(world.get(group, {})):
            tex[cid] = {}
            for p in sorted(world[group][cid]["demand"]):
                pool = items["families"].get(items["products"].get(p))
                if pool:
                    tex[cid][p] = [round(max(0.0, 1 + strength * (v - 1)), 3) for v in bundle(R, pool, weeks, sizes)]
    return tex
