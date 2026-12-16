import SwiftUI

@main
struct SlopDropApp: App {
    var body: some Scene {
        WindowGroup("slopDrop") {
            ContentView().frame(minWidth: 440, idealWidth: 480, minHeight: 640)
        }
        .windowResizability(.contentMinSize)
    }
}
