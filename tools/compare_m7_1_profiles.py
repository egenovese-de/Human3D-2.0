"""Compare matching empirical scenario measurements, without inferring physical workstation performance."""
import json
from pathlib import Path
import sys

def compare(before, after):
    for key in ("fixture_commit", "qt_platform"):
        if before[key] != after[key]:
            raise ValueError(f"Non-comparable {key}")
    candidates = {item["scenario"]: item for item in after["attempts"]}
    rows = []
    for first in before["attempts"]:
        second = candidates[first["scenario"]]
        if first["metadata"]["status"] != second["metadata"]["status"]:
            raise ValueError(f"Different outcomes: {first['scenario']}")
        a, b = first["wall_seconds"], second["wall_seconds"]
        rows.append({"scenario": first["scenario"], "status": first["metadata"]["status"],
                     "baseline_seconds": a, "candidate_seconds": b, "change_seconds": b - a,
                     "change_percent": (b / a - 1) * 100,
                     "baseline_peak_rss_bytes": first["peak_process_rss_bytes"],
                     "candidate_peak_rss_bytes": second["peak_process_rss_bytes"]})
    return {"scope": "One paired synthetic session on the same runner; cumulative process peak RSS; no statistical or workstation inference.",
            "baseline_revision": before["attempts"][0]["metadata"]["request"]["application_revision"],
            "candidate_revision": after["attempts"][0]["metadata"]["request"]["application_revision"],
            "fixture_commit": before["fixture_commit"], "qt_platform": before["qt_platform"],
            "baseline_startup_s": before["startup_seconds_to_show"], "candidate_startup_s": after["startup_seconds_to_show"],
            "scenarios": rows}

if __name__ == "__main__":
    a, b, out = map(Path, sys.argv[1:])
    report = compare(json.loads(a.read_text()), json.loads(b.read_text()))
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
