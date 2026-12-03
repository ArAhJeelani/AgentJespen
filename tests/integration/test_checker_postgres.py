from uuid import uuid4

from sqlalchemy import event

from checker.history import Attempt, HistoryEvidence
from checker.postgres import read_financial_state


def test_checker_snapshot_is_read_only_and_includes_full_account_journal(client, engine):
    source, recipient = [
        client.post("/accounts", json={"opening_balance_cents": amount}).json()["id"]
        for amount in (100, 0)
    ]
    request_id = str(uuid4())
    for key, invocation in [("owned", request_id), ("other", str(uuid4()))]:
        response = client.post("/payments", headers={"X-Request-ID": invocation, "Idempotency-Key": key},
                               json={"source_account_id": source, "destination_account_id": recipient,
                                     "amount_cents": 25})
        assert response.status_code == 201
    history = HistoryEvidence(attempts={request_id: Attempt(request_id, recipient, 25, "owned")})
    modes = []

    def verify_snapshot(connection, cursor, statement, parameters, context, executemany):
        if "FROM payments" in statement:
            cursor.execute("SHOW transaction_read_only")
            read_only, = cursor.fetchone()
            cursor.execute("SHOW transaction_isolation")
            isolation, = cursor.fetchone()
            modes.append((read_only, isolation))

    event.listen(engine, "before_cursor_execute", verify_snapshot)
    try:
        snapshot = read_financial_state(engine, history)
    finally:
        event.remove(engine, "before_cursor_execute", verify_snapshot)

    assert modes == [("on", "repeatable read")]
    assert [row["request_id"] for row in snapshot.payments] == [request_id]
    assert len(snapshot.journals) == 1
    assert snapshot.journals[0]["payment_id"] == snapshot.payments[0]["payment_id"]
    assert snapshot.accounts[source] == {"balance_cents": 50, "journal_balance_cents": 50}
    assert snapshot.accounts[recipient] == {"balance_cents": 50, "journal_balance_cents": 50}
