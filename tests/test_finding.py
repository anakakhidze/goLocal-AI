import pytest

from src import guard
from src.app import handle_turn


def test_local_endpoint_limits_test_a_and_never_calls_model_after_limit(monkeypatch):
    monkeypatch.setenv("GOLOCAL_CALLER", "test-a")
    guard.SEEN.clear()
    model_calls = []

    def reply(_messages, _schemas):
        model_calls.append(True)
        return {"content": "Snapshot only.", "tool_calls": []}

    responses = [handle_turn({"question": "Show a local event."}, llm=reply) for _ in range(guard.LIMIT_PER_MINUTE + 1)]

    assert [status for status, _ in responses] == [200] * guard.LIMIT_PER_MINUTE + [429]
    assert len(model_calls) == guard.LIMIT_PER_MINUTE
    assert responses[-1][1] == {"ok": False, "error": "Slow down."}
