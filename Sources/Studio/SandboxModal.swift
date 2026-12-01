import Foundation

/// Modal sandboxes (modal.com) as a Studio sandbox provider.
///
/// Modal's CLI has no sandbox commands, so Resources/ModalSandbox/studio_modal.py drives the Modal SDK, run with
/// the Python the `modal` CLI is installed in (your `modal token` credentials and profile).
struct ModalProvider: SandboxProvider {
    let id = "modal"
    let cli: String?
    let python: String?
    private let script = Bundle.main.resourcePath.map { $0 + "/ModalSandbox/studio_modal.py" } ?? ""

    init() {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let candidates = ["\(home)/.local/bin/modal", "/opt/homebrew/bin/modal", "/usr/local/bin/modal"]
        cli = candidates.first { FileManager.default.isExecutableFile(atPath: $0) } ?? BoatProvider.which("modal")
        python = cli.flatMap(Self.interpreter)
    }

    var installed: Bool { python != nil }

    /// The `modal` CLI is a Python entry point; its shebang names the interpreter that has the SDK.
    private static func interpreter(_ cli: String) -> String? {
        guard let h = FileHandle(forReadingAtPath: cli), let head = try? h.read(upToCount: 512),
              let line = String(data: head, encoding: .utf8)?.split(separator: "\n").first, line.hasPrefix("#!")
        else { return nil }
        let path = String(line.dropFirst(2)).trimmingCharacters(in: .whitespaces)
        return path.contains("python") && FileManager.default.isExecutableFile(atPath: path) ? path : nil
    }

    private func run(_ command: String, _ args: [String: Any] = [:], timeout: TimeInterval = 120) async throws -> Any {
        guard let python else { throw SandboxError(message: "The modal CLI isn't installed (pip install modal, then modal setup).") }
        let json = String(data: try JSONSerialization.data(withJSONObject: args), encoding: .utf8) ?? "{}"
        return try await withCheckedThrowingContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                let p = Process()
                p.executableURL = URL(fileURLWithPath: python)
                p.arguments = [script, command, json]
                let out = Pipe(), err = Pipe()
                p.standardOutput = out
                p.standardError = err
                do { try p.run() } catch { cont.resume(throwing: error); return }
                let killer = DispatchWorkItem { if p.isRunning { p.terminate() } }
                DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: killer)
                let o = out.fileHandleForReading.readDataToEndOfFile()
                let e = err.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                killer.cancel()
                let obj = (try? JSONSerialization.jsonObject(with: o)) as? [String: Any]
                if p.terminationStatus != 0 || obj == nil {
                    let msg = obj?["error"] as? String
                        ?? String(data: e, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                    cont.resume(throwing: SandboxError(message: msg.isEmpty ? "modal \(command) failed" : msg))
                    return
                }
                cont.resume(returning: obj!)
            }
        }
    }

    private static func info(_ o: [String: Any]) -> SandboxInfo? {
        guard let id = o["id"] as? String else { return nil }
        return SandboxInfo(id: id, name: nil, state: o["state"] as? String ?? "unknown", type: o["type"] as? String, provider: "modal")
    }

    func list() async throws -> [SandboxInfo] {
        let r = try await run("list", timeout: 30) as? [String: Any]
        return (r?["sandboxes"] as? [[String: Any]] ?? []).compactMap(Self.info)
    }

    func create(type: String?, ttlMinutes: Int?, environment: String?) async throws -> SandboxInfo {
        var args: [String: Any] = ["type": type ?? "small"]
        if let ttlMinutes { args["ttl_minutes"] = ttlMinutes }
        guard let r = try await run("create", args, timeout: 600) as? [String: Any], let s = Self.info(r) else {
            throw SandboxError(message: "Modal returned no sandbox id")
        }
        return s
    }

    func exec(_ id: String, command: String, cwd: String?, timeout: Int, background: Bool) async throws -> Any {
        var args: [String: Any] = ["id": id, "command": command, "timeout": timeout, "background": background]
        if let cwd { args["cwd"] = cwd }
        return try await run("exec", args, timeout: TimeInterval(timeout == 0 ? 3600 : timeout + 30))
    }

    func push(_ id: String, dir: String, to: String?) async throws -> Any {
        var args: [String: Any] = ["id": id, "dir": dir]
        if let to { args["to"] = to }
        return try await run("push", args, timeout: 900)
    }

    func url(_ id: String, port: Int, isPublic: Bool) async throws -> Any {
        try await run("url", ["id": id, "port": port], timeout: 60)
    }

    func stop(_ id: String) async throws -> Any { try await run("stop", ["id": id], timeout: 600) }
    func resume(_ id: String) async throws -> Any { try await run("resume", ["id": id], timeout: 600) }
    func delete(_ id: String) async throws -> Any { try await run("delete", ["id": id], timeout: 120) }

    func sshCommand(_ id: String) -> String {
        "\(shellQuote(python ?? "python3")) \(shellQuote(script)) shell \(shellQuote("{\"id\":\"\(id)\"}"))"
    }

    func openDesktop(_ id: String) async throws -> Any { throw SandboxError(message: "Modal sandboxes have no desktop.") }
    func desktopURL(_ id: String) async throws -> URL { throw SandboxError(message: "Modal sandboxes have no desktop.") }

    func status() async -> [String: Any]? { try? await run("status", timeout: 30) as? [String: Any] }
}
