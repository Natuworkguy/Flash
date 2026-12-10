// Apple's own language model for Flash on a Mac: the one on the Mac itself. Built by apple_models.py and run as a
// model provider (providers.py has the protocol): one JSON request on stdin, JSON back on stdout.
//
//     {"action": "models"}  ->  {"models": [{"name": "on-device", ...}]}
//     {"action": "chat", "model": "on-device", "messages": [...]}  ->  {"message": {"content": "..."}, "done": true}
import Foundation
#if canImport(FoundationModels)
import FoundationModels
#endif

func say(_ value: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: value), let text = String(data: data, encoding: .utf8) {
        print(text)
    }
    fflush(stdout)
}

// What a message says, as plain text: Flash's messages may hold a string or a list of parts.
func text(_ message: [String: Any]) -> String {
    if let s = message["content"] as? String { return s }
    if let parts = message["content"] as? [[String: Any]] {
        return parts.compactMap { $0["text"] as? String }.joined(separator: "\n")
    }
    return ""
}

// The chat so far as one prompt (the models take a prompt and instructions), and the system's words as instructions.
func shape(_ messages: [[String: Any]]) -> (instructions: String, prompt: String) {
    var instructions: [String] = []
    var turns: [String] = []
    for m in messages {
        let role = m["role"] as? String ?? "user"
        let said = text(m).trimmingCharacters(in: .whitespacesAndNewlines)
        if said.isEmpty { continue }
        switch role {
        case "system": instructions.append(said)
        case "assistant": turns.append("Assistant: \(said)")
        case "tool": turns.append("Tool result: \(said)")
        default: turns.append("User: \(said)")
        }
    }
    var prompt = turns.joined(separator: "\n\n")
    if turns.count == 1, let only = turns.first, only.hasPrefix("User: ") { prompt = String(only.dropFirst(6)) }
    else if !turns.isEmpty { prompt += "\n\nAssistant:" }
    return (instructions.joined(separator: "\n\n"), prompt)
}

let onDevice = "on-device"

#if canImport(FoundationModels)
@available(macOS 26.0, *)
func onDeviceState() -> (Bool, String) {
    switch SystemLanguageModel.default.availability {
    case .available: return (true, "")
    case .unavailable(let why):
        switch why {
        case .deviceNotEligible: return (false, "This Mac can't run Apple Intelligence.")
        case .appleIntelligenceNotEnabled:
            return (false, "Apple Intelligence is off: turn it on in System Settings, Apple Intelligence & Siri.")
        case .modelNotReady: return (false, "The model is still downloading. Try again in a while.")
        @unknown default: return (false, "macOS says the model isn't available: \(why).")
        }
    @unknown default: return (false, "macOS says the model isn't available.")
    }
}
#endif

func models() {
    var device: (Bool, String) = (false, "Apple's on-device model needs macOS 26 or later.")
    #if canImport(FoundationModels)
    if #available(macOS 26.0, *) { device = onDeviceState() }
    #endif
    func entry(_ name: String, _ label: String, _ state: (Bool, String), _ context: Int) -> [String: Any] {
        ["name": name, "label": label, "capabilities": ["completion"], "context": context,
         "available": state.0, "why": state.1, "platform": "macos"]
    }
    say(["models": [entry(onDevice, "Apple on-device", device, 4096)]])
}

func chat(_ request: [String: Any]) async {
    let name = request["model"] as? String ?? onDevice
    let messages = request["messages"] as? [[String: Any]] ?? []
    let (instructions, prompt) = shape(messages)
    if prompt.isEmpty { say(["error": "There was nothing to answer."]); return }
    #if canImport(FoundationModels)
    if #available(macOS 26.0, *) {
        do {
            var session: LanguageModelSession?
            if name == onDevice {
                let state = onDeviceState()
                if !state.0 { say(["error": state.1, "status": 503]); return }
                session = LanguageModelSession(model: SystemLanguageModel.default,
                                               instructions: instructions.isEmpty ? nil : instructions)
            } else {
                say(["error": "There is no Apple model called \(name).", "status": 404]); return
            }
            let answer = try await session!.respond(to: prompt)
            say(["message": ["role": "assistant", "content": answer.content], "done": true])
        } catch {
            say(["error": "The Apple model could not answer: \(error.localizedDescription)"])
        }
        return
    }
    #endif
    say(["error": "Apple's models need macOS 26 or later.", "status": 503])
}

@main
struct AppleModel {
    static func main() async {
        let input = FileHandle.standardInput.readDataToEndOfFile()
        guard let request = (try? JSONSerialization.jsonObject(with: input)) as? [String: Any] else {
            say(["error": "The request was not JSON."]); return
        }
        switch request["action"] as? String ?? "" {
        case "models": models()
        case "chat": await chat(request)
        case let other: say(["error": "Unknown action \(other)."])
        }
    }
}
