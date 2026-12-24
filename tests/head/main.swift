// Runs movement through flash/headnods.swift, for tests/test_head_nods.py. A file of blocks: "= firm opens holds"
// (1 or 0, when the question is out, and when somebody was talking, commas between), then a line a sample: seconds,
// up, left, to the side. After the holds may come what counts as an answer ("yes,no,tilt") and "moving", for an owner
// who walks. A line out for each: the answer or "-", how often it was unsure, when, and the notes. A block that begins
// "= posture" has lines of seconds and how far the head hangs, and answers with when it is told so.
import Foundation

let text = try! String(contentsOfFile: CommandLine.arguments[1], encoding: .utf8)
var out = ""

func run(_ lines: ArraySlice<Substring>) {
    let head = lines.first!.split(separator: " ", omittingEmptySubsequences: false)
    if head[1] == "posture" {
        let posture = HeadPosture()
        let told = lines.dropFirst().compactMap { line -> String? in
            let n = line.split(separator: " ").compactMap { Double($0) }
            return posture.take(HeadSample(at: n[0], pitch: 0, yaw: 0, roll: 0, bow: n[1])) ? String(Int(n[0])) : nil
        }
        out += "\(told.isEmpty ? "-" : told.joined(separator: ",")) 0 0 \n"
        return
    }
    let wants = head.count > 4 ? Set(head[4].split(separator: ",").compactMap { HeadAnswer(rawValue: String($0)) }) : [.yes, .no]
    let firm = head[1] == "1", opens = Double(head[2])!
    var holds = head[3].split(separator: ",").compactMap { Double($0) }
    let reader = HeadReader(), wheel = HeadWheel()
    reader.onTheMove = head.count > 5
    var opened = false, unsure = 0, said = "-", when = 0.0
    var notes: [String] = []
    for line in lines.dropFirst() {
        let n = line.split(separator: " ").compactMap { Double($0) }
        let sample = HeadSample(at: n[0], pitch: n[1], yaw: n[2], roll: n[3])
        if !opened, n[0] >= opens { reader.open(firm: firm, wants: wants); opened = true }
        if let next = holds.first, n[0] >= next { reader.hold(); holds.removeFirst() }
        let answer = reader.take(sample)
        let notch = wheel.take(sample, usual: (reader.usual(upDown: true), reader.usual(upDown: false)))
        if opened, said == "-", let notch {
            notes.append("\(notch.upDown ? "u" : "s")\(notch.step):\(Int(HeadWheel.note(notch)))")
        }
        if said != "-" { break }
        if answer == .unsure { unsure += 1 } else if let answer { said = answer.rawValue; when = n[0] - opens }
    }
    out += "\(said) \(unsure) \(String(format: "%.2f", when)) \(notes.joined(separator: ","))\n"
}

let all = text.split(separator: "\n")
var from = 0
for i in 1...all.count where i == all.count || all[i].hasPrefix("=") {
    run(all[from..<i])
    from = i
}
print(out, terminator: "")
