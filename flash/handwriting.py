"""Handwriting: text written as pen strokes, the way a person writes it.

Each letter comes from a single-stroke font (Dr. A. V. Hershey's, drawn for
the U.S. National Bureau of Standards and in the public domain; the
simplex sans, as published in the Hershey Fonts package, MIT), then moved
the way a hand moves it: a slant, a baseline that drifts, letters that
lean and vary in size, and strokes that wobble a little. The same text and
seed always give the same strokes, so a board drawn again looks the same.

The strokes are lists of [x, y] points in points (1/72 inch), y down, with
the baseline at y 0. Clients only draw them, in order, at pen speed.
"""

from __future__ import annotations

import contextvars
import math
import random
import unicodedata
import zlib
from collections.abc import Iterable

# One line per character from " " (32) to "~" and DEL (127): 5 characters
# of glyph number, 3 of point count, then the left and right edges and the
# points, two letters each (a letter less "R" is the coordinate), " R"
# lifting the pen.
_DATA = (
    "12345  1JZ",
    "12345  9MWRFRT RRYQZR[SZRY",
    "12345  6JZNFNM RVFVM",
    "12345 12H]SBLb RYBRb RLOZO RKUYU",
    "12345 27H\\PBP_ RTBT_ RYIWGTFPFMGKIKKLMMNOOUQWRXSYUYXWZT[P[MZKX",
    "12345 32F^[FI[ RNFPHPJOLMMKMIKIIJGLFNFPGSHVHYG[F RWTUUTWTYV[X[ZZ[X[VYTWT",
    "12345 35E_\\O\\N[MZMYNXPVUTXRZP[L[JZIYHWHUISJRQNRMSKSIRGPFNGMIMKNNPQUXWZY"
    "[[[\\Z\\Y",
    "12345  8MWRHQGRFSGSIRKQL",
    "12345 11KYVBTDRGPKOPOTPYR]T`Vb",
    "12345 11KYNBPDRGTKUPUTTYR]P`Nb",
    "12345  9JZRLRX RMOWU RWOMU",
    "12345  6E_RIR[ RIR[R",
    "12345  8NVSWRXQWRVSWSYQ[",
    "12345  3E_IR[R",
    "12345  6NVRVQWRXSWRV",
    "12345  3G][BIb",
    "12345 18H\\QFNGLJKOKRLWNZQ[S[VZXWYRYOXJVGSFQF",
    "12345  5H\\NJPISFS[",
    "12345 15H\\LKLJMHNGPFTFVGWHXJXLWNUQK[Y[",
    "12345 16H\\MFXFRNUNWOXPYSYUXXVZS[P[MZLYKW",
    "12345  7H\\UFKTZT RUFU[",
    "12345 18H\\WFMFLOMNPMSMVNXPYSYUXXVZS[P[MZLYKW",
    "12345 24H\\XIWGTFRFOGMJLOLTMXOZR[S[VZXXYUYTXQVOSNRNOOMQLT",
    "12345  6H\\YFO[ RKFYF",
    "12345 30H\\PFMGLILKMMONSOVPXRYTYWXYWZT[P[MZLYKWKTLRNPQOUNWMXKXIWGTFPF",
    "12345 24H\\XMWPURRSQSNRLPKMKLLINGQFRFUGWIXMXRWWUZR[P[MZLX",
    "12345 12NVROQPRQSPRO RRVQWRXSWRV",
    "12345 14NVROQPRQSPRO RSWRXQWRVSWSYQ[",
    "12345  4F^ZIJRZ[",
    "12345  6E_IO[O RIU[U",
    "12345  4F^JIZRJ[",
    "12345 21I[LKLJMHNGPFTFVGWHXJXLWNVORQRT RRYQZR[SZRY",
    "12345 56E`WNVLTKQKOLNMMPMSNUPVSVUUVS RQKOMNPNSOUPV "
    "RWKVSVUXVZV\\T]Q]O\\L[JYHWGTFQFNGLHJJILHOHRIUJWLYNZQ[T[WZYYZX RXKWSWUXV",
    "12345  9I[RFJ[ RRFZ[ RMTWT",
    "12345 24G\\KFK[ RKFTFWGXHYJYLXNWOTP RKPTPWQXRYTYWXYWZT[K[",
    "12345 19H]ZKYIWGUFQFOGMILKKNKSLVMXOZQ[U[WZYXZV",
    "12345 16G\\KFK[ RKFRFUGWIXKYNYSXVWXUZR[K[",
    "12345 12H[LFL[ RLFYF RLPTP RL[Y[",
    "12345  9HZLFL[ RLFYF RLPTP",
    "12345 23H]ZKYIWGUFQFOGMILKKNKSLVMXOZQ[U[WZYXZVZS RUSZS",
    "12345  9G]KFK[ RYFY[ RKPYP",
    "12345  3NVRFR[",
    "12345 11JZVFVVUYTZR[P[NZMYLVLT",
    "12345  9G\\KFK[ RYFKT RPOY[",
    "12345  6HYLFL[ RL[X[",
    "12345 12F^JFJ[ RJFR[ RZFR[ RZFZ[",
    "12345  9G]KFK[ RKFY[ RYFY[",
    "12345 22G]PFNGLIKKJNJSKVLXNZP[T[VZXXYVZSZNYKXIVGTFPF",
    "12345 14G\\KFK[ RKFTFWGXHYJYMXOWPTQKQ",
    "12345 25G]PFNGLIKKJNJSKVLXNZP[T[VZXXYVZSZNYKXIVGTFPF RSWY]",
    "12345 17G\\KFK[ RKFTFWGXHYJYLXNWOTPKP RRPY[",
    "12345 21H\\YIWGTFPFMGKIKKLMMNOOUQWRXSYUYXWZT[P[MZKX",
    "12345  6JZRFR[ RKFYF",
    "12345 11G]KFKULXNZQ[S[VZXXYUYF",
    "12345  6I[JFR[ RZFR[",
    "12345 12F^HFM[ RRFM[ RRFW[ R\\FW[",
    "12345  6H\\KFY[ RYFK[",
    "12345  7I[JFRPR[ RZFRP",
    "12345  9H\\YFK[ RKFYF RK[Y[",
    "12345 12KYOBOb RPBPb ROBVB RObVb",
    "12345  3KYKFY^",
    "12345 12KYTBTb RUBUb RNBUB RNbUb",
    "12345  6JZRDJR RRDZR",
    "12345  3I[Ib[b",
    "12345  8NVSKQMQORPSORNQO",
    "12345 18I\\XMX[ RXPVNTMQMONMPLSLUMXOZQ[T[VZXX",
    "12345 18H[LFL[ RLPNNPMSMUNWPXSXUWXUZS[P[NZLX",
    "12345 15I[XPVNTMQMONMPLSLUMXOZQ[T[VZXX",
    "12345 18I\\XFX[ RXPVNTMQMONMPLSLUMXOZQ[T[VZXX",
    "12345 18I[LSXSXQWOVNTMQMONMPLSLUMXOZQ[T[VZXX",
    "12345  9MYWFUFSGRJR[ ROMVM",
    "12345 23I\\XMX]W`VaTbQbOa RXPVNTMQMONMPLSLUMXOZQ[T[VZXX",
    "12345 11I\\MFM[ RMQPNRMUMWNXQX[",
    "12345  9NVQFRGSFREQF RRMR[",
    "12345 12MWRFSGTFSERF RSMS^RaPbNb",
    "12345  9IZMFM[ RWMMW RQSX[",
    "12345  3NVRFR[",
    "12345 19CaGMG[ RGQJNLMOMQNRQR[ RRQUNWMZM\\N]Q][",
    "12345 11I\\MMM[ RMQPNRMUMWNXQX[",
    "12345 18I\\QMONMPLSLUMXOZQ[T[VZXXYUYSXPVNTMQM",
    "12345 18H[LMLb RLPNNPMSMUNWPXSXUWXUZS[P[NZLX",
    "12345 18I\\XMXb RXPVNTMQMONMPLSLUMXOZQ[T[VZXX",
    "12345  9KXOMO[ ROSPPRNTMWM",
    "12345 18J[XPWNTMQMNNMPNRPSUTWUXWXXWZT[Q[NZMX",
    "12345  9MYRFRWSZU[W[ ROMVM",
    "12345 11I\\MMMWNZP[S[UZXW RXMX[",
    "12345  6JZLMR[ RXMR[",
    "12345 12G]JMN[ RRMN[ RRMV[ RZMV[",
    "12345  6J[MMX[ RXMM[",
    "12345 10JZLMR[ RXMR[P_NaLbKb",
    "12345  9J[XMM[ RMMXM RM[X[",
    "12345 40KYTBRCQDPFPHQJRKSMSOQQ RRCQEQGRISJTLTNSPORSTTVTXSZR[Q]Q_Ra "
    "RQSSUSWRYQZP\\P^Q`RaTb",
    "12345  3NVRBRb",
    "12345 40KYPBRCSDTFTHSJRKQMQOSQ RRCSESGRIQJPLPNQPURQTPVPXQZR[S]S_Ra "
    "RSSQUQWRYSZT\\T^S`RaPb",
    "12345 24F^IUISJPLONOPPTSVTXTZS[Q RISJQLPNPPQTTVUXUZT[Q[O",
    "12345 "
    "35JZJFJ[K[KFLFL[M[MFNFN[O[OFPFP[Q[QFRFR[S[SFTFT[U[UFVFV[W[WFXFX[Y[YFZFZ[",
)

# Where the font's lines are, in its own units: cap height above the
# baseline, and how far a descender goes below it.
_CAP = 21.0
_BASE = 9.0


def _parse() -> dict[str, tuple[int, int, list[list[tuple[int, int]]]]]:
    glyphs = {}
    for i, line in enumerate(_DATA):
        body = line[8:]
        left, right = ord(body[0]) - 82, ord(body[1]) - 82
        strokes: list[list[tuple[int, int]]] = []
        point: list[tuple[int, int]] = []
        for k in range(2, len(body) - 1, 2):
            pair = body[k:k + 2]
            if pair == " R":
                if point:
                    strokes.append(point)
                    point = []
                continue
            point.append((ord(pair[0]) - 82, ord(pair[1]) - 82 - int(_BASE)))
        if point:
            strokes.append(point)
        glyphs[chr(32 + i)] = (left, right, strokes)
    return glyphs


_GLYPHS = _parse()


def _dot(cx: float, cy: float, r: float) -> list[tuple[float, float]]:
    return [(round(cx + r * math.cos(k * math.pi / 4), 1),
             round(cy + r * math.sin(k * math.pi / 4), 1)) for k in range(9)]


# Symbols the font lacks, drawn in its own units (baseline at 0, capitals
# 21 tall, y up negative), so "Flash -> brain" and "Flash \u00b7 brain" are
# written, never a "?".
_GLYPHS.update(
    {
        "\u2192": (
            -13,
            13,
            [[(-9, -9), (9, -9)], [(4, -13), (9, -9), (4, -5)]],
        ),
        "\u2190": (
            -13,
            13,
            [[(9, -9), (-9, -9)], [(-4, -13), (-9, -9), (-4, -5)]],
        ),
        "\u2194": (
            -14,
            14,
            [
                [(-10, -9), (10, -9)],
                [(5, -13), (10, -9), (5, -5)],
                [(-5, -13), (-10, -9), (-5, -5)],
            ],
        ),
        "\u2191": (
            -8,
            8,
            [[(0, 0), (0, -19)], [(-4, -14), (0, -19), (4, -14)]],
        ),
        "\u2193": (-8, 8, [[(0, -19), (0, 0)], [(-4, -5), (0, 0), (4, -5)]]),
        "\u21d2": (
            -13,
            13,
            [
                [(-9, -11), (6, -11)],
                [(-9, -7), (6, -7)],
                [(3, -14), (9, -9), (3, -4)],
            ],
        ),
        "\u00b7": (-4, 4, [_dot(0, -9, 1.2)]),
        "\u2022": (-6, 6, [_dot(0, -9, 2.4), _dot(0, -9, 1.2)]),
        "\u00d7": (-8, 8, [[(-5, -14), (5, -4)], [(5, -14), (-5, -4)]]),
        "\u00f7": (
            -10,
            10,
            [[(-7, -9), (7, -9)], _dot(0, -14, 1), _dot(0, -4, 1)],
        ),
        "\u00b0": (-5, 5, [_dot(0, -18, 2.6)]),
        "\u2713": (-9, 9, [[(-6, -9), (-2, -4), (7, -17)]]),
        "\u2717": (-8, 8, [[(-5, -15), (5, -3)], [(5, -15), (-5, -3)]]),
        "\u2248": (
            -11,
            11,
            [
                [(-7, -11), (-4, -13), (0, -11), (4, -9), (7, -11)],
                [(-7, -6), (-4, -8), (0, -6), (4, -4), (7, -6)],
            ],
        ),
        "\u2264": (
            -12,
            12,
            [[(8, -18), (-8, -11), (8, -4)], [(-8, 0), (8, 0)]],
        ),
        "\u2265": (
            -12,
            12,
            [[(-8, -18), (8, -11), (-8, -4)], [(-8, 0), (8, 0)]],
        ),
        "\u2260": (
            -12,
            12,
            [[(-8, -11), (8, -11)], [(-8, -6), (8, -6)], [(4, -16), (-4, -1)]],
        ),
        "\u00b1": (
            -12,
            12,
            [[(0, -18), (0, -6)], [(-8, -12), (8, -12)], [(-8, -1), (8, -1)]],
        ),
        "\u2014": (-16, 16, [[(-13, -9), (13, -9)]]),
        "\u2013": (-11, 11, [[(-8, -9), (8, -9)]]),
    }
)

# Letters a hand writes closer than the font sets them, and a narrower
# space between words.
_TRACK = 0.8
_SPACE = 0.85

# Characters the font has no letter for, written as the nearest it has.
_PLAIN = {
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2026": "...",
    "\u00a0": " ",
    "\t": " ",
    "\u2032": "'",
    "\u2033": '"',
    "\u2212": "-",
    "\u2010": "-",
    "\u2011": "-",
    "\u27f6": "\u2192",
    "\u279c": "\u2192",
    "\u27a1": "\u2192",
    "\u21e8": "\u2192",
    "\u2794": "\u2192",
    "\u27f5": "\u2190",
    "\u2b05": "\u2190",
    "\u21d4": "\u2194",
    "\u2714": "\u2713",
    "\u2705": "\u2713",
    "\u2718": "\u2717",
    "\u274c": "\u2717",
    "\u25cf": "\u2022",
    "\u25aa": "\u2022",
    "\u2023": "\u2022",
    "\u2219": "\u00b7",
    "\u22c5": "\u00b7",
    "\u2715": "\u00d7",
    "\u2716": "\u00d7",
}


def plain(text: str) -> str:
    """TEXT with only what the font can write: a known look-alike for a
    symbol, accents taken off a letter, and anything else (an emoji) left
    out, never written as a "?"."""

    out = []
    for ch in str(text):
        ch = _PLAIN.get(ch, ch)
        if len(ch) == 1 and ch not in _GLYPHS:
            ch = "".join(c for c in unicodedata.normalize("NFKD", ch)
                         if c in _GLYPHS and (32 <= ord(c) < 127))
        out.append(ch)
    return "".join(out)


def _smooth(points: list[tuple[float, float]], rounds: int = 2
            ) -> list[tuple[float, float]]:
    """Corner-cut the polyline so a pen's line has no sharp joins."""

    for _ in range(rounds):
        if len(points) < 3:
            return points
        out = [points[0]]
        for a, b in zip(points, points[1:]):
            out.append((0.75 * a[0] + 0.25 * b[0], 0.75 * a[1] + 0.25 * b[1]))
            out.append((0.25 * a[0] + 0.75 * b[0], 0.25 * a[1] + 0.75 * b[1]))
        out.append(points[-1])
        points = out
    return points


# Whose hand writes: "" is Flash's own. On a team's board each spark has
# its own, so who wrote what shows in the writing itself.
_hand: contextvars.ContextVar[str] = contextvars.ContextVar("hand", default="")


def hand(name: str = "") -> contextvars.Token:
    """Write in NAME's hand on this thread until reset."""

    return _hand.set(str(name or ""))


def style(name: str = "") -> dict:
    """The look of NAME's writing: its slant, how wide and close its
    letters are, how much they wobble and wander, how round its joins.
    The same name always writes the same way; "" is Flash's."""

    if not name:
        return {"slant": 0.13, "track": _TRACK, "stretch": 1.0, "wobble": 1.0,
                "drift": 0.04, "jitter": 0.04, "round": 2, "tall": 1.0}
    rnd = random.Random(zlib.crc32(name.lower().encode("utf-8")))
    return {
        "slant": rnd.uniform(-0.06, 0.32),
        "track": rnd.uniform(0.72, 0.98),
        "stretch": rnd.uniform(0.84, 1.18),
        "wobble": rnd.uniform(0.5, 1.9),
        "drift": rnd.uniform(0.015, 0.08),
        "jitter": rnd.uniform(0.02, 0.08),
        "round": rnd.choice((1, 2, 3)),
        "tall": rnd.uniform(0.9, 1.12),
    }


def width(text: str, size: float) -> float:
    """How wide TEXT writes at SIZE (cap height in points), roughly: the
    hand's own variation is left out."""

    s = size / _CAP
    look = style(_hand.get())
    total = 0.0
    for ch in plain(text):
        left, right, _ = _GLYPHS.get(ch, _GLYPHS["?"])
        total += (right - left) * (_SPACE if ch == " " else look["track"]) * s
    return total * look["stretch"]


def wrap(text: str, size: float, room: float) -> list[str]:
    """TEXT broken into lines no wider than ROOM, at spaces where it can."""

    lines: list[str] = []
    for para in plain(text).split("\n"):
        line = ""
        for word in para.split(" "):
            trial = f"{line} {word}" if line else word
            if line and width(trial, size) > room:
                lines.append(line)
                line = word
            else:
                line = trial
            while width(line, size) > room and len(line) > 1:
                cut = max(1, int(len(line) * room / width(line, size)) - 1)
                lines.append(line[:cut] + "-")
                line = line[cut:]
        lines.append(line)
    return lines


def write(text: str, x: float = 0.0, y: float = 0.0, size: float = 20.0,
          seed: int = 0) -> tuple[list[list[list[float]]], float]:
    """TEXT handwritten with its baseline starting at (X, Y), SIZE its cap
    height in points: the strokes, and where the pen ends up (x)."""

    rnd = random.Random(seed)
    look = style(_hand.get())
    s = size / _CAP
    slant = look["slant"] + rnd.uniform(-0.03, 0.03)
    phase = rnd.uniform(0, 2 * math.pi)
    pen = 0.0
    strokes: list[list[list[float]]] = []
    for ch in plain(text):
        left, right, glyph = _GLYPHS.get(ch, _GLYPHS["?"])
        grow = 1 + rnd.gauss(0, look["jitter"])
        turn = rnd.gauss(0, 0.035)
        drift = (math.sin(phase + pen / (size * 3.1)) * size * look["drift"]
                 + rnd.gauss(0, size * 0.012))
        middle = (right - left) / 2
        for stroke in glyph:
            off = (rnd.gauss(0, 0.45), rnd.gauss(0, 0.45))
            f1, f2 = rnd.uniform(0, 6.3), rnd.uniform(0, 6.3)
            a1 = rnd.uniform(0.2, 0.45) * look["wobble"]
            a2 = rnd.uniform(0.2, 0.45) * look["wobble"]
            lean = rnd.gauss(0, 0.06)
            points = []
            for k, (px, py) in enumerate(stroke):
                px = px - py * lean + a1 * math.sin(f1 + k * 0.9)
                py = py + a2 * math.sin(f2 + k * 0.7)
                px -= left + middle
                px, py = (px * math.cos(turn) - py * math.sin(turn),
                          px * math.sin(turn) + py * math.cos(turn))
                gx = (
                    (px + middle + off[0] + rnd.gauss(0, 0.12))
                    * s
                    * grow
                    * look["stretch"]
                )
                gy = (py + off[1] + rnd.gauss(0, 0.12)) * s * grow * look[
                    "tall"
                ] + drift
                points.append((x + pen + gx - gy * slant, y + gy))
            if len(points) == 1:
                px0, py0 = points[0]
                points.append((px0 + 0.4, py0 + 0.4))
            strokes.append([[round(a, 1), round(b, 1)]
                            for a, b in _smooth(points, look["round"])])
        pen += ((right - left) * (_SPACE if ch == " " else look["track"])
                + rnd.gauss(0, 0.3)) * s * grow * look["stretch"]
    return strokes, x + pen


def line(points: Iterable[Iterable[float]], seed: int = 0,
         shake: float = 1.2) -> list[list[float]]:
    """A hand-drawn line through POINTS: a little bow and wobble, never a
    ruler's straight line."""

    rnd = random.Random(seed)
    given = [(float(p[0]), float(p[1])) for p in points]
    if len(given) < 2:
        return [[round(a, 1), round(b, 1)] for a, b in given]
    out: list[tuple[float, float]] = []
    for (x0, y0), (x1, y1) in zip(given, given[1:]):
        length = math.hypot(x1 - x0, y1 - y0)
        steps = max(2, int(length / 6))
        nx, ny = (
            (-(y1 - y0) / length, (x1 - x0) / length) if length else (0, 0)
        )
        bow = rnd.gauss(0, min(6.0, length * 0.015))
        phase = rnd.uniform(0, 6.3)
        for k in range(steps + 1):
            t = k / steps
            off = bow * math.sin(math.pi * t) + shake * 0.4 * math.sin(
                phase + t * 9
            )
            out.append((x0 + (x1 - x0) * t + nx * off,
                        y0 + (y1 - y0) * t + ny * off))
    return [[round(a, 1), round(b, 1)] for a, b in _smooth(out, 1)]
