"""Random streams of a game. Every part of a scenario draws from its own stream, all derived from the game's seed.

Small seeds (anything a person types: 7, 42, 2024) keep the plain arithmetic they always had, so those games
do not change. The arena's hidden seeds are 256-bit numbers; for them each stream is keyed by a hash, so what
an agent sees of one stream (its starting cash, say) tells it nothing about the seed or about any other stream.
"""
import random

SMALL = 2 ** 63


def key(seed, mult, add):
    """What to seed a stream's random.Random with."""
    if -SMALL < seed < SMALL:
        return seed * mult + add
    return f"{seed}:{mult}:{add}"       # random.Random hashes a string seed with SHA-512


def stream(seed, mult, add):
    return random.Random(key(seed, mult, add))
