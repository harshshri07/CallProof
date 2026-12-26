from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from callproof.config import load_env
from callproof.engine import CallSession
from callproof.store import DATA, list_bookings

load_env()

SUITE = Path(__file__).resolve().parents[2] / "evals" / "suite.json"
RESULTS = DATA / "eval.json"


def run_suite() -> dict:
    cases = json.loads(SUITE.read_text(encoding="utf-8"))
    rows = []
    previous = os.environ.get("CALLPROOF_DB")
    try:
        for case in cases:
            folder = Path(tempfile.mkdtemp(prefix="callproof-eval-"))
            os.environ["CALLPROOF_DB"] = str(folder / "callproof.db")
            session = CallSession()
            result = session.snapshot()
            for turn in case["turns"]:
                result = session.hear(turn)
            passed = result["status"] == case["expect_status"]
            if case.get("expect_bookings") is not None:
                passed = passed and len(list_bookings()) == case["expect_bookings"]
            rows.append(
                {
                    "name": case["name"],
                    "passed": passed,
                    "status": result["status"],
                    "expect_status": case["expect_status"],
                }
            )
    finally:
        if previous is None:
            os.environ.pop("CALLPROOF_DB", None)
        else:
            os.environ["CALLPROOF_DB"] = previous
    summary = {
        "passed": sum(1 for row in rows if row["passed"]),
        "total": len(rows),
        "cases": rows,
    }
    DATA.mkdir(parents=True, exist_ok=True)
    RESULTS.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    summary = run_suite()
    print(f"{summary['passed']}/{summary['total']} eval cases passed")
    for row in summary["cases"]:
        mark = "PASS" if row["passed"] else "FAIL"
        print(f"{mark} {row['name']} -> {row['status']}")


if __name__ == "__main__":
    main()
