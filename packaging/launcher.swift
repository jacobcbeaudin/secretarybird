// Secretarybird.app's executable: loads libpython in-process, so grants and app events reach Python.
// Every input comes from the signed Info.plist. A dev build names its repo (SBRepoPath) and runs that repo's pixi env;
// a release build has no SBRepoPath and runs its own copy in Contents/Resources/python.
import Foundation

let LOG_ROTATE_BYTES: UInt64 = 5 * 1024 * 1024  // then the log moves to <log>.1
let LOG_MODE: mode_t = 0o600
let PYTHON = "python3.12"  // as pinned in pyproject.toml
let PYTHON_FOLDER = "python"  // Contents/Resources/python
let EXIT_NO_PYTHON: Int32 = 70  // EX_SOFTWARE
let ALERT_WAITS_FOREVER: CFTimeInterval = 0
let info = Bundle.main.infoDictionary ?? [:], fm = FileManager.default
let repo = info["SBRepoPath"] as? String
let home = repo.map { $0 + "/.pixi/envs/default" } ?? (Bundle.main.resourcePath ?? "") + "/" + PYTHON_FOLDER
let dylib = home + "/lib/lib\(PYTHON).dylib"
let logPath = ((info["SBLogPath"] as? String ?? "") as NSString).expandingTildeInPath
let args = info["SBPythonArgs"] as? [String] ?? ["-P", "-s", "-m", "secretarybird", "app"]  // no cwd, no user site
// the release bundle is sealed: whatever its args, Python writes no bytecode into it and reads no user site
let sealed: [(String, String)] = repo == nil ? [("PYTHONDONTWRITEBYTECODE", "1"), ("PYTHONNOUSERSITE", "1")] : []
try? fm.createDirectory(atPath: (logPath as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
if let size = (try? fm.attributesOfItem(atPath: logPath))?[.size] as? UInt64, size >= LOG_ROTATE_BYTES {
    _ = rename(logPath, logPath + ".1")
}
let fd = open(logPath, O_WRONLY | O_CREAT | O_APPEND, LOG_MODE)
if fd >= 0 { fchmod(fd, LOG_MODE); dup2(fd, STDOUT_FILENO); dup2(fd, STDERR_FILENO); close(fd) }
// no inherited setting (launchctl setenv, open --env) steers the interpreter, its libraries or git; only these
let STRIPPED = ["PYTHON", "DYLD_", "OPENSSL", "SSL_CERT", "HF_", "GIT_"]
for key in ProcessInfo.processInfo.environment.keys where STRIPPED.contains(where: key.hasPrefix) { unsetenv(key) }
for (key, value) in [("PYTHONHOME", home), ("PYTHONEXECUTABLE", home + "/bin/" + PYTHON), ("HF_HUB_OFFLINE", "1"),
                     ("PYTHONFAULTHANDLER", "1"), ("PYTHONUNBUFFERED", "1")] + sealed { setenv(key, value, 1) }
fm.changeCurrentDirectoryPath(repo ?? NSHomeDirectory())
guard let lib = dlopen(dylib, RTLD_NOW | RTLD_GLOBAL), let start = dlsym(lib, "Py_BytesMain") else {
    let reason = "Secretarybird could not load \(dylib): " + (dlerror().map { String(cString: $0) } ?? "no reason")
    let noAlert = info["SBNoAlert"] as? Bool == true
    FileHandle.standardError.write((reason + (noAlert ? "\nalert skipped: SBNoAlert\n" : "\n")).data(using: .utf8)!)
    if !noAlert { CFUserNotificationDisplayAlert(ALERT_WAITS_FOREVER, kCFUserNotificationStopAlertLevel, nil, nil, nil,
        "Secretarybird cannot start" as CFString, reason as CFString, nil, nil, nil, nil) }
    exit(EXIT_NO_PYTHON)
}
typealias Main = @convention(c) (Int32, UnsafeMutablePointer<UnsafeMutablePointer<CChar>?>?) -> Int32
var argv: [UnsafeMutablePointer<CChar>?] = ([CommandLine.arguments[0]] + args).map { strdup($0) } + [nil]
exit(unsafeBitCast(start, to: Main.self)(Int32(argv.count - 1), &argv))
