from __future__ import annotations

import ast
import subprocess
import sys

from tests import support

HARNESS_LIBRARIES = {"jiwer", "pyarrow", "wordfreq", "marimo", "whisper_normalizer", "mlx_audio", "transformers"}
# The tool must not load these, because llvmlite's JIT dies under the hardened runtime.
LIBROSA = {"librosa", "numba", "llvmlite", "scipy", "sklearn"}


def imports() -> dict[str, set[str]]:
    """Map each package module, by dotted name, to the package modules it imports."""
    return {name: support.imported(source) for name, source in support.sources().items()}


def test_the_import_graph_has_no_cycle() -> None:
    graph = imports()
    done: set[str] = set()

    def visit(module: str, path: tuple[str, ...]) -> None:
        assert module not in path, f"import cycle: {' -> '.join((*path, module))}"
        if module not in done:
            for imported in graph.get(module, set()):
                visit(imported, (*path, module))
            done.add(module)

    for module in graph:
        visit(module, ())
    assert support.existing({"cli", "loop", "dictation", "paste", "macos"})


def test_the_tool_loads_none_of_the_harness_libraries_nor_librosa() -> None:
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, secretarybird.cli, secretarybird.check; print(*sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert "secretarybird.engine" in loaded
    assert not {name.partition(".")[0] for name in loaded} & (HARNESS_LIBRARIES | LIBROSA)


PYOBJC = {"AppKit", "ApplicationServices", "Foundation", "LocalAuthentication", "Quartz", "Security", "objc"}
PLATFORM = ("macos", "pill", "ui")
ROOTS = {"__init__", "__main__", "cli", "startup", "app", "check", "standins"}
PYOBJC_ROOTS = {"app"}
# The core layer is every top-level module except the roots. The roots may import anything.
MAY_NOT_IMPORT = {"core": set(PLATFORM), "macos": {"pill", "ui"}, "pill": {"ui"}, "ui": set(), "root": set()}
EXCEPTION_LOGGERS = {"app", "logs", "dbkey"}  # The crash hooks, and dbkey.start, which never sees dictated text.


def layer(module: str) -> str:
    top = module.partition(".")[0]
    if top in PLATFORM:
        return top
    return "root" if module in ROOTS else "core"


def pyobjc(source: str) -> set[str]:
    """Return the PyObjC modules that a source imports, either with an import statement or by name in a string."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {a.name.partition(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            found.add(node.module.partition(".")[0])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value)
    return found & PYOBJC


def test_each_layer_imports_only_what_its_rule_allows() -> None:
    support.existing(ROOTS | PYOBJC_ROOTS | EXCEPTION_LOGGERS)
    broken = [
        f"{module} -> {imported}"
        for module, found in imports().items()
        for imported in found
        if imported.partition(".")[0] in MAY_NOT_IMPORT[layer(module)]
    ]
    assert broken == []


def test_only_the_platform_packages_and_app_modes_roots_import_pyobjc() -> None:
    found = {name: pyobjc(source) for name, source in support.sources().items()}
    assert {n for n, used in found.items() if used and layer(n) in {"core", "root"}} == PYOBJC_ROOTS


def test_only_the_keychain_module_imports_security() -> None:
    """Check this so that the test guard on `keychain.security` covers every Keychain call."""
    found = {name for name, source in support.sources().items() if "Security" in support.imported_names(source)}
    assert found == {"macos.keychain"}


NETWORK = ("urllib.request", "urllib.error", "http", "socket", "ssl", "truststore", "httpx", "requests", "aiohttp")


def network_imports(source: str) -> set[str]:
    """Return the modules that a source imports that can reach the network. urllib.parse cannot."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module is not None and not node.level:
            names |= {f"{node.module}.{a.name}" for a in node.names} | {node.module}
    return {n for n in names if n.startswith(NETWORK)}


def test_only_the_model_download_imports_anything_that_reaches_the_network() -> None:
    found = {name for name, source in support.sources().items() if network_imports(source)}
    assert found == {"model_files"}


def test_every_package_file_is_a_docstring_only() -> None:
    """Allow no re-exports, so that a test's stand-in replaces the name in the module that reads it."""
    packages = [name for name in support.sources() if name in PLATFORM]
    assert sorted(packages) == sorted(PLATFORM)
    for name in packages:
        (only,) = ast.parse(support.sources()[name]).body
        assert isinstance(only, ast.Expr), name
        assert isinstance(only.value, ast.Constant), name


def test_no_module_logs_an_exceptions_message() -> None:
    """An error's message can quote dictated text, so modules must log only type names."""
    found = {
        name: support.calls_named(source, {"exception"})
        for name, source in support.sources().items()
        if name not in EXCEPTION_LOGGERS
    }
    assert {name: calls for name, calls in found.items() if calls} == {}
