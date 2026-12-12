import CoreGraphics
import Foundation

let env = ProcessInfo.processInfo.environment
guard env["GITHUB_ACTIONS"] == "true", env["PROBE_ENVIRONMENT"] == "github-hosted" else {
    fatalError("Use only on a disposable hosted runner")
}
let id = CGMainDisplayID()
let options = [kCGDisplayShowDuplicateLowResolutionModes as String: true] as CFDictionary
guard let modes = CGDisplayCopyAllDisplayModes(id, options) as? [CGDisplayMode],
      let current = CGDisplayCopyDisplayMode(id) else { fatalError("No display modes") }
let saved = URL(fileURLWithPath: env["RUNNER_TEMP"]!).appendingPathComponent("display-id")
let restore = CommandLine.arguments.last == "restore"
let target: CGDisplayMode?
if restore {
    let original = try String(contentsOf: saved, encoding: .utf8)
    target = modes.first { String($0.ioDisplayModeID) == original }
} else {
    try String(current.ioDisplayModeID).write(to: saved, atomically: true, encoding: .utf8)
    print("Hosted modes", Set(modes.map { "\($0.width)x\($0.height)" }).sorted())
    target = modes.filter { $0.width >= 1440 && $0.height >= 1152 }
        .min { $0.width * $0.height < $1.width * $1.height }
}
if let target {
    let status = CGDisplaySetDisplayMode(id, target, nil)
    print("Display mode", target.width, target.height, "status", status.rawValue)
    guard status == .success else { exit(1) }
} else {
    print("No matching mode. WebDriver must verify every CSS viewport.")
    if restore { exit(1) }
}
