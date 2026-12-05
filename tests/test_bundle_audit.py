from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import AppKit

from secretarybird.macos import runloop

REPO = Path(__file__).resolve().parents[1]
REVISION = "8ae155301e23d820d82aa60d24817c900e69e487"


def release_module(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"release_{name}", REPO / "packaging" / "release" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look up their module by name.
    spec.loader.exec_module(module)
    return module


bundle = release_module("bundle")
notices = release_module("notices")


def test_a_load_that_climbs_out_of_the_bundle_does_not_resolve_though_the_file_is_there(tmp_path: Path) -> None:
    top = tmp_path / "Secretarybird.app"
    lib = top / "Contents" / "Resources" / "lib"
    lib.mkdir(parents=True)
    (lib / "inside.dylib").touch()
    (tmp_path / "outside.dylib").touch()
    image = bundle.Image(lib / "a.dylib")
    graph = bundle.LoadGraph(top, {image.path: image}, top / "Contents" / "MacOS" / "Secretarybird")
    assert graph.resolve(image, "@loader_path/inside.dylib")
    assert not graph.resolve(image, "@loader_path/../../../../outside.dylib")
    image.rpaths.append("@loader_path/../../../..")
    assert not graph.resolve(image, "@rpath/outside.dylib")


def refused(*args: str) -> tuple[int, str]:
    """Return build_release.sh's exit status and error line for arguments it refuses before it builds."""
    done = subprocess.run(
        ["/bin/bash", str(REPO / "packaging" / "release" / "build_release.sh"), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stderr.strip()


def test_the_signing_keychain_is_for_a_developer_id_build_and_must_be_there(tmp_path: Path) -> None:
    out = str(tmp_path / "out")
    missing = str(tmp_path / "secretarybird-signing.keychain-db")
    assert refused("--identity", "-", "--out", out, "--keychain", missing) == (
        64,
        "build_release.sh: an ad-hoc build signs with no keychain",
    )
    assert refused("--identity", "Developer ID Application: A (T)", "--out", out, "--keychain", missing) == (
        78,
        f"build_release.sh: no keychain at {missing}",
    )
    assert not (tmp_path / "out").exists()


def test_credits_name_the_model_its_licence_the_main_libraries_and_every_package(tmp_path: Path) -> None:
    pypi = [("mlx", "0.32.4", "MIT", "`python/.../LICENSE`"), ("odd<name>", "1.0", "BSD & co", "none in the wheel")]
    conda = [("python", "3.12.13", "Python-2.0", "`Licenses/conda/python/`")]
    page = notices.credits_page("0.1.0", "abc1234", REVISION, pypi, conda)
    for words in ("CC BY 4.0", "NVIDIA", "mlx-community", "8ae1553", "MLX", "(MIT)", "parakeet-mlx", "Apache-2.0"):
        assert words in page, words
    assert "SCOWL" in page
    assert "Acknowledgements.md" in page
    assert "<td>odd&lt;name&gt;</td><td>1.0</td><td>BSD &amp; co</td>" in page
    assert "<td>python</td><td>3.12.13</td><td>Python-2.0</td>" in page
    assert "none in the wheel" not in page  # The paths stay in Acknowledgements.md.
    assert "\u2014" not in page  # No em dash appears in text a user reads.
    (tmp_path / "Credits.html").write_text(page)
    shown = runloop.credits_text(tmp_path / "Credits.html")
    assert "CC BY 4.0" in str(shown.string())
    color = shown.attribute_atIndex_effectiveRange_(AppKit.NSForegroundColorAttributeName, 0, None)[0]
    assert color == AppKit.NSColor.labelColor()  # The text reads in Dark Mode too.
    assert runloop.credits_text(tmp_path / "missing.html") is None


def test_the_release_note_covers_what_a_user_needs_and_never_asks_for_dictated_words() -> None:
    note = (REPO / "packaging" / "release" / "Read Me.txt").read_text()
    for needed in ("macOS 14", "Apple silicon", "2.5 GB", "recovery key", "Show Log in Finder", "DiagnosticReports"):
        assert needed in note, needed
    assert "never your dictated words" in note
    assert "Secretarybird encryption key" in note  # The uninstall steps name the Keychain item.
    assert "—" not in note
    # The read-me goes in the DMG.
    assert "Read Me.txt" in (REPO / "packaging" / "release" / "build_release.sh").read_text()


def test_each_pyobjc_wheel_with_no_licence_file_points_at_cocoas_the_projects_one_licence() -> None:
    site = Path(notices.importlib.metadata.distribution("pyobjc-core").locate_file(""))
    dists = {
        str(notices.canonicalize_name(d.metadata["Name"])): d
        for d in notices.importlib.metadata.distributions(path=[str(site)])
    }
    bare = {name for name, dist in dists.items() if name.startswith("pyobjc") and not notices.licence_files(dist)}
    assert bare <= set(notices.SHARED_LICENCES)  # Otherwise the bundle's acknowledgements list it as missing.


def test_the_audit_names_each_image_whose_minos_is_newer_than_the_release_target(tmp_path: Path) -> None:
    top = tmp_path / "Secretarybird.app"
    lib = top / "Contents" / "Resources" / "lib"
    lib.mkdir(parents=True)
    source = tmp_path / "f.c"
    source.write_text("int f(void) { return 0; }\n")
    for minos in ("14.0", "26.2"):
        out = lib / f"needs-{minos}.dylib"
        subprocess.run(
            ["/usr/bin/clang", "-arch", "arm64", f"-mmacosx-version-min={minos}", "-dynamiclib", "-o", out, source],
            check=True,
        )
    assert bundle.audit(top, "26.2") == ([], "26.2")
    problems, newest = bundle.audit(top, "14.0")
    assert problems == ["Contents/Resources/lib/needs-26.2.dylib needs macOS 26.2, newer than 14.0"]
    assert newest == "26.2"
    assert bundle.version("10.13") < bundle.version("14.0") < bundle.version("26.2")
