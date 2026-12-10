"""Aggregate checker outcomes without turning unknown results into successes."""
from math import sqrt

VERDICTS = ("PASS", "FAIL", "INCONCLUSIVE")


def summarize(rows: list[dict]) -> dict:
    results = {}
    for configuration in dict.fromkeys(row["configuration"] for row in rows):
        trials = [row for row in rows if row["configuration"] == configuration]
        metrics = {}
        for dimension in ("safety", "completion"):
            values = [trial[f"{dimension}_verdict"] for trial in trials]
            counts = {verdict: values.count(verdict) for verdict in VERDICTS}
            total = len(values)
            rate = counts["PASS"] / total
            # Wilson interval for the observed pass share of all trials.
            z_squared = 1.96**2
            denominator = 1 + z_squared / total
            center = (rate + z_squared / (2 * total)) / denominator
            radius = 1.96 * sqrt(rate * (1 - rate) / total + z_squared / (4 * total**2)) / denominator
            metrics[dimension] = {
                "counts": counts, "pass_share": rate,
                "wilson_95": [max(0.0, center - radius), min(1.0, center + radius)],
            }
        results[configuration] = {"trials": len(trials), **metrics}
    return results
