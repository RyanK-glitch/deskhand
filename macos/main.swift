// Deskhand.app: starts the local agent, shows its window, and stops it on quit.
import Cocoa
import WebKit

final class App: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate {
    let root = Bundle.main.object(forInfoDictionaryKey: "DeskhandRoot") as? String ?? ""
    var window: NSWindow!, web: WKWebView!, server = Process(), port = 0, tries = 0

    func applicationDidFinishLaunching(_ note: Notification) {
        buildMenu()
        web = WKWebView(frame: .zero)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.underPageBackgroundColor = NSColor(red: 0.12, green: 0.29, blue: 0.24, alpha: 1)
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1240, height: 800),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "Deskhand"
        window.minSize = NSSize(width: 420, height: 480)
        window.contentView = web
        window.center()
        window.setFrameAutosaveName("main")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        start()
    }

    func start() {
        port = freePort()
        let python = URL(fileURLWithPath: root).appendingPathComponent(".venv/bin/python")
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            return fail("Deskhand's files were not found at \(root). If you moved the project folder, run scripts/build_app.sh again.")
        }
        server.executableURL = python
        server.arguments = ["-m", "deskhand.cli", "serve", "--port", String(port)]
        server.currentDirectoryURL = URL(fileURLWithPath: root)
        let logs = URL(fileURLWithPath: root).appendingPathComponent("logs")
        try? FileManager.default.createDirectory(at: logs, withIntermediateDirectories: true)
        let log = logs.appendingPathComponent("app.log")
        FileManager.default.createFile(atPath: log.path, contents: nil)
        if let out = try? FileHandle(forWritingTo: log) { server.standardOutput = out; server.standardError = out }
        do { try server.run() } catch { return fail("Deskhand could not start: \(error.localizedDescription)") }
        connect()
    }

    func connect() {
        guard server.isRunning else { return fail("Deskhand stopped while starting. Details are in logs/app.log.") }
        let url = URL(string: "http://127.0.0.1:\(port)/")!
        URLSession.shared.dataTask(with: url) { _, response, _ in
            DispatchQueue.main.async {
                if (response as? HTTPURLResponse)?.statusCode == 200 { self.web.load(URLRequest(url: url)); return }
                self.tries += 1
                if self.tries > 240 { return self.fail("Deskhand took too long to start. Details are in logs/app.log.") }
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { self.connect() }
            }
        }.resume()
    }

    func freePort() -> Int {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        defer { close(fd) }
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        var size = socklen_t(MemoryLayout<sockaddr_in>.size)
        return withUnsafeMutablePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { p in
                Darwin.bind(fd, p, size) == 0 && getsockname(fd, p, &size) == 0
            }
        } ? Int(UInt16(bigEndian: addr.sin_port)) : 8765
    }

    func fail(_ message: String) {
        let alert = NSAlert()
        alert.messageText = "Deskhand can't open"
        alert.informativeText = message
        alert.runModal()
        NSApp.terminate(nil)
    }

    // Links open in the normal browser, so the app window only ever shows Deskhand.
    func webView(_ view: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { return decisionHandler(.cancel) }
        if url.host == "127.0.0.1" && url.port == port { return decisionHandler(.allow) }
        if ["http", "https"].contains(url.scheme ?? "") && action.navigationType == .linkActivated { NSWorkspace.shared.open(url) }
        decisionHandler(.cancel)
    }

    func webView(_ view: WKWebView, createWebViewWith config: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url, ["http", "https"].contains(url.scheme ?? "") { NSWorkspace.shared.open(url) }
        return nil
    }

    func webView(_ view: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "Delete")
        alert.addButton(withTitle: "Cancel")
        completionHandler(alert.runModal() == .alertFirstButtonReturn)
    }

    func webView(_ view: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.begin { completionHandler($0 == .OK ? panel.urls : nil) }
    }

    func buildMenu() {
        let bar = NSMenu()
        func menu(_ title: String, _ items: [(String, Selector, String)]) {
            let item = NSMenuItem(), sub = NSMenu(title: title)
            for (name, action, key) in items { sub.addItem(withTitle: name, action: action, keyEquivalent: key) }
            item.submenu = sub
            bar.addItem(item)
        }
        menu("Deskhand", [("Hide Deskhand", #selector(NSApplication.hide(_:)), "h"), ("Quit Deskhand", #selector(NSApplication.terminate(_:)), "q")])
        menu("Edit", [("Undo", Selector(("undo:")), "z"), ("Redo", Selector(("redo:")), "Z"), ("Cut", #selector(NSText.cut(_:)), "x"),
                      ("Copy", #selector(NSText.copy(_:)), "c"), ("Paste", #selector(NSText.paste(_:)), "v"), ("Select All", #selector(NSText.selectAll(_:)), "a")])
        menu("Window", [("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"), ("Close", #selector(NSWindow.performClose(_:)), "w")])
        NSApp.mainMenu = bar
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ note: Notification) { if server.isRunning { server.terminate() } }
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
