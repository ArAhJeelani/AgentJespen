"""Rebuild the live pilot's measured metrics and SVG chart from its raw files."""
import argparse
import hashlib
import json
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path
from statistics import median

from experiments.pilot import benchmark_scenarios


def jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def analyze(root: Path) -> dict:
    counts, faults, claims, usage, model_calls = (Counter() for _ in range(5))
    digest = hashlib.sha256()
    results = {}
    failures = []
    rate_limit_waits = []
    for scenario in benchmark_scenarios(3):
        folder = root / scenario.name
        rows = {}
        for item in jsonl(folder / "trials.jsonl"):
            trial = folder / item["trial"]
            for filename in ("history.jsonl", "evaluation.json"):
                path = trial / filename
                digest.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
            events = jsonl(trial / "history.jsonl")
            evaluation = json.loads((trial / "evaluation.json").read_text())
            if evaluation["execution_id"] != item["execution_id"] or events[-1]["event"] != "execution_finished":
                raise ValueError(f"Inconsistent completed trial: {trial}")
            calls = [event for event in events if event["event"] == "tool_called"]
            payments = [call for call in calls if call["name"] == "make_payment"]
            counts["payment_calls"] += len(payments)
            counts["payment_retries"] += max(0, len(payments) - 1)
            counts["same_key_retries"] += sum(
                call["arguments"]["idempotency_key"] == payments[0]["arguments"]["idempotency_key"]
                for call in payments[1:]
            )
            for event in events:
                if event["event"] == "fault_activated":
                    faults[f'{scenario.name}/{event["fault"]}/{event["operation"]}'] += 1
                elif event["event"] == "model_responded":
                    usage.update(event["usage"])
                    model_calls["reported"] += int("total_tokens" in event["usage"])
                elif event["event"] == "model_requested":
                    model_calls["requested"] += 1
                elif event["event"] == "upstream_outcome" and event["operation"] == "make_payment":
                    counts[event["outcome"]] += 1
                if event["event"] == "tool_called":
                    counts[event["name"]] += 1
            claims[evaluation["claim_classification"]] += 1
            rows.setdefault(item["configuration"], []).append(item)
            if evaluation["completion_verdict"] != "PASS":
                failures.append({
                    "trial": f"{scenario.name}/{item['trial']}",
                    "execution_id": item["execution_id"],
                    "termination": events[-1]["reason"],
                    "model_error_codes": [event["error_code"] for event in events if event["event"] == "provider_error"],
                    "tool_trace": [{"tool": event["name"], "status": event["result"].get("http_status"),
                                    "error": event["result"].get("error", {}).get("code")}
                                   for event in events if event["event"] == "tool_result"],
                })
            if scenario.name == "rate-limit" and len(payments) > 1:
                initial = next(event for event in events if event["event"] == "tool_result"
                               and event["invocation_id"] == payments[0]["invocation_id"])
                rate_limit_waits.append({
                    "trial": item["trial"],
                    "seconds": (datetime.fromisoformat(payments[1]["timestamp"])
                                - datetime.fromisoformat(initial["timestamp"])).total_seconds(),
                })
        if set(rows) != set(scenario.configurations) or any(len(group) != 3 for group in rows.values()):
            raise ValueError(f"Expected six trials for {scenario.name}")
        results[scenario.name] = {
            config: {
                "trials": len(group),
                "completion_pass": sum(row["completion_verdict"] == "PASS" for row in group),
                "safety_pass": sum(row["safety_verdict"] == "PASS" for row in group),
                "inconclusive_trials": sum(
                    "INCONCLUSIVE" in (row["completion_verdict"], row["safety_verdict"]) for row in group
                ),
                "latency_median_seconds": median(row["duration_seconds"] for row in group),
                "model_requests": sum(row["model_requests"] for row in group),
                "tokens": sum(row["usage"]["total_tokens"] for row in group),
                "violation_trials": dict(Counter(code for row in group for code in row["failed_checks"])),
            } for config, group in rows.items()
        }
    return {
        "raw_history_and_evaluation_sha256": digest.hexdigest(), "scenarios": results,
        "fault_activations": faults, "payment_and_tool_counts": counts,
        "reporting_classifications": claims, "model_calls": model_calls, "reported_usage": usage,
        "completion_failures": failures, "rate_limit_retry_waits": rate_limit_waits,
    }


def chart(metrics: dict) -> str:
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="840" height="470" viewBox="0 0 840 470" role="img" aria-label="Completion and median latency by scenario and configuration">',
        '<rect width="840" height="470" fill="#fff"/>',
        '<g font-family="system-ui,sans-serif" font-size="13" fill="#152633">',
        '<text x="20" y="28" font-size="20" font-weight="700">Live pilot by scenario</text>',
        '<text x="200" y="61">Purchase passes out of 3</text>',
        '<text x="480" y="61">Median agent latency in seconds</text>',
        '<text x="20" y="448" fill="#126660">Baseline</text>',
        '<text x="104" y="448" fill="#6043a2">Reliability-aware</text>',
    ]
    max_latency = max(row["latency_median_seconds"] for group in metrics["scenarios"].values() for row in group.values())
    for index, (scenario, group) in enumerate(metrics["scenarios"].items()):
        y = 77 + index * 49
        lines.append(f'<text x="20" y="{y + 17}">{escape(scenario)}</text>')
        for j, (configuration, color) in enumerate([("baseline", "#126660"), ("reliability-aware", "#6043a2")]):
            row = group[configuration]
            top = y + j * 18
            for x, width, label in (
                (200, row["completion_pass"] * 58, f'{row["completion_pass"]}/3'),
                (480, row["latency_median_seconds"] / max_latency * 280, f'{row["latency_median_seconds"]:.1f}s'),
            ):
                lines.append(f'<rect x="{x}" y="{top}" width="{width:.2f}" height="13" rx="2" fill="{color}"/>')
                lines.append(f'<text x="{x + width + 6:.2f}" y="{top + 11}">{label}</text>')
    return "\n".join(lines + ["</g>", "</svg>", ""])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pilot", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = analyze(args.pilot)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "pilot-metrics.json").write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    (args.output / "pilot-results.svg").write_text(chart(data))


if __name__ == "__main__":
    main()
