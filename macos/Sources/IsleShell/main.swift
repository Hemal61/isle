import AppKit

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)

// SIGTERM (logout, `kill`) quits like ⌘Q, so a backend this shell started is stopped too.
signal(SIGTERM, SIG_IGN)
let sigterm = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
sigterm.setEventHandler { delegate.quitNow() }
sigterm.resume()

app.run()
