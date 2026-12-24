// Nods, shakes and tilts of the head, from the movement headphones report, the small wheel of notes that follows it,
// and whether a head has been bent down for long.
//
// Nothing here knows a Mac from an iPhone, or one make of headphones from another: it is given how fast a head turns,
// moment by moment, and says yes, no, or that it couldn't tell. headmotion.swift reads the headphones and plays the
// sounds; Flash.app's window and the phone's app both carry these two files as they are. tests/test_head_nods.py
// builds this one and runs it on made movement: nods, shakes, walking, glances, coughs.
//
// How it tells a nod: the head's angle is cut into legs, each from one turning point to the next. A nod is a leg out
// and a leg back of about the same size, close together, up and down far more than sideways. Looking down at a phone
// is a leg out that stays; a glance stops at the far end long enough to read; a walk or a song's beat is legs like the
// ones before the question, so a nod then has to stand well above them. An ask that sends, deletes or pays is FIRM: a
// yes has to be two clear dips, or one brisk one with the head still after it. Anything less is "unsure", never a yes.
// A tilt, an ear to its shoulder and held there, as people do over something they didn't catch, is "say that again".

import Foundation

/// How fast a head turns, in degrees a second: PITCH up (chin up), YAW to the left, ROLL towards a shoulder. AT is in
/// seconds, on any clock that only goes forward.
struct HeadSample {
    var at: Double
    var pitch: Double
    var yaw: Double
    var roll: Double
    /// How far the head hangs forward, in degrees below level, where that is known.
    var bow = 0.0
}

/// UNSURE: something like a nod. TILT: the head laid on one side and held there.
enum HeadAnswer: String { case yes, no, unsure, tilt }

/// One notch of the wheel gone past: up and down, or left and right, and how many notches from the middle.
struct HeadNotch: Equatable {
    var upDown: Bool
    var step: Int
}

final class HeadReader {
    /// One movement in one direction, between two turning points.
    private struct Leg {
        var way: Double
        var from: Double
        var to: Double
        var size = 0.0
        var peak = 0.0
        var peakAt: Double
    }

    /// The angle about one axis, cut into legs as it comes.
    private struct Axis {
        var done: [Leg] = []
        var now: Leg?
        var next: Leg?
        var away = 0.0

        var legs: [Leg] { now.map { done + [$0] } ?? done }

        mutating func take(_ t: Double, _ dt: Double, _ rate: Double) {
            let moved = rate * dt
            var leg = now ?? Leg(way: moved >= 0 ? 1 : -1, from: t - dt, to: t - dt, peakAt: t - dt)
            away += moved * leg.way
            if away >= leg.size {
                leg.size = away
                leg.to = t
                next = nil
            } else if next == nil {
                next = Leg(way: -leg.way, from: leg.to, to: leg.to, peakAt: leg.to)
            }
            if rate * leg.way > leg.peak {
                leg.peak = rate * leg.way
                leg.peakAt = t
            }
            guard var back = next else { now = leg; return }
            back.size = leg.size - away
            back.to = t
            if -rate * leg.way > back.peak {
                back.peak = -rate * leg.way
                back.peakAt = t
            }
            if back.size > max(1, 0.2 * leg.size) {
                done.append(leg)
                if done.count > 24 { done.removeFirst(done.count - 24) }
                now = back
                away = back.size
                next = nil
            } else {
                now = leg
                next = back
            }
        }
    }

    private struct Moment {
        var at: Double
        var long: Double
        var pitch: Double
        var yaw: Double
        var roll: Double
        var fastest: Double { max(abs(pitch), abs(yaw), abs(roll)) }
    }

    /// A movement may begin this long before the wait does: people nod on the last word.
    static let early = 0.35

    private var pitch = Axis()
    private var yaw = Axis()
    private var recent: [Moment] = []
    private var last: Double?
    private var first = 0.0
    private var openedAt: Double?
    private var firm = false
    private var saidUnsure = -10.0
    private var wants: Set<HeadAnswer> = [.yes, .no]
    private var lean = 0.0
    private var leaning: Double?

    /// Its owner is walking, running or cycling, as the system tells it: one dip is then no clear yes to anything that
    /// matters.
    var onTheMove = false

    var waiting: Bool { openedAt != nil }
    /// A yes is waited for: what the notes are for. While somebody talks, they would only be in the way.
    var notes: Bool { waiting && wants.contains(.yes) }

    /// Starts to wait for an answer now, one of WANTS; anything else a head does meanwhile is nothing.
    func open(firm: Bool, wants: Set<HeadAnswer> = [.yes, .no]) {
        self.firm = firm
        self.wants = wants
        leaning = nil
        openedAt = last ?? 0
        saidUnsure = -10
    }

    /// Something was said or heard just now: what the head does while its owner talks is no answer, so one has to
    /// begin after this.
    func hold() {
        if openedAt != nil, let last { openedAt = last + Self.early }
    }

    func close() { openedAt = nil }

    /// Forgets the movement so far (another earbud reports now, or none did for a while), but goes on waiting.
    func reset() {
        pitch = Axis()
        yaw = Axis()
        recent = []
        last = nil
        lean = 0
        leaning = nil
    }

    func take(_ sample: HeadSample) -> HeadAnswer? {
        let t = sample.at
        guard let before = last else {
            last = t
            first = t
            if openedAt != nil { openedAt = t }
            return nil
        }
        let dt = t - before
        guard dt > 0 else {
            if dt < -1 { reset() }          // another clock
            return nil
        }
        if dt > 0.25 {
            reset()
            last = t
            first = t
            if let was = openedAt { openedAt = max(was, t) }
            return nil
        }
        last = t
        recent.append(Moment(at: t, long: dt, pitch: sample.pitch, yaw: sample.yaw, roll: sample.roll))
        if let old = recent.first, old.at < t - 4.5 { recent.removeAll { $0.at < t - 4 } }
        pitch.take(t, dt, sample.pitch)
        yaw.take(t, dt, sample.yaw)
        // Where it rests is upright: it settles there slowly, so one laid on a shoulder stays laid for a while.
        lean = (lean + sample.roll * dt) * exp(-dt / 5)
        guard let since = openedAt else { return nil }
        // A moment of it first, to know how the head was moving already.
        let from = max(since - Self.early, first + 0.3)
        let answers = [wants.contains(.no) ? shake(t, sample.yaw, from) : nil,
                       wants.contains(.yes) ? nod(t, sample.pitch, from) : nil,
                       wants.contains(.tilt) ? tilt(t, sample, from) : nil]
        guard let said = answers.compactMap({ $0 }).first else { return nil }
        if said == .unsure {
            guard t - saidUnsure > 1.5 else { return nil }
            saidUnsure = t
            return .unsure
        }
        openedAt = nil
        return said
    }

    /// How far the head usually goes, up and down or sideways, in the seconds up to T: a walk, or the beat of a song.
    func usual(upDown: Bool, before t: Double? = nil) -> Double {
        let until = t ?? last ?? 0
        let sizes = (upDown ? pitch : yaw).legs
            .filter { $0.to <= until && $0.to > until - 6 && $0.size > 0.8 }.map(\.size).sorted()
        return sizes.count >= 6 ? sizes[Int(Double(sizes.count) * 0.6)] : 0
    }

    // What the legs come to ------------------------------------------------------------------------------------------

    private func shake(_ t: Double, _ rate: Double, _ from: Double) -> HeadAnswer? {
        let legs = yaw.legs.suffix(3).map { $0 }
        guard legs.count == 3 else { return nil }
        let (a, b, c) = (legs[0], legs[1], legs[2])
        guard b.size >= 9, b.size <= 75, ending(c, rate) else { return nil }
        let start = began(a, \.yaw)
        guard start >= from, t - start < 1.9 else { return nil }
        let least = max(7, 2.2 * usual(upDown: false, before: start))
        guard b.size >= least, c.size >= max(0.8 * least, 0.45 * b.size), a.size >= max(3.5, 0.35 * b.size) else { return nil }
        guard max(b.to - b.from, c.to - c.from) <= 0.62, min(b.to - b.from, c.to - c.from) >= 0.1,
              min(b.peakAt - a.peakAt, c.peakAt - b.peakAt) >= 0.12 else { return nil }
        guard slow(a, b, \.yaw) <= 0.16, slow(b, c, \.yaw) <= 0.16 else { return nil }
        let went = travel(start, t)
        return went.yaw >= 1.7 * went.pitch && went.yaw >= 1.5 * went.roll ? .no : nil
    }

    private func nod(_ t: Double, _ rate: Double, _ from: Double) -> HeadAnswer? {
        let legs = pitch.legs
        guard legs.count >= 2 else { return nil }
        var half = false
        if legs.count >= 4 {
            // Two dips, one after the other.
            let four = legs.suffix(4).map { $0 }
            if four.allSatisfy({ $0.size > 3 }), four.contains(where: { $0.size >= 8 }), ending(four[3], rate) {
                let start = began(four[0], \.pitch)
                let apart = (four[1].peakAt - four[0].peakAt) / max(0.01, four[3].peakAt - four[2].peakAt)
                let sizes = four[0].size / four[2].size
                if start >= from, t - start < 2.2, sizes > 0.4, sizes < 2.5, apart > 0.45, apart < 2.2 {
                    let common = 2.2 * usual(upDown: true, before: start)
                    let sure = min(dip(four[0], four[1], max(6, common)), dip(four[2], four[3], max(6, common)))
                    let small = four.map(\.size).min() ?? 0
                    if sure == 2 && small >= max(7, common) || sure >= 1 && !firm { return .yes }
                    half = sure >= 1
                }
            }
        }
        // One, and the head still after it.
        guard let at = (1..<legs.count).reversed().first(where: { legs[$0].size >= 4 && legs[$0 - 1].size >= 4 }) else { return nil }
        let (a, b) = (legs[at - 1], legs[at])
        guard t - b.to <= 0.8, t - b.peakAt >= 0.2, t - b.peakAt <= 1.1 else { return nil }
        let start = began(a, \.pitch)
        guard start >= from else { return nil }
        let still = 0.28 * b.peak + 6
        guard !recent.contains(where: { $0.at > t - 0.24 && $0.fastest > still }) else { return nil }
        if half { return .unsure }
        // The end of something longer is no nod of its own.
        if at >= 2, legs[at - 2].size > 0.45 * a.size, start - legs[at - 2].peakAt < 0.5 { return nil }
        let sure = dip(a, b, max(firm ? 9 : 7.5, 2.6 * usual(upDown: true, before: start)))
        if sure == 0 { return nil }
        if !firm { return .yes }
        // Small, or out of a head already going this way and that, as while talking: one dip is no clear answer, unless
        // it is the second time of asking.
        let was = travel(start - 0.9, start)
        let plain = min(a.size, b.size) >= 12 || start > saidUnsure && start < saidUnsure + 9
        return sure == 2 && plain && !onTheMove && was.pitch + was.yaw + was.roll <= 0.45 * (a.size + b.size) ? .yes : .unsure
    }

    /// An ear laid to its shoulder, in one go, and held there a moment.
    private func tilt(_ t: Double, _ now: HeadSample, _ from: Double) -> HeadAnswer? {
        guard abs(lean) >= 13, abs(lean) <= 50, max(abs(now.pitch), abs(now.yaw), abs(now.roll)) < 14 else {
            leaning = nil
            return nil
        }
        let since = leaning ?? t
        leaning = since
        guard t - since >= 0.35 else { return nil }
        let start = max(from, since - 0.9), went = travel(start, since)
        guard since - 0.2 >= from, went.roll >= 11, went.roll >= 1.5 * went.pitch, went.roll >= 1.5 * went.yaw else { return nil }
        lean = 0            // once for each time
        leaning = nil
        return .tilt
    }

    /// How surely the legs A and B, out and back, are one dip of a nod: 0 not at all, 1 perhaps, 2 yes.
    private func dip(_ a: Leg, _ b: Leg, _ least: Double) -> Int {
        let big = max(a.size, b.size), small = min(a.size, b.size)
        guard small >= least, small >= 0.5 * big, big <= 50 else { return 0 }
        let start = began(a, \.pitch), between = b.peakAt - a.peakAt, fast = max(a.peak, b.peak)
        let rest = slow(a, b, \.pitch)
        guard min(a.to - start, b.to - b.from) >= 0.1, between >= 0.13, between <= 0.62, rest <= 0.24, fast <= 360 else { return 0 }
        let went = travel(start, b.to)
        guard went.pitch >= 1.5 * went.yaw, went.pitch >= 1.2 * went.roll else { return 0 }
        let clear = rest <= 0.14 && between <= 0.46 && went.pitch >= 2.2 * went.yaw && fast <= 280 && big <= 38 && small >= 0.6 * big
        return clear ? 2 : 1
    }

    /// The leg is over, or as good as.
    private func ending(_ leg: Leg, _ rate: Double) -> Bool {
        abs(rate) < 0.4 * leg.peak || rate * leg.way < 0
    }

    /// When LEG's movement really began: a head that was still has a leg of next to nothing before it.
    private func began(_ leg: Leg, _ rate: KeyPath<Moment, Double>) -> Double {
        var at = leg.peakAt
        for m in recent.reversed() where m.at <= leg.peakAt {
            if m.at < leg.from - 0.001 || m[keyPath: rate] * leg.way < 0.12 * leg.peak { break }
            at = m.at - m.long
        }
        return at
    }

    /// How long the head all but stopped where it turned round, from A to B.
    private func slow(_ a: Leg, _ b: Leg, _ rate: KeyPath<Moment, Double>) -> Double {
        let limit = 0.25 * min(a.peak, b.peak)
        return recent.reduce(0) { sum, m in
            m.at > a.peakAt && m.at <= b.peakAt && abs(m[keyPath: rate]) < limit ? sum + m.long : sum
        }
    }

    private func travel(_ from: Double, _ to: Double) -> (pitch: Double, yaw: Double, roll: Double) {
        var out = (pitch: 0.0, yaw: 0.0, roll: 0.0)
        for m in recent where m.at > from && m.at <= to {
            out.pitch += abs(m.pitch) * m.long
            out.yaw += abs(m.yaw) * m.long
            out.roll += abs(m.roll) * m.long
        }
        return out
    }
}

/// The head as a wheel: a notch every few degrees from the middle, each with a note of its own. Up and down plays
/// high notes, higher the further it goes; left and right plays low ones, lower the further it goes.
final class HeadWheel {
    /// Degrees from the middle, for a screen that shows it.
    private(set) var upDown = 0.0
    private(set) var leftRight = 0.0
    private var steps = (upDown: 0, leftRight: 0)
    private var last: Double?
    private var rang = -1.0

    static let most = 8
    // One scale, D major without its fourth and seventh, so any two notes sit well together, and with the sounds of
    // voice mode.
    static let high: [Double] = [880, 987.77, 1174.66, 1318.51, 1479.98, 1760, 1975.53, 2349.32, 2637.02]
    static let low: [Double] = [369.99, 329.63, 293.66, 246.94, 220, 185, 164.81, 146.83, 123.47]

    static func note(_ notch: HeadNotch) -> Double {
        (notch.upDown ? high : low)[min(most, abs(notch.step))]
    }

    func reset() {
        upDown = 0
        leftRight = 0
        steps = (0, 0)
        last = nil
    }

    /// USUAL: how far the head goes anyway just now, so a walk doesn't play a tune.
    func take(_ s: HeadSample, usual: (upDown: Double, leftRight: Double) = (0, 0)) -> HeadNotch? {
        guard let before = last, s.at > before, s.at - before < 0.25 else {
            if let before = last, s.at > before { reset() }
            last = s.at
            return nil
        }
        let dt = s.at - before
        last = s.at
        // Where the head rests is the middle: it settles there while it is still, and hardly while it moves.
        let fastest = max(abs(s.pitch), abs(s.yaw), abs(s.roll))
        let keep = exp(-dt / (fastest < 12 ? 0.5 : 4))
        upDown = (upDown + s.pitch * dt) * keep
        leftRight = (leftRight + s.yaw * dt) * keep
        let now = (upDown: Self.step(upDown, max(3, 0.75 * usual.upDown), steps.upDown),
                   leftRight: Self.step(leftRight, max(4.5, 0.75 * usual.leftRight), steps.leftRight))
        let was = steps
        steps = now
        // Only the way it is mostly going, and never two notes on top of each other. Settling back is silent.
        guard fastest >= 12, s.at - rang >= 0.035 else { return nil }
        if now.upDown != was.upDown, abs(s.pitch) > 1.2 * abs(s.yaw), abs(s.pitch) > abs(s.roll) {
            rang = s.at
            return HeadNotch(upDown: true, step: now.upDown)
        }
        if now.leftRight != was.leftRight, abs(s.yaw) > 1.2 * abs(s.pitch) {
            rang = s.at
            return HeadNotch(upDown: false, step: now.leftRight)
        }
        return nil
    }

    /// The notch ANGLE is in, a notch being SIZE degrees; the edge between two is a little wide, so a head resting on
    /// it doesn't rattle.
    private static func step(_ angle: Double, _ size: Double, _ was: Int) -> Int {
        let at = angle / size
        if abs(at - Double(was)) < 0.5 + 0.35 && (was != 0 || abs(at) < 1) { return was }
        if was == 0, abs(at) < 1 { return 0 }
        return max(-most, min(most, Int(at.rounded())))
    }
}

/// A head that has hung forward for long, over a phone or a laptop: said once, then not again for a good while. What is
/// upright is learned from the head itself, since no two pairs of headphones sit the same.
final class HeadPosture {
    static let over = 18.0          // degrees further down than it usually is
    static let long = 12 * 60.0     // seconds of it
    static let quiet = 40 * 60.0    // seconds until it may be said again

    private var kept: [(at: Double, bow: Double)] = []
    private var sum = 0.0
    private var count = 0.0
    private var second = 0.0
    private var said = -Double.infinity

    /// True when it is time to say so.
    func take(_ sample: HeadSample) -> Bool {
        if let last = kept.last, sample.at < last.at { kept = [] }          // another clock
        guard sample.at >= second + 1 else {
            sum += sample.bow
            count += 1
            return false
        }
        let bow = count > 0 ? sum / count : sample.bow
        second = sample.at
        sum = 0
        count = 0
        kept.append((sample.at, bow))
        while let first = kept.first, first.at < sample.at - 45 * 60 { kept.removeFirst() }
        guard kept.count > 60, sample.at - said >= Self.quiet else { return false }
        let since = kept.filter { $0.at >= sample.at - Self.long }
        // They were off for part of it: not known, so nothing said.
        guard Double(since.count) >= 0.8 * Self.long else { return false }
        let upright = kept.map(\.bow).sorted()[kept.count / 10]
        let down = since.filter { $0.bow > upright + Self.over }.count
        guard Double(down) >= 0.85 * Double(since.count) else { return false }
        said = sample.at
        return true
    }
}
