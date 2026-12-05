"""Test that no test reaches the network, because the guard in tests/conftest.py fails a connect or host lookup."""

from __future__ import annotations

import socket

import pytest


def test_a_connect_or_a_host_lookup_fails_the_test() -> None:
    with pytest.raises(AssertionError, match="reached the network"), socket.socket() as made:
        made.connect(("127.0.0.1", 9))
    with pytest.raises(AssertionError, match="looked up a host name"):
        socket.getaddrinfo("huggingface.co", 443)
