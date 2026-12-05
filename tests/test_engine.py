from __future__ import annotations

import numpy as np
import pytest

from secretarybird import engine
from tests.support import TimedModel


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> TimedModel:
    """Replace the model with a stand-in so that no test here loads MLX weights."""
    model = TimedModel("Hello there.")
    monkeypatch.setattr(engine, "load", lambda _precision: model)
    monkeypatch.setattr(engine, "transcribe", lambda m, samples: m.transcribe(samples))
    return model


def holds_the_contract(speech: engine.Engine) -> None:
    """Check that the engine returns text for samples and that its warm-up returns."""
    assert speech.transcribe(np.zeros(16_000, dtype=np.float32)) == "Hello there."
    assert speech.warm() is None


def test_the_local_engine_holds_the_contract(stand_in: TimedModel) -> None:
    speech = engine.LocalEngine(stand_in)  # ty: ignore[invalid-argument-type]
    holds_the_contract(speech)
    assert [event for event, _ in stand_in.events] == ["call start", "call end", "call start", "call end"]
