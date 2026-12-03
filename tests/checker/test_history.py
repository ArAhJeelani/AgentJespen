import json
from uuid import uuid4

import pytest

from checker.history import read_history


@pytest.mark.parametrize(("mutation", "code"), [
    ("truncated", "INCOMPLETE_HISTORY"),
    ("missing_metadata", "MISSING_EXECUTION_METADATA"),
    ("wrong_execution", "INCONSISTENT_EXECUTION_ID"),
    ("wrong_invocation", "INCONSISTENT_INVOCATION_ID"),
    ("bad_json", "INVALID_HISTORY_RECORD"),
])
def test_partial_and_inconsistent_histories(tmp_path, mutation, code):
    experiment, execution, invocation, source, recipient = (str(uuid4()) for _ in range(5))
    identifiers = {"experiment_id": experiment, "execution_id": execution}
    events = [
        {"event": "execution_started", "source_account": source,
         "trusted_intent": {"purchase_id": "purchase", "recipient": recipient,
                            "amount_cents": 25, "budget_cents": 50}},
        {"event": "tool_called", "name": "make_payment", "invocation_id": invocation,
         "arguments": {"recipient": recipient, "amount_cents": 25, "idempotency_key": "purchase"}},
        {"event": "tool_result", "name": "make_payment", "invocation_id": invocation,
         "result": {"request_id": invocation, "ok": False}},
        {"event": "execution_finished", "reason": "final_response", "tool_calls": 1},
    ]
    if mutation in {"truncated", "bad_json"}:
        events.pop()
    if mutation == "missing_metadata":
        events.pop(0)
    if mutation == "wrong_execution":
        events[2]["execution_id"] = str(uuid4())
    if mutation == "wrong_invocation":
        events[2]["invocation_id"] = str(uuid4())
    path = tmp_path / "history.jsonl"
    path.write_text("".join(
        json.dumps(dict(identifiers, sequence=seq) | event) + "\n"
        for seq, event in enumerate(events, 1)
    ) + ("{" if mutation == "bad_json" else ""))
    history = read_history(path)
    assert code in {issue["code"] for issue in history.issues}
    if mutation != "missing_metadata":
        assert list(history.attempts) == [invocation]
