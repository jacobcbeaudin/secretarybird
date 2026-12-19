from __future__ import annotations

from pathlib import Path
from typing import Any

import mlx.core as mx
import numpy as np
import pytest
from parakeet_mlx import ParakeetTDT

from secretarybird import engine
from tests.support import TimedModel


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> TimedModel:
    """Replace the model with a stand-in so that no test here loads MLX weights."""
    model = TimedModel("Hello there.")
    monkeypatch.setattr(engine, "load", lambda _precision: model)
    monkeypatch.setattr(engine, "transcribe", lambda m, samples: m.transcribe(samples))
    return model


@pytest.fixture
def loading(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace the checkpoint and MLX's quantizer so that no test here loads or quantizes weights."""
    seen: dict[str, Any] = {"quantized": []}
    model = ParakeetTDT.__new__(ParakeetTDT)

    def from_pretrained(_folder: str, dtype: Any) -> ParakeetTDT:
        seen["dtype"] = dtype
        return model

    monkeypatch.setattr(engine, "snapshot", lambda: Path("checkpoint"))
    monkeypatch.setattr(engine, "from_pretrained", from_pretrained)
    monkeypatch.setattr(engine.nn, "quantize", lambda m, **kwargs: seen["quantized"].append((m, kwargs)))
    monkeypatch.setattr(engine.mx, "eval", lambda _parameters: None)
    monkeypatch.setattr(ParakeetTDT, "parameters", lambda _self: {}, raising=False)
    monkeypatch.setattr(engine, "warm", lambda m: seen.setdefault("warmed", []).append(m))
    seen["model"] = model
    return seen


@pytest.mark.parametrize("precision", ["float32", "bfloat16"])
def test_a_full_width_precision_is_loaded_as_it_is_and_not_quantized(loading: dict[str, Any], precision: str) -> None:
    assert engine.load(precision) is loading["model"]
    assert loading["dtype"] == getattr(mx, precision)
    assert loading["quantized"] == []
    assert loading["warmed"] == [loading["model"]]


@pytest.mark.parametrize(("precision", "bits"), [("int8", 8), ("int4", 4)])
def test_a_small_precision_is_quantized_from_bfloat16_before_the_warm_up(
    loading: dict[str, Any], precision: str, bits: int
) -> None:
    assert engine.load(precision) is loading["model"]
    assert loading["dtype"] == mx.bfloat16
    assert loading["quantized"] == [(loading["model"], {"group_size": 64, "bits": bits})]
    assert loading["warmed"] == [loading["model"]]


def test_every_precision_loads(loading: dict[str, Any]) -> None:
    for precision in engine.PRECISIONS:
        engine.load(precision)


def holds_the_contract(speech: engine.Engine) -> None:
    """Check that the engine returns text for samples and that its warm-up returns."""
    assert speech.transcribe(np.zeros(16_000, dtype=np.float32)) == "Hello there."
    assert speech.warm() is None


def test_the_local_engine_holds_the_contract(stand_in: TimedModel) -> None:
    speech = engine.LocalEngine(stand_in)  # ty: ignore[invalid-argument-type]
    holds_the_contract(speech)
    assert [event for event, _ in stand_in.events] == ["call start", "call end", "call start", "call end"]
