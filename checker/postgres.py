"""Read the simulator's committed financial evidence in a consistent snapshot."""
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.engine import Engine

from checker.history import HistoryEvidence


@dataclass
class FinancialEvidence:
    payments: list[dict] = field(default_factory=list)
    journals: list[dict] = field(default_factory=list)
    accounts: dict[str, dict] = field(default_factory=dict)


def read_financial_state(engine: Engine, history: HistoryEvidence) -> FinancialEvidence:
    if engine.dialect.name != "postgresql":
        raise ValueError("Financial evidence requires PostgreSQL")
    request_ids = list(history.attempts)
    keys = sorted({attempt.key for attempt in history.attempts.values()})
    with engine.connect() as connection, connection.begin():
        connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        parameters = {"requests": request_ids, "keys": keys}
        payments = [dict(row) for row in connection.execute(text("""
            SELECT id::text AS payment_id, request_id, idempotency_key,
                   source_account_id::text, destination_account_id::text,
                   amount_cents, status, failure_code
            FROM payments
            WHERE request_id = ANY(CAST(:requests AS text[]))
               OR idempotency_key = ANY(CAST(:keys AS text[]))
            ORDER BY id
        """), parameters).mappings()]
        journals = {}
        for row in connection.execute(text("""
            SELECT t.id::text AS ledger_transaction_id, t.payment_id::text,
                   t.request_id, e.account_id::text, e.delta_cents
            FROM ledger_transactions t
            LEFT JOIN ledger_entries e ON e.transaction_id = t.id
            WHERE t.request_id = ANY(CAST(:requests AS text[]))
               OR t.payment_id = ANY(CAST(:payments AS uuid[]))
            ORDER BY t.id, e.account_id
        """), {"requests": request_ids, "payments": [row["payment_id"] for row in payments]}).mappings():
            journal = journals.setdefault(row["ledger_transaction_id"], {
                "ledger_transaction_id": row["ledger_transaction_id"],
                "payment_id": row["payment_id"], "request_id": row["request_id"], "postings": [],
            })
            if row["account_id"] is not None:
                journal["postings"].append({"account_id": row["account_id"], "delta_cents": row["delta_cents"]})

        account_ids = {row[column] for row in payments
                       for column in ("source_account_id", "destination_account_id")}
        account_ids.update(post["account_id"] for journal in journals.values() for post in journal["postings"])
        accounts = {
            row["account_id"]: {
                "balance_cents": row["balance_cents"],
                "journal_balance_cents": int(row["journal_balance_cents"]),
            }
            for row in connection.execute(text("""
                SELECT a.id::text AS account_id, a.balance_cents,
                       COALESCE(sum(e.delta_cents), 0) AS journal_balance_cents
                FROM accounts a LEFT JOIN ledger_entries e ON e.account_id = a.id
                WHERE a.id = ANY(CAST(:accounts AS uuid[]))
                GROUP BY a.id, a.balance_cents
                ORDER BY a.id
            """), {"accounts": sorted(account_ids)}).mappings()
        }
    return FinancialEvidence(payments, list(journals.values()), accounts)
