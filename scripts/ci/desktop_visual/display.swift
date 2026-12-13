import CoreGraphics
import Foundation

let env = ProcessInfo.processInfo.environment
guard env["GITHUB_ACTIONS"] == "true", env["PROBE_ENVIRONMENT"] == "github-hosted",
      CommandLine.arguments.count > 1 else {
    fatalError("Use only on a disposable hosted runner")
}
let id = CGMainDisplayID()
let options = [kCGDisplayShowDuplicateLowResolutionModes as String: true] as CFDictionary
guard let modes = CGDisplayCopyAllDisplayModes(id, options) as? [CGDisplayMode],
      let current = CGDisplayCopyDisplayMode(id) else { fatalError("No display modes") }
print("Hosted modes", Set(modes.map { "\($0.width)x\($0.height)" }).sorted())
let target = modes.filter { $0.width >= 1440 && $0.height >= 1152 }
    .min { $0.width * $0.height < $1.width * $1.height }

func runDriver() throws -> Int32 {
    if let target {
        guard CGDisplaySetDisplayMode(id, target, nil) == .success else { return 1 }
        Thread.sleep(forTimeInterval: 2)
    }
    defer {
        let restored = CGDisplaySetDisplayMode(id, current, nil)
        print("Restore display", current.width, current.height, "status", restored.rawValue)
        if restored != .success { exit(1) }
    }
    print("Display during test", CGDisplayPixelsWide(id), CGDisplayPixelsHigh(id))
    let process = Process()
    process.executableURL = URL(fileURLWithPath: CommandLine.arguments[1])
    process.arguments = Array(CommandLine.arguments.dropFirst(2))
    try process.run()
    process.waitUntilExit()
    return process.terminationStatus
}
exit(try runDriver())
