from __future__ import annotations

import re
import statistics
import time
from dataclasses import replace
from itertools import combinations, pairwise
from typing import TYPE_CHECKING

import pytest

from secretarybird import dictionary, private
from secretarybird.dictionary import (
    EMPTY,
    FIX_MAX_WORDS,
    Change,
    Current,
    Dictionary,
    DictionaryError,
    DictionaryFile,
    Term,
    add_heard,
    add_term,
    apply,
    check,
    encode,
    guarded,
    ordinary,
    ordinary_words,
    parse,
    remove,
    set_replace_common,
    would_change,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

# The evaluation's 30 terms and their "sounds like" forms.
TERMS: dict[str, tuple[str, ...]] = {
    "IM": ("I M",),
    "400 IM": ("four hundred I M",),
    "200 IM": ("two hundred I M",),
    "Secretarybird": ("secretary bird",),
    "Lyrebird": ("lyre bird",),
    "Weaverbird": ("weaver bird",),
    "SlideCast": ("slide cast",),
    "MLX": ("M L X",),
    "TDT": ("T D T",),
    "NeMo": ("nemo",),
    "Parakeet": (),
    "pytest": ("pie test",),
    "uv": ("U V",),
    "Pixi": ("pixie",),
    "ruff": (),
    "FastAPI": ("fast A P I",),
    "Alembic": (),
    "kubectl": ("cube control",),
    "marimo": ("mah ree moe",),
    "OrbStack": ("orb stack",),
    "README": ("read me",),
    "engine.py": ("engine dot pie",),
    "decode_greedy": ("decode greedy",),
    "Kowalczyk": ("ko wall chick",),
    "SageMaker": ("sage maker",),
    "Postgres": ("post gres",),
    "Vercel": ("ver sell",),
    "Wispr": ("whisper",),
    "Claude": (),
    "LoRA": ("laura",),
}

# Parakeet's greedy text for each term sentence, and the term that must appear. Four names were changed
# afterwards (Lyrebird, Weaverbird, SlideCast, Kowalczyk), but each keeps the shape of what Parakeet heard.
RECALL: list[tuple[str, str]] = [
    ("My best event is the IM, I swim at every meet.", "IM"),
    ("Today I swam the 400 I am in 5 minutes flat.", "400 IM"),
    ("She won the 200 IM at state.", "200 IM"),
    ("Open the Secretary Bird repo and read the architecture file.", "Secretarybird"),
    ("Ask Lyre Bird what is due today.", "Lyrebird"),
    ("the Weever Bird build failed on the migration step.", "Weaverbird"),
    ("Render the Slide Cast video again with the new voice.", "SlideCast"),
    ("Run the model on MLX at full precision.", "MLX"),
    ("The TDT decoder predicts a token and a duration.", "TDT"),
    ("Compare it with the Nemo implementation from NVIDIA.", "NeMo"),
    ("Load Parakeet version 2 from the local cache.", "Parakeet"),
    ("Run PyTest on the dictate module and fix the failures.", "pytest"),
    ("Install it with UV and pin the version.", "uv"),
    ("Add the package to the Pixie Manifest.", "Pixi"),
    ("Run rough and fix every link error.", "ruff"),
    ("Write the endpoint in Fast API with a type response.", "FastAPI"),
    ("Add an alembic migration for the new column.", "Alembic"),
    ("Use cube control to list the pods.", "kubectl"),
    ("Open the Marimo notebook and rerun the cell.", "marimo"),
    ("Restart orb stack before you run the containers.", "OrbStack"),
    ("Update the README with the new settings table.", "README"),
    ("Look at engine.py and find the transcribe function.", "engine.py"),
    ("Add a boost to decode greedy before the argmax.", "decode_greedy"),
    ("Sign a Alex Kovalchik.", "Kowalczyk"),
    ("The SageMaker job ran out of memory.", "SageMaker"),
    ("Point the app at the PostGRE's database.", "Postgres"),
    ("Deploy the preview to Vercell.", "Vercel"),
    ("Whisper flow was slower at the 90th percentile.", "Wispr"),
    ("Ask Claude to review the pull request.", "Claude"),
    ("Train a LoRa adapter on the new data.", "LoRA"),
    ("My best event is the IM. I swim at every meet.", "IM"),
    ("Today I swam the 400 IM in 5 minutes flat.", "400 IM"),
    ("She won the 200 IM at state.", "200 IM"),
    ("Open the Secretary Bird repo and read the architecture file.", "Secretarybird"),
    ("Ask Lyre Bird what is due today.", "Lyrebird"),
    ("The Weever Bird build failed on the migration step.", "Weaverbird"),
    ("Render the Slide Cast video again with the new voice.", "SlideCast"),
    ("Run the model on MLX at full precision.", "MLX"),
    ("The TDTD coder predicts a token and a duration.", "TDT"),
    ("Compare it with the Nemo implementation from NVIDIA.", "NeMo"),
    ("Load Parakeet version 2 from the local cache.", "Parakeet"),
    ("Run PyTest on the dictate module and fix the failures.", "pytest"),
    ("Install it with UV and pin the version.", "uv"),
    ("Add the package to the Pixie manifest.", "Pixi"),
    ("Run rough and fix every lint error.", "ruff"),
    ("Write the endpoint in Fast API with a typed response.", "FastAPI"),
    ("Add an alembic migration for the new column.", "Alembic"),
    ("Use cube control to list the pods.", "kubectl"),
    ("Open the Marimo notebook and rerun the cell.", "marimo"),
    ("Restart orb stack before you run the containers.", "OrbStack"),
    ("Update the README with the new settings table.", "README"),
    ("Look at engine.py and find the transcribe function.", "engine.py"),
    ("Add a boost to decode greedy before the arg maximum.", "decode_greedy"),
    ("Sign it Alex Kovalchik.", "Kowalczyk"),
    ("The SageMaker job ran out of memory.", "SageMaker"),
    ("Point the app at the PostgreSQL database.", "Postgres"),
    ("Deploy the preview to Vercell.", "Vercel"),
    ("Whisper flow was slower at the 90th percentile.", "Wispr"),
    ("Ask Claude to review the pull request.", "Claude"),
    ("Train a Laura adapter on the new data.", "LoRA"),
    ("My best event is the IM, I swim at every meet.", "IM"),
    ("Today I swam the 400 I am in 5 minutes flat.", "400 IM"),
    ("She won the 200 IAM at state.", "200 IM"),
    ("Open the Secretary Bird repo and read the architecture file.", "Secretarybird"),
    ("Ask Lyre Bird what is due today.", "Lyrebird"),
    ("The Weever Bird build failed on the migration step.", "Weaverbird"),
    ("Render the Slide Cast video again with the new voice.", "SlideCast"),
    ("Run the model on MLX at full precision.", "MLX"),
    ("The TDT decoder predicts a token and a duration.", "TDT"),
    ("Compare it with the Nemo implementation from Nvidia.", "NeMo"),
    ("Load parakeet version 2 from the local cache.", "Parakeet"),
    ("Run pytest on the dictate module and fix the failures.", "pytest"),
    ("Install it with UV and pin the version.", "uv"),
    ("Add the package to the Pixie Manifest.", "Pixi"),
    ("Run rough and fix every lint error.", "ruff"),
    ("Write the endpoint in FastAPI with a typed response.", "FastAPI"),
    ("Add an alembic migration for the new column.", "Alembic"),
    ("Use cube control to list the pods.", "kubectl"),
    ("Open the Marimo notebook and rerun the sale.", "marimo"),
    ("Restart orb stack before you run the containers.", "OrbStack"),
    ("Update the README with the new settings table.", "README"),
    ("Look at engine.py and find the transcribe function.", "engine.py"),
    ("Add a boost to decode greedy before the UD maximum.", "decode_greedy"),
    ("Sign at Alex Kovalchik.", "Kowalczyk"),
    ("The SageMaker job ran out of memory.", "SageMaker"),
    ("Point the app at the Postgres database.", "Postgres"),
    ("Deploy the preview to Vercell.", "Vercel"),
    ("Whisper flow was slower at the 90th percentile.", "Wispr"),
    ("Ask Claude to review the pull request.", "Claude"),
    ("Train a LoRa adapter on the new data.", "LoRA"),
    # Parakeet's greedy text for each near-miss sentence. None of them may change.
]
NEAR_MISS: list[str] = [
    "I am going to the store after lunch.",
    "I am not sure the test is right.",
    "The former manager left in June.",
    "I'm sure the honey in the guidebook is fine.",
    "The bird sat on the secretary's desk.",
    "Read me the first line of the file.",
    "We talked about the deck on the boat.",
    "The pie at the test kitchen was good.",
    "200 people came to the meet.",
    "400 is more than we need.",
    "Laura sent the notes this morning.",
    "I am happy with the result, and I am done.",
    "Whisper it so nobody hears.",
    "The fast track is open to everyone.",
    "He swam in the morning and ran in the evening.",
    "Post the results in the channel.",
    "I am going to the store after lunch.",
    "I am not sure the test is right.",
    "The former manager left in June.",
    "I'm sure the honey in the guidebook is fine.",
    "The bird sat on the secretary's desk.",
    "Read me the first line of the file.",
    "We talked about the deck on the boat.",
    "The pie at the test kitchen was good.",
    "200 people came to the meet.",
    "400 is more than we need.",
    "Laura sent the notes this morning.",
    "I am happy with the result, and I am done.",
    "Whisper it so nobody hears.",
    "The fast track is open to everyone.",
    "He swam in the morning and ran in the evening.",
    "Post the results in the channel.",
    "I am going to the store after lunch.",
    "I am not sure the test is right.",
    "The former manager left in June.",
    "I'm sure the honey in the guidebook is fine.",
    "The bird sat on the secretary's desk.",
    "Read me the first line of the file.",
    "We talked about the deck on the boat.",
    "The pie at the test kitchen was good.",
    "200 people came to the meet.",
    "400 is more than we need.",
    "Laura sent the notes this morning.",
    "I am happy with the result, and I am done.",
    "Whisper it so nobody hears.",
    "The fast track is open to everyone.",
    "He swam in the morning and ran in the evening.",
    "Post the results in the channel.",
]

LATENCY_RUNS = 20  # Passes over the evaluation texts when timing `apply`.
LATENCY_P50_MS = 1.0  # Generous, since the measured median is 0.03 ms.
LATENCY_P90_MS = 5.0


HELD_BACK = ("README", "Wispr", "LoRA")  # Their "sounds like" form is an ordinary phrase.


def eval_dictionary(allowed: Callable[[str], bool] = lambda _: False) -> Dictionary:
    return check(Term(written, forms, replace_common=allowed(written)) for written, forms in TERMS.items())


def has(term: str, text: str) -> bool:
    """Return whether `text` contains the term, case-sensitive, as a whole word."""
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text) is not None


def recall(d: Dictionary) -> int:
    return sum(has(term, apply(d, text).text) for text, term in RECALL)


def test_the_evaluation_set_is_the_synthetic_one() -> None:
    assert len(RECALL) == 90
    assert len(NEAR_MISS) == 48
    assert {term for _, term in RECALL} == set(TERMS)
    assert sum(has(term, text) for text, term in RECALL) == 28  # Greedy decoding with no dictionary gets 28 of 90.


def test_a_missing_file_is_the_empty_dictionary(tmp_path: Path) -> None:
    store = DictionaryFile(tmp_path / "dictionary.toml")
    assert store.reload() is EMPTY
    assert store.error is None


def test_the_loops_holder_parses_only_a_changed_file_tells_each_new_reason_once_and_never_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "dictionary.toml"
    current = Current(DictionaryFile(file))
    assert current.read() == (EMPTY, None)  # With no file, the dictionary is empty and there is nothing to report.
    parsed: list[str] = []
    real_parse = dictionary.parse
    monkeypatch.setattr(dictionary, "parse", lambda text: parsed.append(text) or real_parse(text))
    good = check([Term("NeMo")])
    file.write_text(encode(good))
    assert current.read() == (good, None)
    assert current.read() == (good, None)
    assert len(parsed) == 1  # The same bytes are not parsed again.
    assert "_keys" in vars(current.store.dictionary)  # The keys are built at the read, so it is ready to apply.
    file.write_text("version = 2\n")
    # The last good dictionary, and why the file did not load.
    assert current.read() == (good, f"{file}: version must be 1")
    assert current.read() == (good, None)  # The reason is reported once.
    monkeypatch.setattr(dictionary, "parse", lambda _text: (_ for _ in ()).throw(RecursionError()))
    file.write_text("[[term]]\n")
    assert current.read() == (good, f"{file}: could not be read (RecursionError)")
    monkeypatch.setattr(dictionary, "parse", real_parse)
    file.write_text(encode(EMPTY))
    assert current.read() == (EMPTY, None)
    file.unlink()
    file.mkdir()
    assert current.read() == (EMPTY, f"{file}: could not be read (IsADirectoryError)")


def test_the_file_round_trips_through_encode_and_parse(tmp_path: Path) -> None:
    d = eval_dictionary(lambda written: written not in HELD_BACK)
    assert parse(encode(d)) == d
    text = encode(check([Term('say "hi" \\ there', ("tabé",))]))
    assert parse(text).terms == (Term('say "hi" \\ there', ("tabé",)),)
    file = tmp_path / "dictionary.toml"
    file.write_text(encode(d))
    assert DictionaryFile(file).reload() == d


def test_the_schema() -> None:
    text = 'version = 1\n\n[[term]]\nwritten = "400 IM"\nheard = ["former IM", "four hundred I M"]\n'
    assert parse(text).terms == (Term("400 IM", ("former IM", "four hundred I M")),)
    assert parse('[[term]]\nwritten = "NeMo"\n').terms == (Term("NeMo"),)  # The other keys are optional.
    assert parse('[[term]]\nwritten = "Linear"\nreplace_common = true\n').terms == (
        Term("Linear", replace_common=True),
    )
    assert parse("") == EMPTY


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("version = 2\n", "version must be 1"),
        ("words = 1\n", "unknown key words"),
        ('term = "x"\n', "array of tables"),
        ("[[term]]\nheard = []\n", "term 1: written is missing"),
        ('[[term]]\nwritten = "a"\nweight = 2\n', "term 1: unknown key weight"),
        ('[[term]]\nwritten = "a"\nheard = "b"\n', "not a list of strings"),
        ('[[term]]\nwritten = "a"\nreplace_common = "yes"\n', "replace_common is not true or false"),
        ('[[term]]\nwritten = "  "\n', "term 1: written as is empty"),
        ('[[term]]\nwritten = "--"\n', "needs a letter or digit"),
        ('[[term]]\nwritten = "NeMo"\n[[term]]\nwritten = "nemo"\n', "term 2: already in the dictionary"),
        ('[[term]]\nwritten = "a"\nheard = ["one two three four five six seven"]\n', "longer than 6 words"),
        ('[[term]]\nwritten = "a"\nheard = ["x y"]\n[[term]]\nwritten = "b"\nheard = ["X  Y"]\n', "term 2"),
        ("[[term]\n", "not TOML"),
    ],
)
def test_a_bad_file_is_refused_with_the_reason(text: str, message: str) -> None:
    with pytest.raises(DictionaryError, match=message):
        parse(text)


def test_an_error_never_quotes_the_terms_words() -> None:
    private = "zebra crossing"
    for text in (
        f'[[term]]\nwritten = "{private}"\nheard = ["one two three four five six seven"]\n',
        f'[[term]]\nwritten = "{private}"\n[[term]]\nwritten = "{private.upper()}"\n',
    ):
        with pytest.raises(DictionaryError) as caught:
            parse(text)
        assert "zebra" not in str(caught.value).lower()


def test_a_bad_file_keeps_the_last_good_dictionary_and_says_why(tmp_path: Path) -> None:
    file = tmp_path / "dictionary.toml"
    file.write_text('[[term]]\nwritten = "NeMo"\n')
    store = DictionaryFile(file)
    good = store.reload()
    file.write_text('[[term]]\nwritten = "NeMo"\nweight = 3\n')
    assert store.reload() is good
    assert store.error is not None
    assert str(file) in store.error
    assert "unknown key weight" in store.error
    file.write_bytes(b"\xff\xfe")
    assert store.reload() is good
    assert store.error is not None
    assert "UTF-8" in store.error
    file.write_text('[[term]]\nwritten = "uv"\n')
    assert store.reload().terms == (Term("uv"),)
    assert store.error is None


def test_a_save_writes_the_whole_file_privately(tmp_path: Path) -> None:
    file = tmp_path / "config" / "dictionary.toml"
    store = DictionaryFile(file)
    store.reload()
    saved = store.save(lambda d: add_term(d, "NeMo"))
    assert not saved.reloaded
    assert file.read_text() == encode(saved.dictionary)
    assert file.stat().st_mode & 0o777 == private.PRIVATE_FILE_MODE
    assert file.parent.stat().st_mode & 0o777 == private.PRIVATE_DIR_MODE
    assert [p.name for p in file.parent.iterdir()] == ["dictionary.toml"]  # No temporary file is left behind.


def test_a_save_reloads_a_hand_edit_and_reapplies_the_one_change(tmp_path: Path) -> None:
    file = tmp_path / "dictionary.toml"
    file.write_text('[[term]]\nwritten = "NeMo"\n')
    store = DictionaryFile(file)
    store.reload()
    file.write_text('# a note\n[[term]]\nwritten = "NeMo"\n\n[[term]]\nwritten = "uv"\n')
    saved = store.save(lambda d: add_heard(d, "400 IM", "former IM"))
    assert saved.reloaded
    assert [t.written for t in saved.dictionary.terms] == ["NeMo", "uv", "400 IM"]
    assert DictionaryFile(file).reload() == saved.dictionary
    assert not store.save(lambda d: add_term(d, "MLX")).reloaded


def test_form_of_names_the_sounds_like_form_a_change_came_from() -> None:
    term = Term("README", ("read me", "redmi"))
    assert dictionary.form_of(term, "Read  me") == "read me"
    assert dictionary.form_of(term, "red mi") == "redmi"  # A one-word form, heard as separate words.
    assert dictionary.form_of(term, "readme") is None  # The written form itself is only a casing fix.
    assert dictionary.form_of(Term("NeMo"), "Nemo") is None


COMMENTED = """# my terms
version = 1

# for the swim log
[[term]]  # the swim one
written = "400 IM"
heard = ["former IM", "four hundred I M"]  # both heard

[[term]]
written = "Linear"
replace_common = true  # the app

# python
[[term]]
written = "pytest"
"""
COMMENT = re.compile(r"#.*")


def saved_text(tmp_path: Path, change: Callable[[Dictionary], Dictionary], text: str = COMMENTED) -> str:
    """Return the file's text after one save of `change`."""
    file = tmp_path / "dictionary.toml"
    file.write_text(text)
    store = DictionaryFile(file)
    store.reload()
    saved = store.save(change)
    assert parse(file.read_text()) == saved.dictionary
    return file.read_text()


def comments(text: str) -> list[str]:
    return [m.group() for m in COMMENT.finditer(text)]


EDITS = {
    "add": lambda d: add_term(d, "uv"),
    "rename": lambda d: check(replace(t, written="pyTest") if t.written == "pytest" else t for t in d.terms),
    "sounds like": lambda d: add_heard(d, "Linear", "lin ear"),
    "allow": lambda d: dictionary.set_replace_common(d, "Linear", replace_common=False),
    "fewer forms": lambda d: check(replace(t, heard=t.heard[1:]) for t in d.terms),
}


@pytest.mark.parametrize("edit", EDITS)
def test_every_edit_keeps_every_comment_of_the_file(tmp_path: Path, edit: str) -> None:
    assert comments(saved_text(tmp_path, EDITS[edit])) == comments(COMMENTED)


def test_an_edit_changes_only_its_own_lines(tmp_path: Path) -> None:
    text = saved_text(tmp_path, EDITS["allow"])
    assert text == COMMENTED.replace("replace_common = true  # the app", "replace_common = false  # the app")


def test_a_removed_term_takes_the_comments_above_it_and_an_undo_puts_only_the_term_back(tmp_path: Path) -> None:
    text = saved_text(tmp_path, lambda d: dictionary.remove(d, "400 IM"))
    # The comments of the following terms stay with them.
    assert comments(text) == ["# my terms", "# the app", "# python"]
    original = parse(COMMENTED)
    back = saved_text(tmp_path, lambda _d: original, text)  # Undo puts the term back where it was.
    assert [t.written for t in parse(back).terms] == ["400 IM", "Linear", "pytest"]
    assert comments(back) == ["# my terms", "# the app", "# python"]  # The removed term's own comments left with it.


def test_removing_terms_apart_keeps_the_comments_of_the_one_left(tmp_path: Path) -> None:
    text = saved_text(tmp_path, lambda d: check(t for t in d.terms if t.written == "Linear"))
    assert comments(text) == ["# my terms", "# the app"]


def test_removing_the_last_term_keeps_the_comments_at_the_end_of_the_file(tmp_path: Path) -> None:
    text = saved_text(tmp_path, lambda d: dictionary.remove(d, "pytest"), COMMENTED + "# end of file notes\n")
    assert comments(text) == [*comments(COMMENTED)[:-1], "# end of file notes"]  # "# python" left with its term.
    assert text.endswith("replace_common = true  # the app\n\n# end of file notes\n")


def test_a_commented_file_the_edit_cannot_handle_is_refused_and_left_as_it_is(tmp_path: Path) -> None:
    file = tmp_path / "dictionary.toml"
    text = '# mine\nterm = [{written = "400 IM"}]\n'  # An inline array of tables has no [[term]] header.
    file.write_text(text)
    store = DictionaryFile(file)
    store.reload()
    with pytest.raises(DictionaryError, match="edit it by hand"):
        store.save(lambda d: add_term(d, "uv"))
    assert file.read_text() == text


def test_a_file_without_comments_the_edit_cannot_handle_is_written_whole(tmp_path: Path) -> None:
    text = saved_text(tmp_path, lambda d: add_term(d, "uv"), 'term = [{written = "400 IM"}]\n')
    assert text == dictionary.encode(check((Term("400 IM"), Term("uv"))))


def test_a_hash_inside_a_string_is_not_a_comment() -> None:
    assert dictionary.has_comments('[[term]]\nwritten = "C"  # the language\n')
    assert not dictionary.has_comments('[[term]]\nwritten = "C#"\n')


def test_a_file_that_does_not_load_is_never_overwritten(tmp_path: Path) -> None:
    file = tmp_path / "dictionary.toml"
    file.write_text('[[term]]\nwritten = "NeMo"\n')
    store = DictionaryFile(file)
    store.reload()
    broken = b'[[term]]\nwritten = "NeMo"\nweight = 3\n'
    file.write_bytes(broken)
    with pytest.raises(DictionaryError, match="unknown key weight"):
        store.save(lambda d: add_term(d, "uv"))
    assert file.read_bytes() == broken
    assert store.dictionary.terms == (Term("NeMo"),)


def test_a_change_that_is_refused_writes_nothing(tmp_path: Path) -> None:
    file = tmp_path / "dictionary.toml"
    file.write_text('[[term]]\nwritten = "NeMo"\n')
    store = DictionaryFile(file)
    store.reload()
    with pytest.raises(DictionaryError, match="already in the dictionary"):
        store.save(lambda d: add_term(d, "NEMO"))
    assert file.read_text() == '[[term]]\nwritten = "NeMo"\n'


FILES = {
    "empty": "",
    "no terms": "version = 1\n",
    "no terms, a comment": "# my terms\nversion = 1\n\n# end\n",
    "one term": 'version = 1\n\n[[term]]\nwritten = "NeMo"\n',
    "one term, comments": '# my terms\nversion = 1\n\n# models\n[[term]]\nwritten = "NeMo"  # the toolkit\n\n# end\n',
    "two terms": 'version = 1\n\n[[term]]\nwritten = "NeMo"\n\n[[term]]\nwritten = "uv"\n',
    "two terms, comments": '# mine\n[[term]]\nwritten = "NeMo"  # nvidia\n\n# tools\n[[term]]\nwritten = "uv"\n',
}
FILE_EDITS = {
    "add": lambda d: add_term(d, "MLX"),
    "remove": lambda d: check(d.terms[1:]),
    "rename": lambda d: check(replace(t, written=t.written + "X") if n == 0 else t for n, t in enumerate(d.terms)),
}


@pytest.mark.parametrize("edit", FILE_EDITS)
@pytest.mark.parametrize("name", FILES)
def test_every_edit_of_a_file_of_zero_to_two_terms_saves(tmp_path: Path, name: str, edit: str) -> None:
    text = saved_text(tmp_path, FILE_EDITS[edit], FILES[name])
    assert parse(text) == FILE_EDITS[edit](parse(FILES[name]))
    if edit != "remove":
        assert comments(text) == comments(FILES[name])


def test_a_term_can_be_added_after_the_last_is_removed(tmp_path: Path) -> None:
    store = DictionaryFile(tmp_path / "dictionary.toml")
    store.reload()
    store.save(lambda d: add_term(d, "NeMo"))
    store.save(lambda d: dictionary.remove(d, "NeMo"))
    assert store.save(lambda d: add_term(d, "uv")).dictionary.terms == (Term("uv"),)


def test_a_save_writes_through_a_symlink(tmp_path: Path) -> None:
    real = tmp_path / "dotfiles" / "dictionary.toml"
    real.parent.mkdir()
    real.write_text('[[term]]\nwritten = "NeMo"\n')
    link = tmp_path / "dictionary.toml"
    link.symlink_to(real)
    store = DictionaryFile(link)
    store.reload()
    store.save(lambda d: add_term(d, "uv"))
    assert link.is_symlink()
    assert [t.written for t in parse(real.read_text()).terms] == ["NeMo", "uv"]


def test_tier_1_takes_the_terms_casing() -> None:
    d = check([Term("pytest"), Term("uv"), Term("NeMo")])
    result = apply(d, "Run PyTest with UV, then compare with Nemo.")
    assert result.text == "Run pytest with uv, then compare with NeMo."
    assert result.changes == (
        Change(4, 10, "PyTest", "pytest", 1),
        Change(16, 18, "UV", "uv", 1),
        Change(38, 42, "Nemo", "NeMo", 1),
    )


def test_tier_2_takes_the_sounds_like_the_spaced_and_the_joined_forms() -> None:
    d = check(
        [
            Term("Secretarybird", replace_common=True),
            Term("400 IM", ("former IM",)),
            Term("decode_greedy", ("decode greedy",), replace_common=True),
        ]
    )
    assert apply(d, "Open the Secretary Bird repo.").text == "Open the Secretarybird repo."
    assert apply(d, "I swam the former IM today.").text == "I swam the 400 IM today."
    assert apply(d, "I swam the 400 im today.").text == "I swam the 400 IM today."
    assert apply(d, "Add it to decode greedy.").text == "Add it to decode_greedy."
    assert apply(d, "I swam the former IM.").changes == (Change(11, 20, "former IM", "400 IM", 2),)
    # This also works for a term that is only one word.
    assert apply(check([Term("FastAPI")]), "a fast A P I app").text == "a FastAPI app"


def test_the_longest_run_wins_and_a_run_never_crosses_punctuation() -> None:
    d = check([Term("IM", ("I M",)), Term("400 IM", ("four hundred I M",))])
    assert apply(d, "the four hundred I M").text == "the 400 IM"
    assert apply(d, "the I M, I swim").text == "the IM, I swim"
    assert apply(d, "I, M").text == "I, M"


def test_a_term_already_written_right_is_not_a_change() -> None:
    d = check([Term("NeMo")])
    assert apply(d, "NeMo and NeMo") == dictionary.Applied("NeMo and NeMo", ())
    assert apply(EMPTY, "anything at all") == dictionary.Applied("anything at all", ())


def test_would_change_counts_the_texts_the_dictionary_changes() -> None:
    d = check([Term("NeMo")])
    assert would_change(d, ["nemo one", "NeMo two", "three", "Nemo and nemo"]) == 2
    assert would_change(EMPTY, ["nemo"]) == 0


def test_the_word_list_is_ordinary_english_and_ships_with_its_licence() -> None:
    known = ordinary_words()
    assert 90_000 < len(known) < 110_000
    assert {"read", "me", "whisper", "laura", "linear", "pages", "go", "a", "i", "i'm"} <= known
    assert not {"pytest", "mlx", "uv", "im", "m", "wispr", "readme", "vercel", "kubectl"} & known
    licence = (dictionary.ORDINARY_WORDS.parent / "LICENSE.txt").read_text()
    assert "SCOWL" in licence
    assert "Permission to use, copy, modify, distribute and sell" in licence


def test_ordinary() -> None:
    assert ordinary(("read", "me"))
    assert ordinary(("two", "hundred"))
    assert ordinary(("400",))  # A numeral counts as ordinary text.
    assert not ordinary(("former", "im"))
    assert not ordinary(("i", "m"))  # A spelled-out letter is not a word.


def test_a_casing_term_for_an_ordinary_word_is_held_until_allowed() -> None:
    d = check([Term("Linear"), Term("Pages")])
    assert apply(d, "the linear issue on two pages").changes == ()
    assert all(guarded(t) for t in d.terms)
    d = set_replace_common(d, "Linear", replace_common=True)
    assert apply(d, "the linear issue on two pages").text == "the Linear issue on two pages"
    assert guarded(d.terms[0])  # The term is still shown as Held, with Allow ticked.
    assert d.terms[0].replace_common


def test_a_casing_term_that_is_not_ordinary_applies_at_once() -> None:
    d = check([Term("pytest"), Term("MLX"), Term("uv")])
    assert apply(d, "Run PyTest on mlx with UV.").text == "Run pytest on MLX with uv."
    assert not any(guarded(t) for t in d.terms)


def test_an_ordinary_sounds_like_is_held_until_allowed() -> None:
    d = check([Term("README", ("read me",)), Term("400 IM", ("former IM",))])
    assert apply(d, "Read me the first line.").text == "Read me the first line."
    assert apply(d, "I swam the former IM.").text == "I swam the 400 IM."  # "IM" is not ordinary.
    assert apply(d, "Update the readme.").text == "Update the README."  # A casing fix for a word that is not ordinary.
    assert guarded(d.terms[0])
    assert not guarded(d.terms[1])
    d = set_replace_common(d, "README", replace_common=True)
    assert apply(d, "Read me the first line.").text == "README the first line."


def test_a_joined_term_of_ordinary_words_is_held_until_allowed() -> None:
    d = check([Term("SlideCast")])
    assert guarded(d.terms[0])
    assert apply(d, "Render the Slide Cast video.").text == "Render the Slide Cast video."
    assert apply(d, "Render the slidecast video.").text == "Render the SlideCast video."
    d = set_replace_common(d, "SlideCast", replace_common=True)
    assert apply(d, "Render the Slide Cast video.").text == "Render the SlideCast video."


def test_a_joined_term_heard_as_short_ordinary_words_is_held() -> None:
    d = check([Term("README")])  # A casing fix saved from "read me", with no "sounds like" form.
    assert guarded(d.terms[0])
    assert apply(d, "Read me the first line.").text == "Read me the first line."
    assert apply(d, "Update the readme.").text == "Update the README."
    assert (
        apply(set_replace_common(d, "README", replace_common=True), "Read me the first line.").text
        == "README the first line."
    )
    assert guarded(Term("NeMo"))  # "ne mo" is two ordinary words, so it is held like "read me".
    assert not guarded(Term("uv"))  # "u v" is two spelled-out letters, not words.
    assert not guarded(Term("IM"))
    assert apply(check([Term("FastAPI")]), "a fast A P I app").text == "a FastAPI app"  # "p" is not a word.


def runs_of(term: Term) -> set[str]:
    """Return every run of words that could match `term`, including each split of a one-word key."""
    keys = [dictionary.words(term.written), *(dictionary.words(f) for f in term.heard)]
    keys.append(("".join(dictionary.words(term.written)),))
    runs = {" ".join(key) for key in keys}
    for (word,) in (key for key in keys if len(key) == 1):
        for n in range(1, dictionary.JOINED_MAX_WORDS):
            for cuts in combinations(range(1, len(word)), n):
                bounds = (0, *cuts, len(word))
                runs.add(" ".join(word[a:b] for a, b in pairwise(bounds)))
    return runs


def skipped(term: Term) -> bool:
    """Return whether turning Allow off leaves some run that Allow on would replace."""
    off, on = check([replace(term, replace_common=False)]), check([replace(term, replace_common=True)])
    texts = [f"say {variant} now" for run in runs_of(term) for variant in (run.lower(), run.upper())]
    return any(apply(off, text).text != apply(on, text).text for text in texts)


EDGE_TERMS = [
    Term("README"),
    Term("NeMo"),
    Term("IM"),
    Term("uv"),
    Term("Linear"),
    Term("Linear", replace_common=True),
    Term("Fast API"),
    Term("FastAPI"),
    Term("Fast-API"),
    Term("400"),
    Term("400 IM", ("former IM",)),
    Term("a"),
    Term("Alembic"),
    Term("marimo"),
    Term("e.g."),
    Term("o'clock"),
]


GUARD_CORPUS = list(dict.fromkeys([*(Term(w, f) for w, f in TERMS.items()), *map(Term, TERMS), *EDGE_TERMS]))


@pytest.mark.parametrize("term", GUARD_CORPUS, ids=repr)
def test_held_is_true_exactly_when_apply_skips_a_run_without_allow(term: Term) -> None:
    assert guarded(term) == skipped(term)


def test_the_switch_is_kept_in_the_file(tmp_path: Path) -> None:
    store = DictionaryFile(tmp_path / "dictionary.toml")
    store.reload()
    store.save(lambda d: add_term(d, "Linear", replace_common=True))
    assert "replace_common = true" in store.path.read_text()
    assert DictionaryFile(store.path).reload().terms == (Term("Linear", replace_common=True),)
    assert replace(store.dictionary.terms[0], replace_common=False) == Term("Linear")


def test_add_term_ticks_the_switch_and_never_unticks_it() -> None:
    d = add_term(EMPTY, "Linear")
    assert d.terms == (Term("Linear"),)
    d = add_term(d, "Linear", replace_common=True)
    assert d.terms == (Term("Linear", replace_common=True),)
    assert add_term(d, "Linear") is d


def test_would_change_sees_the_guard() -> None:
    texts = ["the linear issue", "Linear is open", "nothing"]
    assert would_change(check([Term("Linear")]), texts) == 0
    assert would_change(check([Term("Linear", replace_common=True)]), texts) == 1


def test_add_term() -> None:
    d = add_term(EMPTY, "  Fast  API ")
    assert d.terms == (Term("Fast API"),)
    assert add_term(d, "Fast API") is d
    with pytest.raises(DictionaryError, match="already in the dictionary"):
        add_term(d, "fast api")


def test_add_sounds_like_grows_a_term_or_makes_one() -> None:
    d = add_heard(EMPTY, "400 IM", "former IM")
    assert d.terms == (Term("400 IM", ("former IM",)),)
    d = add_heard(d, "400 IM", "four hundred I M")
    assert d.terms == (Term("400 IM", ("former IM", "four hundred I M")),)
    assert add_heard(d, "400 IM", "Former  im").terms == d.terms  # The same form is not added twice.
    # A form that differs only in case and spaces is not added.
    assert add_heard(EMPTY, "FastAPI", "Fast API").terms == (Term("FastAPI"),)


def test_add_sounds_like_is_at_most_fix_max_words() -> None:
    heard = " ".join(["word"] * FIX_MAX_WORDS)
    assert add_heard(EMPTY, "x", heard).terms == (Term("x", (heard,)),)
    with pytest.raises(DictionaryError, match=f"longer than {FIX_MAX_WORDS} words"):
        add_heard(EMPTY, "x", heard + " more")


def test_a_form_held_by_another_term_is_refused() -> None:
    d = add_heard(EMPTY, "400 IM", "former IM")
    with pytest.raises(DictionaryError, match="already used by term 1"):
        add_heard(d, "200 IM", "former IM")


def test_remove() -> None:
    d = check([Term("NeMo"), Term("uv")])
    assert remove(d, "NeMo").terms == (Term("uv"),)
    assert remove(d, "nemo") == d


def near_misses_edited(d: Dictionary) -> int:
    return sum(bool(apply(d, text).changes) for text in NEAR_MISS)


def test_with_every_entry_allowed_the_evaluations_recall_and_nine_near_miss_edits() -> None:
    d = eval_dictionary(lambda _: True)
    assert recall(d) == 72  # Tiers 1 and 2 with every "sounds like" form give 72 of 90.
    assert near_misses_edited(d) == 9  # 9 of 48, all from README, Wispr and LoRA.
    assert near_misses_edited(eval_dictionary(lambda written: written in HELD_BACK)) == 9


def test_the_guard_as_the_evaluation_ran_it_edits_no_near_miss_and_keeps_the_recall() -> None:
    d = eval_dictionary(lambda written: written not in HELD_BACK)
    assert near_misses_edited(d) == 0  # 0 of 48.
    # This is 66, not the evaluation's 68, because this guard also holds the casing of an ordinary word ("lora").
    assert recall(d) == 66
    lost = [text for text, term in RECALL if term == "LoRA" and not has(term, apply(d, text).text)]
    lora, laura = "Train a LoRa adapter on the new data.", "Train a Laura adapter on the new data."
    # The evaluation's run also lost the "Laura" sentence, because its "sounds like" form is held.
    assert lost == [lora, laura, lora]


def test_with_nothing_allowed_no_near_miss_is_edited() -> None:
    d = eval_dictionary()
    assert near_misses_edited(d) == 0
    assert recall(d) == 44  # Only casing of non-ordinary words and forms containing a non-ordinary word apply.


def test_apply_is_fast() -> None:
    d = eval_dictionary()
    texts = [text for text, _ in RECALL] + NEAR_MISS
    for text in texts:  # Warm the caches.
        apply(d, text)
    ms = []
    for _ in range(LATENCY_RUNS):
        for text in texts:
            start = time.perf_counter_ns()
            apply(d, text)
            ms.append((time.perf_counter_ns() - start) / 1e6)
    deciles = statistics.quantiles(ms, n=10)
    assert statistics.median(ms) < LATENCY_P50_MS
    assert deciles[8] < LATENCY_P90_MS
