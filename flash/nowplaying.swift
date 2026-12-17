// Flash's own player on the Mac's Now Playing (Control Center and the
// lock screen), and under the keyboard's play/pause, next and previous keys.
//
// Reads one JSON object a line on stdin: title, artist, art (an https
// address), position, duration, paused, has_next, has_previous, can_seek;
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
commands.nextTrackCommand.addTarget { _ in say("next"); return .success }
commands.previousTrackCommand.addTarget { _ in say("previous"); return .success }
commands.stopCommand.addTarget { _ in say("stop"); return .success }
commands.changePlaybackPositionCommand.addTarget { event in
    guard let event = event as? MPChangePlaybackPositionCommandEvent else {
        return .commandFailed
    }
    say("seek", event.positionTime)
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
    var info: [String: Any] = [
        MPMediaItemPropertyTitle: title,
        MPNowPlayingInfoPropertyPlaybackRate: paused ? 0.0 : 1.0,
        MPNowPlayingInfoPropertyElapsedPlaybackTime: number(said["position"]) ?? 0.0,
    ]
    if let artist = said["artist"] as? String, !artist.isEmpty {
        info[MPMediaItemPropertyArtist] = artist
    }
    if let length = number(said["duration"]), length > 0 {
        info[MPMediaItemPropertyPlaybackDuration] = length
    } else {
        info[MPNowPlayingInfoPropertyIsLiveStream] = true
    }
    if let art = said["art"] as? String, !art.isEmpty {
        fetchArt(art)
        if let artwork = artwork { info[MPMediaItemPropertyArtwork] = artwork }
    }
    center.nowPlayingInfo = info
    center.playbackState = paused ? .paused : .playing
    commands.nextTrackCommand.isEnabled = (said["has_next"] as? Bool) ?? false
    commands.previousTrackCommand.isEnabled = (said["has_previous"] as? Bool) ?? false
    commands.changePlaybackPositionCommand.isEnabled = (said["can_seek"] as? Bool) ?? false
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
