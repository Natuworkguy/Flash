# pylint: disable=C0114,C0115,C0116
"""How a head moves, made up: the turns headphones would report, in degrees a
second, for nods, shakes and everything else a head does all day. Every one is
made from a seed, so a run is the same each time, and with the noise, the
missing samples and the uneven clock real ones come with."""

import math
import random

OPENS = 4.0     # seconds in, when the question has been said

YES = ("one nod", "nods", "up first", "nods, walking", "rough nods")
NO = ("shake", "shake, walking", "rough shake")
OTHER = (
    "still", "walking", "running", "walking off", "look down at phone",
    "glance down", "glance down, walking", "glance aside",
    "both ways at a road", "talking", "coughing", "sneezing", "music",
    "head on one side", "head wobble", "looking around", "turning a chair",
    "sitting down", "earbud touched",
)


def _bump(t, at, long, size):
    """Out and back, in LONG seconds."""

    x = (t - at) / long
    return size * (1 - math.cos(2 * math.pi * x)) / 2 if 0 < x < 1 else 0.0


def _step(t, at, long, size):
    """There, and stays."""

    x = min(1.0, max(0.0, (t - at) / long))
    return size * (10 * x ** 3 - 15 * x ** 4 + 6 * x ** 5)


def _swing(t, at, speed, times, size):
    """From side to side, TIMES times, fading a little."""

    x = (t - at) * speed
    if not 0 < x < times:
        return 0.0
    ends = min(1.0, x * 2.5, (times - x) * 2.5)
    return size * math.sin(2 * math.pi * x) * ends * 0.87 ** x


class Head:
    def __init__(self, kind, seed, rate):
        self.r = random.Random(f"{kind}/{seed}/{rate}")
        self.rate = rate
        self.noise = self.r.uniform(0.3, 1.6)
        self.parts = []
        for axis in "pyr":      # nobody is quite still
            self.add(axis, self._sine(self.u(0.1, 0.7), self.u(0.15, 0.5)))

    def u(self, low, high):
        return self.r.uniform(low, high)

    def side(self):
        return self.r.choice((-1, 1))

    def _sine(self, size, speed):
        phase = self.u(0, 6)
        return lambda t: size * math.sin(2 * math.pi * speed * t + phase)

    def add(self, axis, f):
        self.parts.append((axis, f))

    def turn(self, axis, f, first=0.2, second=0.2):
        """F about AXIS, with some of it about the other two: no head turns
        about one axis alone, and no earbud sits quite straight."""

        self.add(axis, f)
        for other, most in zip([a for a in "pyr" if a != axis],
                               (first, second)):
            part = self.u(-most, most)
            self.add(other, lambda t, part=part: part * f(t))

    def walk(self, run=False, since=0.0):
        pace = self.u(2.5, 3.0) if run else self.u(1.6, 2.1)
        up = self.u(1.6, 3.4) if run else self.u(0.6, 2.0)
        for axis, size, beat in (("p", up, 1.0),
                                 ("y", up * self.u(0.8, 1.6), 0.5),
                                 ("r", up * self.u(0.3, 0.9), 0.5)):
            main = self._sine(size, pace * beat)
            over = self._sine(size / 4, pace * beat * 2)
            self.add(axis, lambda t, a=main, b=over: (
                a(t) + b(t) if t > since else 0.0))

    def samples(self, long):
        out, t, h = [], 0.0, 1e-3
        clock = 1000 + self.u(0, 500)
        while t < long:
            turns = {"p": 0.0, "y": 0.0, "r": 0.0}
            for axis, f in self.parts:
                turns[axis] += (f(t + h) - f(t - h)) / (2 * h)
            if self.r.random() > 0.01:
                out.append((clock + t, *(
                    v + self.r.gauss(0, self.noise)
                    for v in turns.values())))
            t += self.u(0.93, 1.07) / self.rate
        return clock + OPENS, out


def _nod(h, kind):
    at = OPENS + h.u(-0.2, 1.5)
    if "walking" in kind:
        h.walk()
    if kind == "rough nods":
        # Uneven: quick down and slower back, or not all the way, each dip
        # its own size, and a turn of the head in it.
        parts, start = [], at
        for _ in range(h.r.choice((1, 2, 2, 3))):
            size, down, up = h.u(7, 24), h.u(0.17, 0.38), h.u(0.2, 0.5)
            parts += [(start, down, -size),
                      (start + down, up, size * h.u(0.6, 1.1))]
            start += down + up + h.u(0, 0.12)
        h.turn("p", lambda t: sum(_step(t, *p) for p in parts), 0.35, 0.6)
        return
    if kind in ("one nod", "up first"):
        way = 1 if kind == "up first" else -1
        size, long, times, fade = way * h.u(10, 24), h.u(0.42, 0.72), 1, 1
    else:
        size = -(h.u(11, 22) if "walking" in kind else h.u(8, 20))
        long, times = 1 / h.u(1.5, 3.0), h.r.choice((2, 2, 3, 4))
        fade = h.u(0.72, 1)
    h.turn("p", lambda t: sum(
        _bump(t, at + i * long * 1.02, long, size * fade ** i)
        for i in range(times)), 0.18, 0.45)


def _shake(h, kind):
    at = OPENS + h.u(-0.2, 1.5)
    if "walking" in kind:
        h.walk()
    if kind == "rough shake":
        way = h.side()
        parts = [(at, h.u(0.15, 0.35), way * h.u(5, 16))]
        for _ in range(h.r.choice((2, 2, 3, 4))):
            way = -way
            parts.append((parts[-1][0] + parts[-1][1], h.u(0.2, 0.5),
                          way * h.u(12, 38)))
        h.turn("y", lambda t: sum(_step(t, *p) for p in parts), 0.35, 0.35)
        return
    size, speed = h.side() * h.u(9, 28), h.u(1.1, 2.6)
    times = h.r.choice((1.5, 2, 2, 2.5, 3))
    h.turn("y", lambda t: _swing(t, at, speed, times, size), 0.2, 0.25)


def _there_and_back(h, axis, size, long, rest, back=None):
    at = OPENS + h.u(-0.3, 2)
    back = back or long
    h.turn(axis, lambda t: (_step(t, at, long, size)
                            + _step(t, at + long + rest, back, -size)),
           0.25, 0.2)


def _other(h, kind):  # noqa: C901 -- one short branch for each thing done
    u, at = h.u, OPENS + h.u(-0.3, 2)
    if "walking" in kind and kind != "walking off":
        h.walk()
    if kind == "running":
        h.walk(run=True)
    elif kind == "walking off":
        h.walk(since=at)
    elif kind == "look down at phone":
        _there_and_back(h, "p", -u(18, 50), u(0.4, 0.9), u(0.6, 5))
    elif kind.startswith("glance down"):
        _there_and_back(h, "p", -u(12, 45), u(0.28, 0.5), u(0.25, 0.6),
                        u(0.28, 0.5))
    elif kind == "glance aside":
        _there_and_back(h, "y", h.side() * u(15, 70), u(0.28, 0.6),
                        u(0.2, 1.2), u(0.28, 0.6))
    elif kind == "both ways at a road":
        a, b, long, rest = u(45, 80), u(45, 80), u(0.5, 0.9), u(0.15, 0.8)
        way, second = h.side(), at + long + rest
        third = second + long * 1.6 + rest
        h.turn("y", lambda t: way * (
            _step(t, at, long, a) + _step(t, second, long * 1.6, -a - b)
            + _step(t, third, long, b)))
    elif kind == "talking":
        for _ in range(h.r.randint(8, 16)):
            p = (OPENS - 3 + u(0, 9), u(0.35, 1.4), h.side() * u(1.5, 5.5))
            h.add(h.r.choice("pppyyr"), lambda t, p=p: _bump(t, *p))
    elif kind == "coughing":
        for i in range(h.r.randint(1, 3)):
            times, long, size = h.r.randint(2, 4), u(0.11, 0.17), u(4, 11)
            start = at + i * u(0.8, 1.4)
            h.turn("p", lambda t, n=times, w=long, a=size, s=start: sum(
                _bump(t, s + k * (w + 0.06), w, -a) for k in range(n)),
                0.3, 0.3)
    elif kind == "sneezing":
        size, long, back = u(18, 40), u(0.2, 0.3), u(0.35, 0.5)
        h.turn("p", lambda t: (
            _step(t, at - 1.2, 1.0, 9) + _step(t, at, long / 2, -size - 9)
            + _step(t, at + long / 2 + 0.05, back, size)))
    elif kind == "music":
        speed, size = u(1.4, 2.4), u(4, 11)
        h.add("p", lambda t: -size * max(
            0.0, math.sin(2 * math.pi * speed * t)) ** 1.3)
    elif kind == "head on one side":
        _there_and_back(h, "r", h.side() * u(12, 30), u(0.35, 0.8), u(0, 2))
    elif kind == "head wobble":
        size, speed, times = u(6, 15), u(1.2, 2.4), h.r.choice((2, 3, 4))
        h.turn("r", lambda t: _swing(t, at, speed, times, size), 0.35, 0.5)
    elif kind == "looking around":
        for i in range(6):
            for axis, low, high in (("y", 10, 60), ("p", 3, 20)):
                p = (at + i * u(0.9, 1.6), u(0.4, 0.9),
                     h.side() * u(low, high))
                h.add(axis, lambda t, p=p: _step(t, *p))
    elif kind == "turning a chair":
        size, long = h.side() * u(60, 170), u(0.8, 2)
        h.add("y", lambda t: _step(t, at, long, size))
    elif kind == "sitting down":
        _there_and_back(h, "p", -u(15, 40), u(0.6, 1.1), 0.1)
    elif kind == "earbud touched":
        for _ in range(h.r.randint(4, 12)):
            for axis in "pyr":
                p = (at + u(0, 1.2), u(0.08, 0.3), u(-9, 9))
                h.add(axis, lambda t, p=p: _bump(t, *p))


def make(kind, seed, rate):
    """When the question had been said, and (seconds, up, left, to the side)
    for KIND at RATE samples a second."""

    h = Head(kind, seed, rate)
    if kind in YES:
        _nod(h, kind)
        return h.samples(8)
    if kind in NO:
        _shake(h, kind)
        return h.samples(8)
    _other(h, kind)
    return h.samples(11)
