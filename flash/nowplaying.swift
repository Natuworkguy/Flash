// Flash's own player on the Mac's Now Playing (Control Center and the
// lock screen), and under the keyboard's play/pause, next and previous keys
// and a press on the headphones: once to play or pause, twice to skip, three
// times to go back.
//
// Reads one JSON object a line on stdin: title, artist, art (an https
// address), position, duration, paused, has_next, has_previous, can_seek,
// spoken (a reply read aloud, not music);
// an empty one when nothing plays. Writes one line for each key pressed:
// {"do": "pause" | "resume" | "next" | "previous" | "stop" | "seek",
//  "value": seconds}. Ends when stdin closes (Flash stopped).

import AppKit
import Foundation
import MediaPlayer

setvbuf(stdout, nil, _IOLBF, 0)

let center = MPNowPlayingInfoCenter.default()
let commands = MPRemoteCommandCenter.shared()
var paused = true
var place = 0.0          // seconds in, and when it was there
var placedAt = Date()
var length = 0.0
var artAddress = ""
var artwork: MPMediaItemArtwork?

func say(_ verb: String, _ value: Double? = nil) {
    var line = "{\"do\":\"\(verb)\""
    if let value = value { line += ",\"value\":\(value)" }
    print(line + "}")
}

commands.playCommand.addTarget { _ in say("resume"); return .success }
commands.pauseCommand.addTarget { _ in say("pause"); return .success }
commands.togglePlayPauseCommand.addTarget { _ in
    say(paused ? "resume" : "pause")
    return .success
}
commands.stopCommand.addTarget { _ in say("stop"); return .success }
commands.changePlaybackPositionCommand.addTarget { event in
    guard let event = event as? MPChangePlaybackPositionCommandEvent else {
        return .commandFailed
    }
    say("seek", event.positionTime)
    return .success
}

// Nothing to skip to, as in one long video or recording: a skip goes on, or
// back, a few seconds in it.
let few = 15.0
func jump(_ by: Double) {
    let now = place + (paused ? 0 : Date().timeIntervalSince(placedAt))
    say("seek", max(0, length > 0 ? min(now + by, length - 1) : now + by))
}
// Pressing headphones twice or three times always comes as these two.
var alone = false
commands.nextTrackCommand.addTarget { _ in
    if alone { jump(few) } else { say("next") }
    return .success
}
commands.previousTrackCommand.addTarget { _ in
    if alone { jump(-few) } else { say("previous") }
    return .success
}
commands.skipForwardCommand.preferredIntervals = [NSNumber(value: few)]
commands.skipBackwardCommand.preferredIntervals = [NSNumber(value: few)]
commands.skipForwardCommand.addTarget { event in
    jump((event as? MPSkipIntervalCommandEvent)?.interval ?? few)
    return .success
}
commands.skipBackwardCommand.addTarget { event in
    jump(-((event as? MPSkipIntervalCommandEvent)?.interval ?? few))
    return .success
}

func number(_ value: Any?) -> Double? {
    (value as? NSNumber)?.doubleValue
}

func fetchArt(_ address: String) {
    guard address != artAddress else { return }
    artAddress = address
    artwork = nil
    guard let url = URL(string: address), url.scheme == "https" else { return }
    URLSession.shared.dataTask(with: url) { data, _, _ in
        guard let data = data, let image = NSImage(data: data) else { return }
        DispatchQueue.main.async {
            guard artAddress == address else { return }
            let made = MPMediaItemArtwork(boundsSize: image.size) { _ in image }
            artwork = made
            if var info = center.nowPlayingInfo {
                info[MPMediaItemPropertyArtwork] = made
                center.nowPlayingInfo = info
            }
        }
    }.resume()
}

func show(_ said: [String: Any]) {
    guard let title = said["title"] as? String, !title.isEmpty else {
        center.nowPlayingInfo = nil
        center.playbackState = .stopped
        paused = true
        return
    }
    paused = (said["paused"] as? Bool) ?? false
    place = number(said["position"]) ?? 0
    placedAt = Date()
    length = number(said["duration"]) ?? 0
    let spoken = (said["spoken"] as? Bool) ?? false
    var info: [String: Any] = [
        MPMediaItemPropertyTitle: title,
        MPNowPlayingInfoPropertyPlaybackRate: paused ? 0.0 : 1.0,
        MPNowPlayingInfoPropertyElapsedPlaybackTime: place,
    ]
    if let artist = said["artist"] as? String, !artist.isEmpty {
        info[MPMediaItemPropertyArtist] = artist
    }
    if length > 0 {
        info[MPMediaItemPropertyPlaybackDuration] = length
    } else if !spoken {
        info[MPNowPlayingInfoPropertyIsLiveStream] = true
    }
    if let art = said["art"] as? String, !art.isEmpty {
        fetchArt(art)
        if let artwork = artwork { info[MPMediaItemPropertyArtwork] = artwork }
    }
    center.nowPlayingInfo = info
    center.playbackState = paused ? .paused : .playing
    let next = (said["has_next"] as? Bool) ?? false
    let previous = (said["has_previous"] as? Bool) ?? false
    let seeks = (said["can_seek"] as? Bool) ?? false
    alone = seeks && !next && !previous
    commands.nextTrackCommand.isEnabled = next || alone
    commands.previousTrackCommand.isEnabled = previous || alone
    commands.changePlaybackPositionCommand.isEnabled = seeks
    commands.skipForwardCommand.isEnabled = alone
    commands.skipBackwardCommand.isEnabled = alone
}

Thread {
    while let line = readLine() {
        guard let data = line.data(using: .utf8),
              let said = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        else { continue }
        DispatchQueue.main.async { show(said) }
    }
    exit(0)
}.start()

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
app.run()
