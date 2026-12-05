"""Python steps of the release build, which build_release.sh runs with the dev env's interpreter.

bundle.py prune <env copy> <runtime.toml>   Cut the copied pixi env down to what the app runs.
bundle.py fix-rpaths <folder>               Delete every absolute LC_RPATH outside /usr/lib and /System.
bundle.py audit <folder> <min macOS>        Fail on any load path that leaves the folder, or any newer minos.
bundle.py machos <folder>                   Print every Mach-O file, NUL-separated, deepest first.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import shutil
import subprocess
import sys
import tomllib
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

PYTHON = "python3.12"
SITE = Path("lib") / PYTHON / "site-packages"
SYSTEM_PREFIXES = ("/usr/lib/", "/System/")
# Map each load command to the otool field that names the oldest macOS an image runs on.
MINOS = {"LC_BUILD_VERSION": "minos", "LC_VERSION_MIN_MACOSX": "version"}
# Map each load command to whether its target may be missing, which is true only for weak loads.
LOADS = {"LC_LOAD_DYLIB": False, "LC_REEXPORT_DYLIB": False, "LC_LOAD_UPWARD_DYLIB": False, "LC_LOAD_WEAK_DYLIB": True}
ARCH = "arm64"
OTOOL = "/usr/bin/otool"
INSTALL_NAME_TOOL = "/usr/bin/install_name_tool"
MACHO_MAGICS = {b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce"}
FAT_MAGICS = {b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"}
# Java class files share the fat magic, but their next word is a version number that is far larger than this.
FAT_MAX_ARCHS = 20
LOADER = "@loader_path"
EXECUTABLE = "@executable_path"
RPATH = "@rpath/"
MAIN_EXECUTABLE = Path("Contents") / "MacOS"


class BundleError(RuntimeError):
    pass


def runtime_names(site: Path, root: str, excluded: set[str]) -> set[str]:
    """Return `root` and everything it needs, leaving out the excluded names and whatever only they need."""
    dists = {canonicalize_name(d.metadata["Name"]): d for d in importlib.metadata.distributions(path=[str(site)])}
    keep: set[str] = set()
    seen: set[tuple[str, frozenset[str]]] = set()
    todo = [(canonicalize_name(root), frozenset[str]())]
    while todo:
        name, extras = todo.pop()
        if name in excluded or (name, extras) in seen:
            continue
        seen.add((name, extras))
        if name not in dists:
            raise BundleError(f"{name} is required but not installed in {site}")
        keep.add(name)
        for line in dists[name].requires or []:
            req = Requirement(line)
            if req.marker is None or any(req.marker.evaluate({"extra": e}) for e in {"", *extras}):
                todo.append((canonicalize_name(req.name), frozenset(req.extras)))
    return keep


def remove_dist(env: Path, dist: importlib.metadata.Distribution) -> None:
    files = dist.files
    if files is None:
        raise BundleError(f"{dist.metadata['Name']} has no RECORD, so its files are unknown")
    for record in files:
        path = Path(str(dist.locate_file(record))).resolve()
        if path.is_relative_to(env) and (path.is_file() or path.is_symlink()):
            path.unlink()
    for info in {Path(str(dist.locate_file(r.parts[0]))) for r in files if r.parts[0].endswith(".dist-info")}:
        if info.is_dir():  # RECORD may not list itself or its folder, so remove the folder whole.
            shutil.rmtree(info)


def remove_empty_dirs(top: Path) -> None:
    for folder in sorted((p for p in top.rglob("*") if p.is_dir() and not p.is_symlink()), reverse=True):
        if not any(folder.iterdir()):
            folder.rmdir()


def prune_pypi(env: Path, root: str, excluded: set[str]) -> list[str]:
    site = env / SITE
    keep = runtime_names(site, root, excluded)
    removed = []
    for dist in importlib.metadata.distributions(path=[str(site)]):
        name = canonicalize_name(dist.metadata["Name"])
        if name not in keep:
            remove_dist(env, dist)
            removed.append(name)
    remove_empty_dirs(site)
    return sorted(removed)


def prune_conda(env: Path, excluded: set[str]) -> list[str]:
    removed: list[str] = []
    for meta in sorted((env / "conda-meta").glob("*.json")):
        record = json.loads(meta.read_text())
        package = str(record["name"])
        if package not in excluded:
            continue
        for name in record.get("files", []):
            path = env / name
            if path.is_file() or path.is_symlink():
                path.unlink()
        meta.unlink()
        removed.append(package)
    if missing := excluded - set(removed):
        raise BundleError(f"conda packages to exclude are not in the env: {', '.join(sorted(missing))}")
    return removed


def remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def prune(env: Path, config: Path) -> None:
    rules = tomllib.loads(config.read_text())
    env = env.resolve()
    pypi = prune_pypi(env, rules["pypi"]["root"], {canonicalize_name(n) for n in rules["pypi"]["exclude"]})
    conda = prune_conda(env, set(rules["conda"]["exclude"]))
    for pattern in rules["paths"]["remove"]:
        for path in sorted(env.glob(pattern), key=lambda p: len(p.parts), reverse=True):
            remove_path(path)
    for path in (env / "bin").iterdir():
        if path.name not in rules["paths"]["keep_bin"]:
            remove_path(path)
    remove_empty_dirs(env)
    print(f"pruned PyPI: {' '.join(pypi)}")
    print(f"pruned conda: {' '.join(conda)}")


def is_macho(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as f:
        head = f.read(8)
    if head[:4] in MACHO_MAGICS:
        return True
    return head[:4] in FAT_MAGICS and 0 < int.from_bytes(head[4:8], "big") <= FAT_MAX_ARCHS


def machos(top: Path) -> list[Path]:
    """Return every Mach-O under `top`, deepest first, so nested files are signed before the code that seals them."""
    found = [p for p in top.rglob("*") if is_macho(p)]
    return sorted(found, key=lambda p: (-len(p.parts), str(p)))


@dataclass
class Image:
    path: Path
    loads: list[tuple[str, bool]] = field(default_factory=list)  # (install name, weak)
    rpaths: list[str] = field(default_factory=list)
    minos: str = ""  # The oldest macOS the image runs on, or empty if the image does not say.


def read_image(path: Path) -> Image:
    out = subprocess.run([OTOOL, "-arch", ARCH, "-l", str(path)], capture_output=True, text=True, check=False)
    if out.returncode != 0:
        raise BundleError(f"otool cannot read the {ARCH} slice of {path}: {out.stderr.strip()}")
    image = Image(path)
    command = ""
    for line in out.stdout.splitlines():
        words = line.split()
        if words[:1] == ["cmd"]:
            command = words[1]
        elif command in LOADS and words[:1] == ["name"]:
            image.loads.append((words[1], LOADS[command]))
        elif command == "LC_RPATH" and words[:1] == ["path"]:
            image.rpaths.append(words[1])
        elif command in MINOS and words[:1] == [MINOS[command]]:
            image.minos = words[1]
    return image


def fix_rpaths(top: Path) -> None:
    """Delete each absolute LC_RPATH outside the system, since on another Mac it points nowhere or somewhere hostile."""
    deleted = 0
    for path in machos(top):
        for rpath in read_image(path).rpaths:
            if outside(rpath):
                subprocess.run([INSTALL_NAME_TOOL, "-delete_rpath", rpath, str(path)], capture_output=True, check=True)
                deleted += 1
    print(f"deleted {deleted} absolute rpaths")


def expand(name: str, image: Path, executable: Path) -> Path | None:
    if name.startswith(LOADER):
        return image.parent / name.removeprefix(LOADER).lstrip("/")
    if name.startswith(EXECUTABLE):
        return executable.parent / name.removeprefix(EXECUTABLE).lstrip("/")
    return None


def outside(rpath_or_name: str) -> bool:
    return not rpath_or_name.startswith("@") and not rpath_or_name.startswith(SYSTEM_PREFIXES)


@dataclass
class LoadGraph:
    """Hold the bundle's images and record which image loads which as the loads resolve."""

    top: Path
    images: dict[Path, Image]
    executable: Path
    loaders: dict[Path, set[Path]] = field(default_factory=lambda: defaultdict(set))

    def rpaths_of(self, path: Path, seen: set[Path]) -> list[Path]:
        """Return the rpaths dyld tries for an @rpath load from `path`, its own first and then its loaders'."""
        seen.add(path)
        own = [d for r in self.images[path].rpaths if (d := expand(r, path, self.executable)) is not None]
        return own + [d for loader in self.loaders[path] - seen for d in self.rpaths_of(loader, seen)]

    def resolve(self, image: Image, name: str) -> bool:
        """Return whether the load resolves inside the bundle.

        A hit is recorded as a loader so that the target's own @rpath loads can search this image's rpaths.
        """
        if (target := expand(name, image.path, self.executable)) is not None:
            hits = [target]
        else:
            hits = [d / name.removeprefix(RPATH) for d in self.rpaths_of(image.path, set())]
        hit = next((h.resolve() for h in hits if h.exists() and h.resolve().is_relative_to(self.top)), None)
        if hit is not None:
            self.loaders[hit].add(image.path)
        return hit is not None


def version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def audit(top: Path, min_macos: str) -> tuple[list[str], str]:
    """List the problems in the bundle at `top`, and return them with the newest minos found.

    A problem is a load path that leaves `top` or does not resolve inside it, or an image that needs a macOS newer
    than `min_macos`. Weak loads are allowed to be missing.
    """
    top = top.resolve()
    images = {p.resolve(): read_image(p.resolve()) for p in machos(top)}
    main = [p for p in images if p.parent.parts[-2:] == MAIN_EXECUTABLE.parts]
    graph = LoadGraph(top, images, main[0] if main else top / MAIN_EXECUTABLE / "none")
    problems = [
        f"{i.path.relative_to(top)}: absolute rpath {r}" for i in images.values() for r in i.rpaths if outside(r)
    ]
    problems += [
        f"{i.path.relative_to(top)} loads {n}, outside the bundle"
        for i in images.values()
        for n, _ in i.loads
        if outside(n)
    ]
    pending = [(i, n, weak) for i in images.values() for n, weak in i.loads if n.startswith("@")]
    changed = True
    while changed:  # A resolved load can make another @rpath load resolvable, so repeat until nothing changes.
        unresolved = [(i, n, weak) for i, n, weak in pending if not graph.resolve(i, n)]
        changed, pending = len(unresolved) < len(pending), unresolved
    problems += [f"{i.path.relative_to(top)} loads {n}, which does not resolve" for i, n, weak in pending if not weak]
    problems += [
        f"{i.path.relative_to(top)} needs macOS {i.minos}, newer than {min_macos}"
        for i in images.values()
        if i.minos and version(i.minos) > version(min_macos)
    ]
    return problems, max((i.minos for i in images.values() if i.minos), key=version, default="none")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="bundle.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="step", required=True)
    p = sub.add_parser("prune")
    p.add_argument("env", type=Path)
    p.add_argument("config", type=Path)
    steps = {step: sub.add_parser(step) for step in ("fix-rpaths", "audit", "machos")}
    for step in steps.values():
        step.add_argument("folder", type=Path)
    steps["audit"].add_argument("min_macos")
    args = parser.parse_args(argv)
    try:
        if args.step == "prune":
            prune(args.env, args.config)
        elif args.step == "fix-rpaths":
            fix_rpaths(args.folder)
        elif args.step == "machos":
            sys.stdout.write("".join(f"{p}\0" for p in machos(args.folder)))
        else:
            problems, newest = audit(args.folder, args.min_macos)
            count = len(machos(args.folder))
            for problem in problems:
                print(f"audit: {problem}", file=sys.stderr)
            print(
                f"audit: {count} Mach-O files, newest minos {newest}, {len(problems)} load paths outside the bundle"
                f" or unresolved or images newer than macOS {args.min_macos}"
            )
            return 1 if problems else 0
    except BundleError as e:
        print(f"bundle.py: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
