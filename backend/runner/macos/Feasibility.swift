// Local Milestone B feasibility checks. This helper never runs repository code.
import CryptoKit
import Darwin
import Foundation
import Virtualization

enum ProbeError: Error {
    case invalidInput
    case artifactMismatch
    case unsupportedFilesystem
    case io(Int32)
    case unexpectedFileState
    case guestMarkerMissing
    case supervisorProtocol(String)
}

struct SealedJob: Decodable {
    let input_manifest: String
    let environment: String
    let timeout: Int
    let output_bytes: Int
    let vcpus: Int
    let memory_mib: Int
    let cancel_path: String
    let service_profile: String?
    let visual_protocol: String?
}

@MainActor var jobObservation: [String: Any]? = nil
@MainActor var observedJobStop = false
@MainActor final class JobRead {
    var result: Result<[String: Any], Error>? = nil
}

func checked(_ status: Int32) throws {
    guard status == 0 else { throw ProbeError.io(errno) }
}

func writeAll(_ fd: Int32, _ bytes: [UInt8]) throws {
    guard bytes.withUnsafeBytes({ Darwin.write(fd, $0.baseAddress, $0.count) }) == bytes.count else {
        throw ProbeError.io(errno)
    }
}

func makeFile(at directory: Int32, name: String, payload: String) throws -> Int32 {
    let fd = openat(directory, name, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600)
    guard fd >= 0 else { throw ProbeError.io(errno) }
    do {
        try writeAll(fd, Array(payload.utf8))
        try checked(fcntl(fd, F_FULLFSYNC))
        return fd
    } catch {
        close(fd)
        throw error
    }
}

func scratchDirectory(in parent: URL) throws -> URL {
    var name = Array(parent.appendingPathComponent(".buildlens-feasibility.XXXXXX").path.utf8CString)
    let scratchPath = try name.withUnsafeMutableBufferPointer { buffer in
        guard let pointer = mkdtemp(buffer.baseAddress!) else { throw ProbeError.io(errno) }
        return String(cString: pointer)
    }
    return URL(fileURLWithPath: scratchPath, isDirectory: true)
}

func probeFilesystem(_ parent: URL) throws {
    let scratch = try scratchDirectory(in: parent)
    defer { try? FileManager.default.removeItem(at: scratch) }
    let directory = open(scratch.path, O_RDONLY | O_NOFOLLOW | O_DIRECTORY)
    guard directory >= 0 else { throw ProbeError.io(errno) }
    defer { close(directory) }

    var filesystem = statfs()
    try checked(fstatfs(directory, &filesystem))
    let filesystemType = withUnsafeBytes(of: &filesystem.f_fstypename) { buffer in
        String(decoding: buffer.prefix { $0 != 0 }, as: UTF8.self)
    }
    guard filesystemType == "apfs" else { throw ProbeError.unsupportedFilesystem }

    let writer = try makeFile(at: directory, name: "live", payload: "developer")
    defer { close(writer) }
    let prepared = try makeFile(at: directory, name: "escrow", payload: "candidate")
    defer { close(prepared) }
    try checked(fsync(directory))

    let refused = renameatx_np(directory, "escrow", directory, "live", UInt32(RENAME_EXCL))
    guard refused == -1, errno == EEXIST else { throw ProbeError.unexpectedFileState }
    try checked(renameatx_np(directory, "escrow", directory, "live", UInt32(RENAME_SWAP)))
    try checked(fsync(directory))

    // An editor that already had the original open can keep writing to the escrowed inode.
    try writeAll(writer, Array("-later".utf8))
    try checked(fcntl(writer, F_FULLFSYNC))
    let live = try Data(contentsOf: scratch.appendingPathComponent("live"))
    let escrow = try Data(contentsOf: scratch.appendingPathComponent("escrow"))
    guard live == Data("candidate".utf8), escrow == Data("developer-later".utf8) else {
        throw ProbeError.unexpectedFileState
    }
}

func stageArtifact(_ path: String, _ expected: String, at destination: URL, maximum: Int = 128 * 1024 * 1024) throws {
    let digits = Set("0123456789abcdef".utf8)
    guard expected.utf8.count == 64, expected.utf8.allSatisfy(digits.contains) else {
        throw ProbeError.invalidInput
    }
    let descriptor = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
    guard descriptor >= 0 else { throw ProbeError.io(errno) }
    let input = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
    defer { try? input.close() }
    var entry = stat()
    try checked(fstat(descriptor, &entry))
    guard entry.st_mode & S_IFMT == S_IFREG else { throw ProbeError.invalidInput }
    let fd = open(destination.path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o400)
    guard fd >= 0 else { throw ProbeError.io(errno) }
    let output = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    defer { try? output.close() }
    var hash = SHA256()
    var size = 0
    while let data = try input.read(upToCount: 1_048_576), !data.isEmpty {
        size += data.count
        guard size <= maximum else { throw ProbeError.invalidInput }
        hash.update(data: data)
        try output.write(contentsOf: data)
    }
    let measured = hash.finalize().map { String(format: "%02x", $0) }.joined()
    guard measured == expected else { throw ProbeError.artifactMismatch }
}

@MainActor
func boot(
    _ arguments: [String], supervisor: Bool = false, rejectAuthentication: Bool = false,
    runtime: Bool = false, rejectProvisioning: Bool = false, boundary: Bool = false,
    dependencies: Bool = false, browserGate: Bool = false, servicesGate: Bool = false, stackSmoke: Bool = false, job: SealedJob? = nil
) async throws -> Bool {
    guard arguments.count == (servicesGate ? 11 : browserGate ? 8 : supervisor ? 6 : 4), VZVirtualMachine.isSupported else {
        throw ProbeError.invalidInput
    }
    // Virtualization opens private verified copies, never the caller-supplied paths.
    let scratch = try scratchDirectory(in: FileManager.default.temporaryDirectory)
    defer { try? FileManager.default.removeItem(at: scratch) }
    let kernel = scratch.appendingPathComponent("kernel")
    let initramfs = scratch.appendingPathComponent("initramfs")
    try stageArtifact(arguments[0], arguments[1], at: kernel)
    try stageArtifact(arguments[2], arguments[3], at: initramfs)
    let loader = VZLinuxBootLoader(kernelURL: kernel)
    loader.initialRamdiskURL = initramfs
    loader.commandLine = supervisor
        ? "console=hvc0 panic=-1 rdinit=/buildlens-init"
        : "console=hvc0 panic=-1"
    let configuration = VZVirtualMachineConfiguration()
    configuration.bootLoader = loader
    configuration.cpuCount = job?.vcpus ?? 2
    configuration.memorySize = UInt64(job?.memory_mib ?? ((browserGate || servicesGate) ? 4096 : 2048)) * 1024 * 1024
    configuration.socketDevices = [VZVirtioSocketDeviceConfiguration()]
    configuration.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]
    if supervisor {
        let modules = scratch.appendingPathComponent("modules")
        try stageArtifact(arguments[4], arguments[5], at: modules)
        let attachment = try VZDiskImageStorageDeviceAttachment(url: modules, readOnly: true)
        configuration.storageDevices = [VZVirtioBlockDeviceConfiguration(attachment: attachment)]
        if browserGate || servicesGate {
            let browser = scratch.appendingPathComponent("browser-root")
            try stageArtifact(arguments[6], arguments[7], at: browser, maximum: 3 * 1024 * 1024 * 1024)
            let browserAttachment = try VZDiskImageStorageDeviceAttachment(url: browser, readOnly: true)
            configuration.storageDevices.append(VZVirtioBlockDeviceConfiguration(attachment: browserAttachment))
            if servicesGate {
                let profile = scratch.appendingPathComponent("service-root")
                try stageArtifact(arguments[8], arguments[9], at: profile, maximum: 512 * 1024 * 1024)
                let profileAttachment = try VZDiskImageStorageDeviceAttachment(url: profile, readOnly: true)
                configuration.storageDevices.append(VZVirtioBlockDeviceConfiguration(attachment: profileAttachment))
            }
        }
    }
    let consolePath = scratch.appendingPathComponent("console")
    let consoleFD = open(consolePath.path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600)
    guard consoleFD >= 0 else { throw ProbeError.io(errno) }
    let console = FileHandle(fileDescriptor: consoleFD, closeOnDealloc: true)
    let serial = VZVirtioConsoleDeviceSerialPortConfiguration()
    serial.attachment = VZFileHandleSerialPortAttachment(
        fileHandleForReading: nil, fileHandleForWriting: console
    )
    configuration.serialPorts = [serial]
    try configuration.validate()

    let vm = VZVirtualMachine(configuration: configuration)
    try await vm.start()
    guard vm.state == .running else { throw ProbeError.unexpectedFileState }
    do {
        let marker = rejectProvisioning
            ? "UNTRUSTED signature" : (supervisor ? "BuildLens supervisor ready" : "Alpine Init ")
        try await awaitConsoleMarker(
            marker, at: consolePath,
            forbidden: rejectProvisioning ? "BuildLens supervisor ready" : nil
        )
        if supervisor && !rejectProvisioning {
            try await supervise(
                vm, inputManifest: arguments[3], environment: arguments[5],
                rejectAuthentication: rejectAuthentication, runtime: runtime, boundary: boundary,
                dependencies: dependencies, browserGate: browserGate, servicesGate: servicesGate,
                profile: servicesGate ? arguments[10] : nil, stackSmoke: stackSmoke, job: job
            )
            if rejectAuthentication {
                try await awaitConsoleMarker("host frame authentication failed", at: consolePath)
            }
        }
        try await vm.stop()
    } catch {
        if vm.canStop {
            try? await vm.stop()
        }
        if job != nil || browserGate || servicesGate { observedJobStop = vm.state == .stopped }
        if supervisor {
            try? emitConsoleTail(consolePath, maximum: (browserGate || servicesGate) ? 8192 : 1800)
        }
        throw error
    }
    if job != nil || browserGate || servicesGate { observedJobStop = vm.state == .stopped }
    return vm.state == .stopped
}

@MainActor
func awaitConsoleMarker(
    _ expected: String, at consolePath: URL, forbidden: String? = nil
) async throws {
    let consoleReader = try FileHandle(forReadingFrom: consolePath)
    defer { try? consoleReader.close() }
    let marker = Data(expected.utf8)
    var transcript = Data()
    for _ in 0..<100 {
        if let chunk = try consoleReader.read(upToCount: 4096) {
            transcript.append(chunk)
        }
        if let forbidden = forbidden, transcript.range(of: Data(forbidden.utf8)) != nil {
            throw ProbeError.unexpectedFileState
        }
        if transcript.range(of: marker) != nil {
            return
        }
        if transcript.count >= 128 * 1024 {
            break
        }
        try await Task.sleep(for: .milliseconds(100))
    }
    throw ProbeError.guestMarkerMissing
}

func emitConsoleTail(_ path: URL, maximum: UInt64 = 1800) throws {
    let reader = try FileHandle(forReadingFrom: path)
    defer { try? reader.close() }
    let end = try reader.seekToEnd()
    try reader.seek(toOffset: end > maximum ? end - maximum : 0)
    let tail = try (reader.read(upToCount: Int(maximum)) ?? Data()).map { byte in
        byte == 10 || (32...126).contains(byte) ? byte : 32
    }
    if !tail.isEmpty {
        fputs(String(decoding: tail, as: UTF8.self) + "\n", stderr)
    }
}

@MainActor
func supervise(
    _ vm: VZVirtualMachine, inputManifest: String, environment: String, rejectAuthentication: Bool,
    runtime: Bool, boundary: Bool, dependencies: Bool, browserGate: Bool = false, servicesGate: Bool = false, profile: String? = nil, stackSmoke: Bool = false, job: SealedJob? = nil
) async throws {
    guard let device = vm.socketDevices.first as? VZVirtioSocketDevice else {
        throw ProbeError.supervisorProtocol("missing socket device")
    }
    let connection = try await device.connect(toPort: 5718)
    let stream = FileHandle(fileDescriptor: connection.fileDescriptor, closeOnDealloc: false)
    let nonce = UUID().uuidString.lowercased()
    let jobID = UUID().uuidString.lowercased()
    let recipe = job != nil ? "buildlens-sealed-job.v1" : stackSmoke ? "buildlens-template09-stack-smoke.v2" : servicesGate ? "buildlens-service-preparation-gate.v1" : browserGate ? "buildlens-browser-renderer-gate.v1" : dependencies ? "buildlens-locked-dependency-probe.v1" : boundary ? "buildlens-narrow-http-probe.v1" : runtime
        ? "buildlens-offline-runtime-probe.v1" : "buildlens-supervisor-privilege-probe.v1"
    let request = SHA256.hash(data: Data(recipe.utf8))
        .map { String(format: "%02x", $0) }.joined()
    let key = SymmetricKey(size: .bits256)
    let scope: [String: Any] = ["nonce": nonce, "job": jobID, "request": request]
    var frame = scope
    frame["sequence"] = 0
    frame["payload"] = [
        "kind": "start", "recipe": request, "input_manifest": job?.input_manifest ?? inputManifest,
        "environment": job?.environment ?? environment,
    ]
    if servicesGate {
        guard let profile = profile, profile.utf8.count == 64,
              profile.utf8.allSatisfy(Set("0123456789abcdef".utf8).contains)
        else { throw ProbeError.invalidInput }
        var payload = frame["payload"] as! [String: Any]
        payload["profile"] = profile
        frame["payload"] = payload
    }
    try stream.write(contentsOf: key.withUnsafeBytes { Data($0) })
    try stream.write(contentsOf: Data((nonce + jobID + request).utf8))
    let body = try JSONSerialization.data(withJSONObject: frame, options: [.sortedKeys])
    var tag = Data(HMAC<SHA256>.authenticationCode(for: channelData("host", body), using: key))
    if rejectAuthentication {
        tag[0] ^= 1
    }
    var length = UInt32(tag.count + body.count).bigEndian
    try stream.write(contentsOf: withUnsafeBytes(of: &length) { Data($0) })
    try stream.write(contentsOf: tag + body)

    if rejectAuthentication {
        guard (try stream.read(upToCount: 1) ?? Data()).isEmpty else {
            throw ProbeError.supervisorProtocol("unauthenticated request produced an observation")
        }
        withExtendedLifetime(connection) {}
        return
    }
    if let job = job {
        let box = JobRead()
        DispatchQueue.global().async {
            let result = Result { try readJob(stream, key: key, scope: scope, maximum: job.output_bytes) }
            Task { @MainActor in box.result = result }
        }
        let deadline = Date().addingTimeInterval(TimeInterval(job.timeout))
        var cancelledAt: Date? = nil
        while box.result == nil {
            if cancelledAt == nil && (Date() >= deadline || FileManager.default.fileExists(atPath: job.cancel_path)) {
                try sendFrame(stream, key: key, scope: scope, sequence: 1, payload: ["kind": "cancel"])
                cancelledAt = Date()
            }
            if let cancelledAt = cancelledAt, Date().timeIntervalSince(cancelledAt) > 3 {
                shutdown(connection.fileDescriptor, SHUT_RDWR)
                throw ProbeError.supervisorProtocol("job cleanup deadline")
            }
            try await Task.sleep(for: .milliseconds(25))
        }
        jobObservation = try box.result!.get()
        withExtendedLifetime(connection) {}
        return
    }
    let started = try readSupervisorFrame(stream, key: key, scope: scope, sequence: 0)
    if boundary {
        guard started["kind"] as? String == "child_started",
              let child = started["child"] as? Int, child > 0 else {
            throw ProbeError.supervisorProtocol("missing service process")
        }
        let target = SHA256.hash(data: Data("buildlens-fixture-value.v1".utf8))
            .map { String(format: "%02x", $0) }.joined()
        try sendFrame(
            stream, key: key, scope: scope, sequence: 1,
            payload: ["kind": "probe", "target": target, "value": 17]
        )
        let observed = try readSupervisorFrame(stream, key: key, scope: scope, sequence: 1)
        guard observed["kind"] as? String == "probe_result",
              observed["target"] as? String == target, observed["status"] as? Int == 200,
              let text = observed["body"] as? String, text.utf8.count <= 4096,
              let response = try JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Int],
              response == ["value": 34] else {
            throw ProbeError.supervisorProtocol("independent behavioral assertion failed")
        }
        try sendFrame(stream, key: key, scope: scope, sequence: 2, payload: ["kind": "cancel"])
        let stopped = try readSupervisorFrame(stream, key: key, scope: scope, sequence: 2)
        guard stopped["kind"] as? String == "child_exited",
              stopped["child"] as? Int == child, stopped["outcome"] as? String == "cancelled" else {
            throw ProbeError.supervisorProtocol("service cancellation was not observed")
        }
        withExtendedLifetime(connection) {}
        return
    }
    let exited = try readSupervisorFrame(stream, key: key, scope: scope, sequence: 1)
    guard started["kind"] as? String == "child_started",
          let child = started["child"] as? Int, child > 0,
          exited["kind"] as? String == "child_exited", exited["child"] as? Int == child,
          exited["outcome"] as? String == "exit", exited["code"] as? Int == 0
    else {
        throw ProbeError.supervisorProtocol("workload exit observations did not satisfy the fixture")
    }
    if servicesGate {
        guard let report = exited["service_preparation_gate"] as? [String: Any],
              report["version"] as? String == (stackSmoke ? "template09-stack-smoke-gate.v2" : "template09-preparation-gate.v1"),
              report["profile"] as? String == profile,
              report["frontend_build"] as? Bool == true,
              report["python_imports"] as? Bool == true,
              exited["cgroup_empty"] as? Bool == true
        else { throw ProbeError.supervisorProtocol("service preparation observations missing") }
        if stackSmoke {
            guard report["browser_login_view"] as? Bool == true,
                  report["browser_item_write"] as? Bool == true,
                  report["stack_smoke"] as? Bool == true, report["migrations"] as? Bool == true,
                  report["authentication"] as? Bool == true, report["data_operations"] as? Bool == true,
                  report["frontend_ready"] as? Bool == true
            else { throw ProbeError.supervisorProtocol("stack smoke facts missing") }
        }
        let data = try JSONSerialization.data(withJSONObject: report, options: [.sortedKeys])
        print(String(decoding: data, as: UTF8.self))
    }
    if browserGate {
        guard let report = exited["browser_gate"] as? [String: Any],
              exited["cgroup_empty"] as? Bool == true,
              exited["service_cgroup_empty"] as? Bool == true,
              report["traffic_confined"] as? Bool == true,
              report["renderer_isolation"] as? Bool == true,
              report["browser_children_stopped"] as? Bool == true,
              let count = report["renderer_count"] as? Int, count > 0,
              let renderers = report["renderers"] as? [[String: Any]], renderers.count == count
        else { throw ProbeError.supervisorProtocol("renderer isolation observations missing") }
        guard let capture = report["capture"] as? [String: Any],
              capture["format"] as? String == "png", capture["mask_policy"] as? String == "private-fields.v1",
              capture["masked_elements"] as? Int == 1,
              let encoded = capture["data"] as? String, let png = Data(base64Encoded: encoded),
              png.count <= 8192, png.count >= 33, capture["bytes"] as? Int == png.count,
              let expected = capture["digest"] as? String,
              SHA256.hash(data: png).map({ String(format: "%02x", $0) }).joined() == expected,
              Array(png.prefix(8)) == [137,80,78,71,13,10,26,10],
              Array(png[12..<16]) == [73,72,68,82],
              png[16..<20].reduce(UInt32(0), { ($0 << 8) | UInt32($1) }) == 480,
              png[20..<24].reduce(UInt32(0), { ($0 << 8) | UInt32($1) }) == 240
        else { throw ProbeError.supervisorProtocol("invalid protected masked capture") }
        let data = try JSONSerialization.data(withJSONObject: report, options: [.sortedKeys])
        print(String(decoding: data, as: UTF8.self))
    }
    withExtendedLifetime(connection) {}
}

func readJob(_ stream: FileHandle, key: SymmetricKey, scope: [String: Any], maximum: Int) throws -> [String: Any] {
    let started = try readSupervisorFrame(stream, key: key, scope: scope, sequence: 0)
    guard started["kind"] as? String == "child_started", let child = started["child"] as? Int else {
        throw ProbeError.supervisorProtocol("job start missing")
    }
    var stdout = Data(), stderr = Data(), sequence = 1
    while sequence < 4096 {
        let result = try readSupervisorFrame(stream, key: key, scope: scope, sequence: sequence)
        sequence += 1
        if result["kind"] as? String == "child_exited" {
            guard result["child"] as? Int == child, result["descendants_stopped"] as? Bool == true,
                  let outcome = result["outcome"] as? String,
                  ["exit", "signal", "deadline", "cancelled"].contains(outcome),
                  let code = result["code"] as? Int, (0...255).contains(code) else {
                throw ProbeError.supervisorProtocol("invalid termination")
            }
            var observed: [String: Any] = ["outcome": outcome, "code": code, "stdout": stdout.base64EncodedString(),
                    "stderr": stderr.base64EncodedString(), "truncated": result["truncated"] as? Bool ?? true,
                    "descendants_stopped": true]
            if let probes = result["probes"] as? [[String: Any]] {
                guard probes.count <= 2 else { throw ProbeError.supervisorProtocol("probe count") }
                var bytes = 0
                for probe in probes {
                    guard let status = probe["status"] as? Int, (100...599).contains(status),
                          let body = probe["body"] as? String, let data = Data(base64Encoded: body),
                          data.count <= 4096 else { throw ProbeError.supervisorProtocol("probe payload") }
                    bytes += data.count
                }
                guard bytes <= maximum else { throw ProbeError.supervisorProtocol("probe byte limit") }
                observed["probes"] = probes
                observed["restarts_observed"] = result["restarts_observed"] as? Int ?? 0
                observed["restart_confirmed"] = result["restart_confirmed"] as? Bool ?? false
            }
            return observed
        }
        guard result["kind"] as? String == "output", let encoded = result["data"] as? String,
              let data = Data(base64Encoded: encoded), data.count <= 4096 else {
            throw ProbeError.supervisorProtocol("invalid output frame")
        }
        if result["stream"] as? String == "stdout" { stdout.append(data) }
        else if result["stream"] as? String == "stderr" { stderr.append(data) }
        else { throw ProbeError.supervisorProtocol("unknown output stream") }
        guard stdout.count + stderr.count <= maximum else { throw ProbeError.supervisorProtocol("output limit") }
    }
    throw ProbeError.supervisorProtocol("frame limit")
}

func channelData(_ direction: String, _ body: Data) -> Data {
    Data("BuildLens/supervisor-channel/v1/\(direction):".utf8) + body
}

func sendFrame(
    _ stream: FileHandle, key: SymmetricKey, scope: [String: Any], sequence: Int,
    payload: [String: Any]
) throws {
    var frame = scope
    frame["sequence"] = sequence
    frame["payload"] = payload
    let body = try JSONSerialization.data(withJSONObject: frame, options: [.sortedKeys])
    guard body.count <= 16 * 1024 else { throw ProbeError.supervisorProtocol("frame limit") }
    let tag = Data(HMAC<SHA256>.authenticationCode(for: channelData("host", body), using: key))
    var length = UInt32(body.count+tag.count).bigEndian
    try stream.write(contentsOf: withUnsafeBytes(of: &length) { Data($0) })
    try stream.write(contentsOf: tag+body)
}

func readExact(_ stream: FileHandle, _ length: Int) throws -> Data {
    var result = Data()
    while result.count < length {
        guard let chunk = try stream.read(upToCount: length - result.count), !chunk.isEmpty else {
            throw ProbeError.supervisorProtocol("truncated frame")
        }
        result.append(chunk)
    }
    return result
}

func readSupervisorFrame(
    _ stream: FileHandle, key: SymmetricKey, scope: [String: Any], sequence: Int
) throws -> [String: Any] {
    let header = try readExact(stream, 4)
    let length = header.reduce(0) { ($0 << 8) | Int($1) }
    guard length > 32, length <= 32 + 16 * 1024 else {
        throw ProbeError.supervisorProtocol("invalid frame length")
    }
    let packet = try readExact(stream, length)
    let body = Data(packet.dropFirst(32))
    guard HMAC<SHA256>.isValidAuthenticationCode(
        packet.prefix(32), authenticating: channelData("supervisor", body), using: key
    ), let frame = try JSONSerialization.jsonObject(with: body) as? [String: Any],
       frame["sequence"] as? Int == sequence,
       scope.allSatisfy({ frame[$0.key] as? String == $0.value as? String }),
       let payload = frame["payload"] as? [String: Any]
    else {
        throw ProbeError.supervisorProtocol("invalid authentication, scope, or frame")
    }
    return payload
}

@main
struct Feasibility {
    @MainActor
    static func main() async {
        let arguments = Array(CommandLine.arguments.dropFirst())
        do {
            switch arguments.first {
            case "execute" where arguments.count == 8 || arguments.count == 13:
                let descriptor = open(arguments[1], O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
                guard descriptor >= 0 else { throw ProbeError.invalidInput }
                let configFile = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
                let data = try configFile.read(upToCount: 8193) ?? Data()
                try configFile.close()
                guard data.count <= 8192 else { throw ProbeError.invalidInput }
                let job = try JSONDecoder().decode(SealedJob.self, from: data)
                if let visual = job.visual_protocol {
                    guard visual == "visual-capture.v1", job.service_profile != nil,
                          job.output_bytes == 393216 else { throw ProbeError.invalidInput }
                } else if job.service_profile != nil && job.output_bytes > 65536 {
                    throw ProbeError.invalidInput
                }
                guard (job.service_profile == nil && arguments.count == 8) ||
                      (job.service_profile == arguments.last && arguments.count == 13)
                else { throw ProbeError.invalidInput }
                guard (1...1800).contains(job.timeout), (1...8).contains(job.vcpus),
                      (512...32768).contains(job.memory_mib), (2...4194304).contains(job.output_bytes),
                      job.input_manifest.utf8.count == 64, job.environment.utf8.count == 64 else {
                    throw ProbeError.invalidInput
                }
                alarm(UInt32(job.timeout + 30))
                let stopped = try await boot(Array(arguments.dropFirst(2)), supervisor: true,
                                             servicesGate: job.service_profile != nil, job: job)
                alarm(0)
                var result = jobObservation ?? [:]
                result["vm_stopped"] = stopped
                result["input_manifest"] = job.input_manifest
                result["environment"] = job.environment
                let output = try JSONSerialization.data(withJSONObject: result, options: [.sortedKeys])
                print(String(decoding: output, as: UTF8.self))
                exit(stopped ? 0 : 2)
            case "host" where arguments.count == 2:
                try probeFilesystem(URL(fileURLWithPath: arguments[1], isDirectory: true))
                let supported = VZVirtualMachine.isSupported
                print("{\"virtualization_supported\":\(supported),\"apfs_primitives_observed\":true}")
                exit(supported ? 0 : 2)
            case "boot":
                alarm(30)
                let stopped = try await boot(Array(arguments.dropFirst()))
                alarm(0)
                print("{\"guest_init_observed\":true,\"vm_stopped\":\(stopped)}")
                exit(stopped ? 0 : 2)
            case "supervisor", "supervisor-reject", "runtime", "runtime-reject", "boundary", "dependencies", "browser-gate", "services-gate", "stack-smoke":
                alarm((arguments.first == "services-gate" || arguments.first == "stack-smoke") ? 150 : arguments.first == "browser-gate" ? 90 : 30)
                let rejectAuthentication = arguments.first == "supervisor-reject"
                let stopped = try await boot(
                    Array(arguments.dropFirst()), supervisor: true,
                    rejectAuthentication: rejectAuthentication, runtime: arguments.first == "runtime",
                    rejectProvisioning: arguments.first == "runtime-reject",
                    boundary: arguments.first == "boundary", dependencies: arguments.first == "dependencies",
                    browserGate: arguments.first == "browser-gate", servicesGate: arguments.first == "services-gate" || arguments.first == "stack-smoke", stackSmoke: arguments.first == "stack-smoke"
                )
                alarm(0)
                let outcome = arguments.first == "stack-smoke" ? "authenticated_service_stack_smoke" : arguments.first == "services-gate" ? "authenticated_service_preparation_gate" : arguments.first == "browser-gate" ? "authenticated_browser_renderer_gate" : arguments.first == "dependencies" ? "locked_arm64_dependency_probe"
                    : arguments.first == "boundary" ? "independent_boundary_probe"
                    : arguments.first == "runtime-reject" ? "unsigned_package_rejected"
                    : rejectAuthentication
                    ? "unauthenticated_start_rejected"
                    : (arguments.first == "runtime"
                        ? "offline_python_typescript_probe" : "authenticated_supervisor_probe")
                print("{\"\(outcome)\":true,\"vm_stopped\":\(stopped)}")
                exit(stopped ? 0 : 2)
            default:
                throw ProbeError.invalidInput
            }
        } catch {
            if arguments.first == "execute" || arguments.first == "browser-gate" || arguments.first == "services-gate" || arguments.first == "stack-smoke" {
                print("{\"vm_stopped\":\(observedJobStop),\"failed\":true}")
            }
            fputs("BuildLens feasibility check failed (\(error))\n", stderr)
            exit(2)
        }
    }
}
