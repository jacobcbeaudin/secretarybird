"""Write the release bundle's Acknowledgements.md and Credits.html, and copy the conda packages' licence texts.

    notices.py <Resources folder> <source env> <version> <commit>

A package with no licence file is listed under "Missing licence files" instead of being left out silently.
"""

from __future__ import annotations

import html
import importlib.metadata
import json
import shutil
import sys
import tomllib
from pathlib import Path
from string import Template

from packaging.utils import canonicalize_name

PYTHON = "python3.12"
SITE = Path("lib") / PYTHON / "site-packages"
BUNDLE_PYTHON = "python"  # Must match PYTHON_FOLDER in the launcher.
OUT_NAME = "Acknowledgements.md"
CREDITS_NAME = "Credits.html"  # The standard About panel reads this file.
SHORT_REVISION = 7
CONDA_LICENSES = Path("Licenses") / "conda"
CONDA_LICENSE_FOLDER = Path("info") / "licenses"
LICENSE_PREFIXES = ("LICEN", "COPYING", "NOTICE", "AUTHORS")
LICENSE_FOLDER = "licenses"
SHORT_LICENSE = 80  # A longer License field holds the licence text, not its name.
CLASSIFIER = "License :: "
SELF = "secretarybird"
HERE = Path(__file__).parent
MODEL = HERE.parents[1] / "src" / "secretarybird" / "assets" / "model.toml"
RULES = HERE / "runtime.toml"
TEMPLATE = HERE / "ACKNOWLEDGEMENTS.in.md"
CREDITS_TEMPLATE = HERE / "CREDITS.in.html"
SOXR = "soxr"
EXPECTED = (
    "_soundfile_data/COPYING",
    "_soundfile_data/libsndfile_arm64.dylib",
    "licensing/license_notes.md",
    "soxr/soxr_ext.abi3.so",
)  # The LGPL section names these files, so the build fails if a wheel moves one.


SHARED_LICENCES = {
    "pyobjc-core": "pyobjc-framework-cocoa",
    "pyobjc-framework-applicationservices": "pyobjc-framework-cocoa",
    "pyobjc-framework-security": "pyobjc-framework-cocoa",
}  # Map each wheel that has no licence file to the wheel from the same project that has it.
# The wheel leaves out the licences of the libraries it links statically.
BUILT_IN = {"sqlcipher3": ("SQLCipher.md", "OpenSSL.txt")}
BUILT_IN_SOURCE = HERE / "licenses"
BUILT_IN_LICENSES = Path("Licenses")
NO_TEXT = {"blessing": "public domain: no licence text to reproduce"}  # SQLite uses the blessing.


class NoticeError(RuntimeError):
    pass


def licence(meta: importlib.metadata.PackageMetadata) -> str:
    if expression := str(meta.get("License-Expression") or ""):
        return expression
    if (field := str(meta.get("License") or "")) and len(field) <= SHORT_LICENSE and "\n" not in field:
        return field
    classifiers = [str(c).split(" :: ")[-1] for c in meta.get_all("Classifier") or [] if str(c).startswith(CLASSIFIER)]
    return " / ".join(classifiers) or "not stated"


def licence_files(dist: importlib.metadata.Distribution) -> list[str]:
    return sorted(
        str(f)
        for f in dist.files or []
        if f.parts[0].endswith(".dist-info")
        and (f.name.upper().startswith(LICENSE_PREFIXES) or LICENSE_FOLDER in f.parts[1:-1])
    )


def table(header: tuple[str, ...], rows: list[tuple[str, ...]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def html_rows(rows: list[tuple[str, ...]]) -> str:
    """Return the name, version and licence of each row as escaped HTML table rows."""
    return "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in row[:3]) + "</tr>" for row in rows)


def credits_page(
    version: str, commit: str, revision: str, pypi_rows: list[tuple[str, ...]], conda_rows: list[tuple[str, ...]]
) -> str:
    return Template(CREDITS_TEMPLATE.read_text()).substitute(
        version=html.escape(version),
        commit=html.escape(commit),
        model_short=html.escape(revision[:SHORT_REVISION]),
        pypi_rows=html_rows(pypi_rows),
        conda_rows=html_rows(conda_rows),
    )


def built_in(name: str, resources: Path) -> list[str]:
    """Copy the licences of the libraries that `name` links statically into Resources and return their paths."""
    paths = []
    for text in BUILT_IN.get(name, ()):
        dest = resources / BUILT_IN_LICENSES / name / text
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(BUILT_IN_SOURCE / text, dest)
        paths.append(f"`{BUILT_IN_LICENSES / name / text}`")
    return paths


def pypi(site: Path, resources: Path) -> tuple[list[tuple[str, ...]], list[str], dict[str, str]]:
    rows: list[tuple[str, ...]] = []
    missing: list[str] = []
    versions: dict[str, str] = {}
    dists = {str(canonicalize_name(d.metadata["Name"])): d for d in importlib.metadata.distributions(path=[str(site)])}
    for name, dist in sorted(dists.items()):
        versions[name] = dist.version
        if name == SELF:
            continue
        files = licence_files(dist)
        if not files and (shared := dists.get(SHARED_LICENCES.get(name, ""))) is not None:
            files = licence_files(shared)
        if not files:
            missing.append(f"{dist.metadata['Name']} {dist.version} (PyPI, {licence(dist.metadata)})")
        paths = ", ".join([*(f"`{BUNDLE_PYTHON}/{SITE}/{f}`" for f in files), *built_in(name, resources)])
        paths = paths or "none in the wheel"
        rows.append((dist.metadata["Name"], dist.version, licence(dist.metadata), paths))
    return rows, missing, versions


def conda(source: Path, excluded: set[str], resources: Path) -> tuple[list[tuple[str, ...]], list[str], str]:
    rows: list[tuple[str, ...]] = []
    missing: list[str] = []
    python_version = ""
    for meta in sorted((source / "conda-meta").glob("*.json")):
        record = json.loads(meta.read_text())
        name, version = str(record["name"]), str(record["version"])
        if name in excluded:
            continue
        if name == "python":
            python_version = version
        extracted = record.get("extracted_package_dir")
        cached = Path(extracted) / CONDA_LICENSE_FOLDER if extracted else None
        dest = resources / CONDA_LICENSES / name
        if (reason := NO_TEXT.get(str(record.get("license")))) is not None:
            where = reason
        elif cached is not None and cached.is_dir() and any(cached.iterdir()):
            shutil.copytree(cached, dest, dirs_exist_ok=True)
            where = f"`{CONDA_LICENSES / name}/`"
        else:
            missing.append(f"{name} {version} (conda-forge, {record.get('license')}): not in the package cache")
            where = "missing"
        rows.append((name, version, str(record.get("license", "not stated")), where))
    return rows, missing, python_version


def library_versions() -> dict[str, str]:
    """Return the libsndfile and libsoxr versions, read from the dev env's copies of the same wheels."""
    import soundfile
    import soxr

    return {"libsndfile_version": soundfile.__libsndfile_version__, "libsoxr_version": soxr.__libsoxr_version__}


def write(resources: Path, source: Path, version: str, commit: str) -> Path:
    site = resources / BUNDLE_PYTHON / SITE
    if absent := [f for f in EXPECTED if not (site / f).exists()]:
        raise NoticeError(f"the LGPL section names files the bundle no longer has: {', '.join(absent)}")
    excluded = set(tomllib.loads(RULES.read_text())["conda"]["exclude"])
    pypi_rows, pypi_missing, versions = pypi(site, resources)
    conda_rows, conda_missing, python_version = conda(source, excluded, resources)
    missing = pypi_missing + conda_missing
    revision = tomllib.loads(MODEL.read_text())["revision"]
    header = ("Package", "Version", "Licence", "Licence files")
    text = Template(TEMPLATE.read_text()).substitute(
        version=version,
        commit=commit,
        model_revision=revision,
        site=str(SITE),
        soxr_version=versions[SOXR],
        python_version=python_version,
        pypi_table=table(header, pypi_rows),
        conda_table=table(header, conda_rows),
        missing="\n".join(f"- {m}" for m in missing) or "None.",
        **library_versions(),
    )
    out = resources / OUT_NAME
    out.write_text(text)
    (resources / CREDITS_NAME).write_text(credits_page(version, commit, revision, pypi_rows, conda_rows))
    for line in missing:
        print(f"notices: no licence file: {line}", file=sys.stderr)
    return out


def main(argv: list[str]) -> int:
    resources, source, version, commit = argv
    try:
        out = write(Path(resources), Path(source), version, commit)
    except NoticeError as e:
        print(f"notices.py: {e}", file=sys.stderr)
        return 1
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
