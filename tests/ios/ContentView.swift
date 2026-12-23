import SwiftUI

/// A small app with one of most things a person meets, for Flash to use:
/// a list that is kept, a field, a second page, a sheet, a switch, a
/// slider, something from the network, and two ways to go wrong.
struct ContentView: View {
    @AppStorage("drinks") private var kept = ""
    @State private var adding = false
    @State private var news = "Not asked yet"

    private var drinks: [String] {
        kept.split(separator: "\n").map(String.init)
    }

    var body: some View {
        NavigationStack {
            List {
                Section("Today") {
                    if drinks.isEmpty { Text("No drinks yet") }
                    ForEach(Array(drinks.enumerated()), id: \.offset) { _, name in
                        NavigationLink(name) { DrinkPage(name: name) }
                    }
                }
                Section("From the network") {
                    Text(news)
                    Button("Get a tip") { Task { await ask() } }
                }
                Section("Many") {
                    ForEach(1..<40) { Text("Row \($0)") }
                }
                Section("The end") {
                    Button("Close by itself") { fatalError("asked to crash") }
                    Button("Stop answering") { Thread.sleep(forTimeInterval: 400) }
                }
            }
            .navigationTitle("Water Log")
            .toolbar {
                Button("Add", systemImage: "plus") { adding = true }
            }
            .sheet(isPresented: $adding) {
                AddPage { kept = (drinks + [$0]).joined(separator: "\n") }
            }
        }
    }

    private func ask() async {
        news = "Asking"
        do {
            let url = URL(string: "https://www.apple.com/")!
            let (_, answer) = try await URLSession.shared.data(from: url)
            news = "Tip arrived (\((answer as? HTTPURLResponse)?.statusCode ?? 0))"
        } catch {
            news = "You are offline: \(error.localizedDescription)"
        }
    }
}

struct AddPage: View {
    var save: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var iced = false
    @State private var amount = 0.2

    var body: some View {
        NavigationStack {
            Form {
                TextField("Drink", text: $name)
                Toggle("With ice", isOn: $iced)
                Slider(value: $amount) { Text("Amount") }
                Text("\(Int(amount * 100)) percent, \(iced ? "iced" : "plain")")
            }
            .navigationTitle("New drink")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") { save(name); dismiss() }
                        .disabled(name.isEmpty)
                }
            }
        }
    }
}

struct DrinkPage: View {
    let name: String
    var body: some View {
        Text("All about \(name)").navigationTitle(name)
    }
}
