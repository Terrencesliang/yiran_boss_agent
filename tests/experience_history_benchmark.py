
"""Opt-in real-model comparison against the repository's frozen HR cases."""
import json
import os
from datetime import date
from pathlib import Path

from boss_agent.experience_policy import shadow
from boss_agent.job_agent import load_local_llm_env


def run():
    load_local_llm_env(override=True)
    cases = json.loads((Path(__file__).parent / "fixtures/phase5_shadow_cases.json").read_text("utf8"))
    policy = dict(target_experience="人力资源", description="实际承担人力资源职责，含实习、兼职",
                  dimensions=[], exclusions=[], related_concepts=[], strictness="standard")
    calls = ms = correct = n = reviews = 0
    for c in cases:
        if c.get("tag") != "hr":
            continue
        data = dict(candidate_profile={"resume_sources": {k:c[k] for k in ("dom", "ocr") if c.get(k)}},
                    candidate_evidence={"capture_status":"partial" if c.get("warnings") else "complete"}, hard_filters=[])
        result = shadow(data, {"hard_filters": c["hard"]}, dict(version=1, policies=[policy]),
                        os.getenv("BOSS_AGENT_LLM_MODEL"), date(2026,1,1))["results"][0]
        exp = c["expected"][0]
        pred = result["status"]
        n += 1
        correct += pred == ("UNKNOWN" if exp=="CONFLICT" else exp)
        reviews += pred == "UNKNOWN"
        calls += result["metrics"]["calls"]
        ms += result["metrics"]["elapsed_ms"]
        print(c["id"],exp,pred,result["confirmed_months"],result["possible_months"],flush=True)
    print(n, correct, reviews, calls, ms)


if __name__ == "__main__":
    run()
