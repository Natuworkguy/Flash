// The movement of the head, from headphones that report it (they follow the head for spatial sound), and the small
// notes Flash plays back while it waits for a nod or a shake.
//
// headnods.swift decides what a movement means; this reads the headphones (Core Motion, on a Mac from macOS 14) and
// makes the sounds. Flash.app's window and the phone's app both carry these two files as they are, so neither says
// anything about the app it is in. Everything here happens on the main thread. An app needs
// NSMotionUsageDescription to start it: without that, the system ends the app. Developer tools from before macOS 14
// don't know such headphones: built with them, it says there are none.

import AVFoundation
import CoreMotion
import Foundation

final class HeadListener: NSObject {
    static let shared = HeadListener()

    /// Whether this system can hear from headphones at all.
    static var possible: Bool {
#if os(iOS) || compiler(>=5.9)
        if #available(macOS 14.0, iOS 14.0, *) { return CMHeadphoneMotionManager().isDeviceMotionAvailable }
#endif
        return false
    }

    enum Permission: String { case granted, denied, ask }

    static var permission: Permission {
#if os(iOS) || compiler(>=5.9)
        if #available(macOS 14.0, iOS 14.0, *) {
            switch CMHeadphoneMotionManager.authorizationStatus() {
            case .authorized: return .granted
            case .notDetermined: return .ask
            default: return .denied
            }
        }
#endif
        return .denied
    }

    /// An answer: nothing more is waited for after a yes or a no; after "unsure" it still waits.
    var answered: ((HeadAnswer) -> Void)?
    /// Where the head is, in degrees from where it rests, for a screen that shows it: up, then left.
    var moved: ((Double, Double) -> Void)?
    /// Movement began to come in, or stopped (an earbud out, the headphones gone).
    var changed: ((Bool) -> Void)?
    /// Which way the head faces, in degrees to the left of where it has mostly faced: for sound that stays put in the
    /// room while the head turns.
    var turned: ((Double) -> Void)?
    /// The headphones were put in, or both taken out.
    var worn: ((Bool) -> Void)?
    /// The head has hung forward for long.
    var bowed: (() -> Void)?
    /// Plays the notes, and the sounds of an answer.
    var sounds = true
    /// Goes on listening with no question out, for what follows the head all along.
    var keep = false {
        didSet { if keep { start() } else if !reader.waiting { stop(after: 6) } }
    }

    private var source: NSObject?
    private var activity: NSObject?
    private var facing = 0.0
    private var before = 0.0
    private let posture = HeadPosture()
    private let reader = HeadReader()
    private let wheel = HeadWheel()
    private let player = HeadSounds()
    private var place = -1
    fileprivate var heardAt = Date.distantPast
    private var wasLive = false
    private var stopping: DispatchWorkItem?
    private var kept: [HeadSample] = []

    /// Movement is coming in now.
    var live: Bool { Date().timeIntervalSince(heardAt) < 0.6 }
    var waiting: Bool { reader.waiting }

    /// Starts to listen, without waiting for an answer yet: how the head moves meanwhile is what a nod is told from.
    /// Stops by itself when no question comes of it.
    func start() {
        if !reader.waiting { stop(after: 45) }
#if os(iOS) || compiler(>=5.9)
        guard #available(macOS 14.0, iOS 14.0, *), source == nil else { return }
        let manager = CMHeadphoneMotionManager()
        guard manager.isDeviceMotionAvailable, Self.permission != .denied else { return }
        source = manager
        reader.reset()
        wheel.reset()
        kept = []
        facing = 0
        manager.delegate = self
        startActivity()
        manager.startDeviceMotionUpdates(to: .main) { [weak self] motion, _ in
            guard let self, let motion else { return }
            self.take(motion)
        }
#endif
    }

    /// Whether its owner is walking or running, from the system itself where it can say (macOS 15, iOS 18).
    private func startActivity() {
#if compiler(>=6.0)
        guard #available(macOS 15.0, iOS 18.0, *), activity == nil else { return }
        let manager = CMHeadphoneActivityManager()
        guard manager.isActivityAvailable else { return }
        activity = manager
        manager.startActivityUpdates(to: .main) { [weak self] doing, _ in
            guard let doing else { return }
            var moving = doing.walking || doing.running
#if os(iOS)
            moving = moving || doing.cycling
#endif
            self?.reader.onTheMove = moving
        }
#endif
    }

    /// Waits for a nod or a shake from now on. FIRM: the ask sends, deletes or pays, or might. WANTS: what counts as
    /// an answer.
    func open(firm: Bool, wants: Set<HeadAnswer> = [.yes, .no]) {
        start()
        stopping?.cancel()
        stopping = nil
        reader.open(firm: firm, wants: wants)
        wheel.reset()
        if sounds { player.ready() }
    }

    /// Somebody is talking: a nod while they do is not an answer.
    func hold() { reader.hold() }

    /// Waits no longer. Goes on listening a moment, in case another question follows.
    func close() {
        reader.close()
        stop(after: 6)
    }

    private func stop(after seconds: Double) {
        stopping?.cancel()
        guard !keep else { return }
        let stop = DispatchWorkItem { [weak self] in self?.stop() }
        stopping = stop
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: stop)
    }

    func stop() {
        stopping?.cancel()
        stopping = nil
        reader.close()
#if os(iOS) || compiler(>=5.9)
        if #available(macOS 14.0, iOS 14.0, *) { (source as? CMHeadphoneMotionManager)?.stopDeviceMotionUpdates() }
#endif
#if compiler(>=6.0)
        if #available(macOS 15.0, iOS 18.0, *) { (activity as? CMHeadphoneActivityManager)?.stopActivityUpdates() }
#endif
        source = nil
        activity = nil
        reader.onTheMove = false
        heardAt = .distantPast
        player.rest()
        tell()
    }

    /// Listens for up to SECONDS for the headphones to say something, then says whether they did.
    func look(_ seconds: Double = 1.5, then: @escaping (Bool) -> Void) {
        guard Self.possible, Self.permission != .denied else { then(false); return }
        start()
        let until = Date().addingTimeInterval(seconds)
        func again() {
            if live || Date() >= until { then(live); return }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.08, execute: again)
        }
        again()
    }

    /// The last movements as text, a line each (seconds, up, left, to the side, in degrees a second), to look into a
    /// nod that was missed. It never leaves this device by itself.
    var recording: String {
        guard let first = kept.first?.at else { return "" }
        return kept.map { String(format: "%.3f,%.1f,%.1f,%.1f", $0.at - first, $0.pitch, $0.yaw, $0.roll) }
            .joined(separator: "\n")
    }

    /// A sound by itself, to hear what each is like.
    func play(_ answer: HeadAnswer) { if sounds { player.ready(); player.play(answer) } }

#if os(iOS) || compiler(>=5.9)
    @available(macOS 14.0, iOS 14.0, *)
    private func take(_ motion: CMDeviceMotion) {
        guard source != nil else { return }
        // Another earbud reports from here on: its movement doesn't go on from the last one's.
        if motion.sensorLocation.rawValue != place {
            place = motion.sensorLocation.rawValue
            reader.reset()
            wheel.reset()
        }
        heardAt = Date()
        tell()
        guard let sample = Self.sample(motion) else { return }
        kept.append(sample)
        if kept.count > 2500 { kept.removeFirst(500) }
        let asked = reader.waiting
        let answer = reader.take(sample)
        let notch = wheel.take(sample, usual: (reader.usual(upDown: true), reader.usual(upDown: false)))
        moved?(wheel.upDown, wheel.leftRight)
        // Where it mostly faces is ahead: somebody who turns their chair has it follow them in half a minute.
        let dt = min(0.1, max(0, sample.at - before))
        before = sample.at
        facing = (facing + sample.yaw * dt) * exp(-dt / 25)
        turned?(facing)
        if posture.take(sample) { bowed?() }
        if let answer {
            if sounds { player.play(answer) }
            answered?(answer)
        } else if asked, sounds, reader.notes, let notch {
            player.play(notch)
        }
    }

    /// Movement about the directions that matter, whichever way the earbud sits: up is against gravity, and the rest
    /// is what is left of the headphones' own axes once they are laid flat. Turns are taken from how fast it moves,
    /// not from where it points, since that jumps when spatial sound comes on.
    @available(macOS 14.0, iOS 14.0, *)
    private static func sample(_ motion: CMDeviceMotion) -> HeadSample? {
        let g = motion.gravity, r = motion.rotationRate
        let weight = (g.x * g.x + g.y * g.y + g.z * g.z).squareRoot()
        guard weight > 0.5 else { return nil }
        let up = (x: -g.x / weight, y: -g.y / weight, z: -g.z / weight)
        let turn = r.x * up.x + r.y * up.y + r.z * up.z
        // The headphones' x axis, ear to ear, laid flat.
        let flat = (x: 1 - up.x * up.x, y: -up.x * up.y, z: -up.x * up.z)
        let size = (flat.x * flat.x + flat.y * flat.y + flat.z * flat.z).squareRoot()
        guard size > 0.2 else { return nil }        // lying on one side
        let ear = (x: flat.x / size, y: flat.y / size, z: flat.z / size)
        let front = (x: up.y * ear.z - up.z * ear.y, y: up.z * ear.x - up.x * ear.z, z: up.x * ear.y - up.y * ear.x)
        let degrees = 180 / Double.pi
        return HeadSample(at: motion.timestamp,
                          pitch: (r.x * ear.x + r.y * ear.y + r.z * ear.z) * degrees,
                          yaw: turn * degrees,
                          roll: (r.x * front.x + r.y * front.y + r.z * front.z) * degrees,
                          bow: asin(max(-1, min(1, g.y / weight))) * degrees)
    }
#endif

    fileprivate func tell() {
        let now = live
        guard now != wasLive else { return }
        wasLive = now
        changed?(now)
        guard now else { return }
        // Nothing says when the movement stops coming: look again until it has.
        func watch() {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
                guard let self, self.wasLive else { return }
                if self.live { watch() } else { self.tell() }
            }
        }
        watch()
    }
}

#if os(iOS) || compiler(>=5.9)
@available(macOS 14.0, iOS 14.0, *)
extension HeadListener: CMHeadphoneMotionManagerDelegate {
    func headphoneMotionManagerDidConnect(_ manager: CMHeadphoneMotionManager) {
        DispatchQueue.main.async { self.worn?(true) }
    }

    func headphoneMotionManagerDidDisconnect(_ manager: CMHeadphoneMotionManager) {
        DispatchQueue.main.async {
            self.heardAt = .distantPast
            self.tell()
            self.worn?(false)
        }
    }
}
#endif

/// The sounds: small soft mallets, made here. A notch of the wheel is a tap a twentieth of a second long; yes rises,
/// no falls, and "I couldn't tell" stays where it is.
final class HeadSounds {
    private static let rate = 44100.0
    private var engine: AVAudioEngine?
    private var voices: [AVAudioPlayerNode] = []
    private var turn = 0
    private var made: [String: AVAudioPCMBuffer] = [:]
    private let format = AVAudioFormat(standardFormatWithSampleRate: HeadSounds.rate, channels: 1)

    /// Awake before the first notch, so it isn't late.
    func ready() {
        if let engine, engine.isRunning { return }
        guard let format else { return }
        if engine == nil {
            let made = AVAudioEngine()
            voices = (0..<4).map { _ in AVAudioPlayerNode() }
            for voice in voices {
                made.attach(voice)
                made.connect(voice, to: made.mainMixerNode, format: format)
            }
            engine = made
        }
        engine?.prepare()
        do { try engine?.start() } catch { rest() }
    }

    func rest() {
        engine?.stop()
        engine = nil
        voices = []
    }

    func play(_ notch: HeadNotch) {
        // A little louder the further from the middle, so an answer can be felt coming.
        let far = Double(min(HeadWheel.most, abs(notch.step))) / Double(HeadWheel.most)
        let hz = HeadWheel.note(notch)
        ring("\(notch.upDown)\(notch.step)", loud: 0.13 + 0.12 * far, [(0, hz, notch.upDown ? 0.05 : 0.07, 1)])
    }

    func play(_ answer: HeadAnswer) {
        switch answer {
        case .yes: ring("yes", loud: 0.34, [(0, 587.33, 0.2, 0.7), (0.07, 880, 0.26, 0.9), (0.14, 1479.98, 0.42, 1)])
        case .no: ring("no", loud: 0.3, [(0, 440, 0.18, 0.9), (0.09, 293.66, 0.36, 1)])
        // The word "huh?", sung: up a little, and left there.
        case .tilt: ring("tilt", loud: 0.26, [(0, 587.33, 0.16, 0.8), (0.1, 739.99, 0.34, 1)])
        case .unsure: ring("unsure", loud: 0.22, [(0, 659.26, 0.12, 0.9), (0.16, 659.26, 0.16, 0.9)])
        }
    }

    /// NOTES: when each starts, its pitch, how long it rings and how loud it is beside the others.
    private func ring(_ name: String, loud: Double, _ notes: [(at: Double, hz: Double, ring: Double, own: Double)]) {
        ready()
        guard let engine, engine.isRunning, let sound = made[name] ?? make(name, loud, notes), !voices.isEmpty else { return }
        turn = (turn + 1) % voices.count
        let voice = voices[turn]
        voice.scheduleBuffer(sound, at: nil, options: .interrupts, completionHandler: nil)
        if !voice.isPlaying { voice.play() }
    }

    private func make(_ name: String, _ loud: Double, _ notes: [(at: Double, hz: Double, ring: Double, own: Double)]) -> AVAudioPCMBuffer? {
        let seconds = (notes.map { $0.at + $0.ring * 1.6 }.max() ?? 0) + 0.02
        let count = Int(seconds * Self.rate)
        guard let format, let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(count)),
              let out = buffer.floatChannelData?[0] else { return nil }
        buffer.frameLength = AVAudioFrameCount(count)
        var peak = 1e-6
        var sum = [Double](repeating: 0, count: count)
        for note in notes {
            let start = Int(note.at * Self.rate)
            guard start < count else { continue }
            for i in start..<count {
                let t = Double(i - start) / Self.rate
                let phase = 2 * Double.pi * note.hz * t
                let body = sin(phase) + 0.2 * sin(2 * phase) * exp(-t * 30) + 0.14 * sin(3.93 * phase) * exp(-t * 90)
                sum[i] += note.own * body * min(1, t / 0.003) * exp(-t * 4.6 / note.ring)
            }
        }
        for x in sum { peak = max(peak, abs(x)) }
        let tail = 0.008 * Self.rate
        for i in 0..<count { out[i] = Float(sum[i] / peak * loud * min(1, Double(count - i) / tail)) }
        made[name] = buffer
        return buffer
    }
}
