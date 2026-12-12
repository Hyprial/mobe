import CoreGraphics
import Foundation
import Vision

func emit(_ fields: [String: Any]) {
    let data = try! JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys])
    print(String(decoding: data, as: UTF8.self))
}

func windows(_ pid: Int) {
    let rows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements],
                                           kCGNullWindowID) as? [[String: Any]] ?? []
    var largest = 0
    var choice: [String: Any] = ["permission": CGPreflightScreenCaptureAccess()]
    for item in rows {
        guard item[kCGWindowOwnerPID as String] as? Int == pid,
              item[kCGWindowLayer as String] as? Int == 0,
              let id = item[kCGWindowNumber as String] as? Int,
              let bounds = item[kCGWindowBounds as String] as? [String: NSNumber],
              let width = bounds["Width"]?.intValue,
              let height = bounds["Height"]?.intValue,
              width >= 480, height >= 320, width * height > largest else { continue }
        largest = width * height
        choice["windowID"] = id
        choice["ownerPID"] = pid
        choice["width"] = width
        choice["height"] = height
    }
    emit(choice)
}

func inspect(_ path: String) throws {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["en-US", "zh-Hans"]
    request.usesLanguageCorrection = false
    let handler = VNImageRequestHandler(url: URL(fileURLWithPath: path), options: [:])
    try handler.perform([request])
    let lines = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }
    let text = lines.joined(separator: "").lowercased()
        .filter { $0.isNumber || $0.isLetter }
    let error = ["retryinstall", "thefirstinstallneeds",
                 "installationdidnotcomplete", "downloadchannel"].contains { text.contains($0) }
    let starting = ["startinggui", "installingmobe", "initializingthemobe", "mobecouldnotstart",
                    "reopentoretry", "bootstraprepair", "retryinit", "guistartfailed",
                    "offlineinstallationfailed"].contains { text.contains($0) }
    let markers = ["登录", "设备", "设置", "账号", "动态", "通讯录", "组织", "会话", "对话",
                   "欢迎", "消息", "初始化", "助手", "开始", "signin", "getstarted", "login"]
    emit(["detectedLines": lines.count, "installError": error, "bootstrap": starting,
          "pageMarkers": markers.filter { text.contains($0) }])
}

let args = CommandLine.arguments
if args[1] == "window", let pid = Int(args[2]) {
    windows(pid)
} else if args[1] == "inspect" {
    do {
        try inspect(args[2])
    } catch {
        emit(["ocrError": (error as NSError).code])
    }
} else {
    exit(2)
}
