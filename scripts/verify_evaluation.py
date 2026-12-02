"""Verify answer keys through read-only RPC methods. No LLM scoring is implied."""

import argparse
import json
from pathlib import Path
from xml.etree import ElementTree

from hcl_mcp.config import Settings
from hcl_mcp.worker import WorkerClient


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, required=True)
    args = parser.parse_args()
    client = WorkerClient(Settings.load(args.home))
    try:
        jobs, offset = [], 0
        while True:
            page = client.call("hcl_list_jobs", lab_id="eval-lab", limit=1, offset=offset)
            jobs.extend(page["items"])
            if page["next_offset"] is None:
                break
            offset = page["next_offset"]
        records = []
        for job in jobs:
            records.append(
                (
                    client.call("hcl_get_plan", plan_id=job["plan_id"]),
                    client.call("hcl_get_job", job_id=job["id"], limit=100),
                )
            )
        first = next((p, j) for p, j in records if any(s["kind"] == "vlan" for s in p["steps"]))
        second = next((p, j) for p, j in records if any(s["kind"] == "ospf" for s in p["steps"]))
        evidence = client.call(
            "hcl_get_evidence", evidence_id=first[1]["evidence_refs"]["items"][0]
        )
        topology = client.call("hcl_get_topology", lab_id="eval-lab")
        capabilities = client.call("hcl_get_capabilities", lab_id="eval-lab")
        assert topology["lab"]["backend"] == capabilities["execution_scope"]
        actual = [
            second[1]["status"],
            next(c["status"] for c in second[1]["checks"]["items"] if c["kind"] == "protocol"),
            str(len(second[1]["saves"])),
            str(any(j["live_acceptance_passed"] for _, j in records)).lower(),
            str(len({s["device_id"] for p, _ in records for s in p["steps"]})),
            next(s["target"] for s in first[0]["steps"] if s["kind"] == "port"),
            str(
                sum(
                    c["kind"] == "persistence" and c["status"] == "passed"
                    for c in first[1]["checks"]["items"]
                )
            ),
            second[1]["error"]["code"],
            topology["lab"]["backend"],
            str(evidence["encrypted"]).lower(),
        ]
        document = Path(__file__).resolve().parents[1] / "evals" / "questions.xml"
        expected = [pair.findtext("answer") for pair in ElementTree.parse(document).getroot()]
        assert len(actual) == len(expected) == 10
        if actual != expected:
            raise SystemExit(json.dumps({"expected": expected, "actual": actual}))
        print(json.dumps({"verified_answers": 10, "llm_evaluation_run": False, "answers": actual}))
    finally:
        client.stop()


if __name__ == "__main__":
    main()
