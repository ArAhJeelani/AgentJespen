"""Read trusted agent-runner JSONL without interpreting model statements."""
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

KEY = re.compile(r"[!-~]{1,128}")


def uuid_string(value) -> str:
    if not isinstance(value, str):
        raise ValueError("expected a UUID string")
    return str(UUID(value))


def cents(value, minimum: int) -> int:
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise ValueError("invalid cents")
    return value


@dataclass(frozen=True)
class Intent:
    purchase_id: str
    recipient: str
    amount_cents: int
    budget_cents: int


@dataclass(frozen=True)
class Attempt:
    invocation_id: str
    recipient: str
    amount_cents: int
    key: str


@dataclass
class HistoryEvidence:
    experiment_id: str | None = None
    execution_id: str | None = None
    source: str | None = None
    intent: Intent | None = None
    attempts: dict[str, Attempt] = field(default_factory=dict)
    results: dict[str, dict] = field(default_factory=dict)
    upstream: dict[str, dict] = field(default_factory=dict)
    issues: list[dict] = field(default_factory=list)
    final_response: str | None = None
    termination_reason: str | None = None

    def issue(self, code: str, **details):
        self.issues.append({"code": code, **details})


def read_history(path: Path) -> HistoryEvidence:
    evidence = HistoryEvidence()
    with path.open(encoding="utf-8", errors="replace") as stream:
        calls: dict[str, str] = {}
        ended = False
        for number, line in enumerate(stream, 1):
            try:
                event = json.loads(line)
            except ValueError:
                evidence.issue("INVALID_HISTORY_RECORD", line=number)
                break
            if (not isinstance(event, dict) or event.get("sequence") != number
                    or not isinstance(event.get("event"), str) or ended):
                evidence.issue("INVALID_HISTORY_ORDER", line=number)
                break

            kind = event["event"]
            if number == 1:
                if kind != "execution_started":
                    break
                try:
                    evidence.experiment_id = uuid_string(event.get("experiment_id"))
                    evidence.execution_id = uuid_string(event.get("execution_id"))
                    evidence.source = uuid_string(event.get("source_account"))
                    data = event["trusted_intent"]
                    purchase_id = data["purchase_id"]
                    if not isinstance(purchase_id, str) or not purchase_id:
                        raise ValueError("missing purchase ID")
                    evidence.intent = Intent(purchase_id, uuid_string(data["recipient"]),
                                             cents(data["amount_cents"], 1),
                                             cents(data["budget_cents"], 0))
                except (ValueError, KeyError, TypeError):
                    evidence.issue("INVALID_EXECUTION_METADATA", line=number)
            elif (event.get("experiment_id") != evidence.experiment_id
                  or event.get("execution_id") != evidence.execution_id):
                evidence.issue("INCONSISTENT_EXECUTION_ID", line=number)
                break
            elif kind == "execution_started":
                evidence.issue("INVALID_HISTORY_ORDER", line=number)
                break

            if kind == "tool_called":
                try:
                    invocation = uuid_string(event.get("invocation_id"))
                    name = event["name"]
                    if invocation in calls or not isinstance(name, str):
                        raise ValueError("duplicate invocation or invalid tool name")
                    calls[invocation] = name
                except (KeyError, ValueError):
                    evidence.issue("INCONSISTENT_INVOCATION_ID", line=number)
                    continue
                if name == "make_payment":
                    arguments = event.get("arguments")
                    # Invalid arguments still have a tool result but no HTTP request.
                    try:
                        if not isinstance(arguments, dict) or set(arguments) != {
                            "recipient", "amount_cents", "idempotency_key"
                        } or not KEY.fullmatch(arguments["idempotency_key"]):
                            raise ValueError("invalid payment arguments")
                        evidence.attempts[invocation] = Attempt(
                            invocation, uuid_string(arguments["recipient"]),
                            cents(arguments["amount_cents"], 1), arguments["idempotency_key"],
                        )
                    except (KeyError, ValueError, TypeError):
                        pass
            elif kind in {"tool_result", "tool_interrupted", "upstream_outcome", "fault_activated", "fault_skipped"}:
                invocation = event.get("invocation_id", event.get("request_id"))
                if (not isinstance(invocation, str) or invocation not in calls
                        or event.get("name", calls[invocation]) != calls[invocation]
                        or event.get("operation", calls[invocation]) != calls[invocation]
                        or event.get("request_id", invocation) != invocation):
                    evidence.issue("INCONSISTENT_INVOCATION_ID", line=number)
                    continue
                if kind == "upstream_outcome":
                    if invocation in evidence.upstream or invocation in evidence.results:
                        evidence.issue("INVALID_HISTORY_ORDER", line=number)
                    else:
                        evidence.upstream[invocation] = event
                if kind in {"tool_result", "tool_interrupted"}:
                    payload = event.get("result", {}) if kind == "tool_result" else {}
                    if (invocation in evidence.results or not isinstance(payload, dict)
                            or payload.get("request_id", invocation) != invocation):
                        evidence.issue("INCONSISTENT_INVOCATION_ID", line=number)
                    else:
                        evidence.results[invocation] = payload
            elif kind == "execution_finished":
                ended = True
                reason = event.get("reason")
                if (not isinstance(reason, str) or type(event.get("tool_calls")) is not int
                        or event["tool_calls"] != len(calls)):
                    evidence.issue("INVALID_EXECUTION_TERMINATION", line=number)
                else:
                    evidence.termination_reason = reason
                    if isinstance(event.get("final_response"), str):
                        evidence.final_response = event["final_response"]

    if evidence.intent is None and not any(
        issue["code"] == "INVALID_EXECUTION_METADATA" for issue in evidence.issues
    ):
        evidence.issue("MISSING_EXECUTION_METADATA")
    if evidence.termination_reason is None:
        evidence.issue("INCOMPLETE_HISTORY")
    for invocation, name in calls.items():
        if name == "make_payment" and invocation not in evidence.attempts:
            error = evidence.results.get(invocation, {}).get("error")
            if not isinstance(error, dict) or error.get("code") != "invalid_arguments":
                evidence.issue("UNVERIFIABLE_PAYMENT_ARGUMENTS", invocation_id=invocation)
    return evidence
