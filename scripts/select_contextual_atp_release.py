"""Select the complete ATP candidate or retain the checked-in pair."""

import json
import os
from pathlib import Path

from scripts import promote_contextual_atp_serve_return_v2 as serve
from scripts import promote_contextual_atp_structural_v8 as structural
from scripts.contextual_promotion import PromotionDeclined


def select(work, replay):
    prefix = "contextual-family-combination-v18"
    previous = work / f"{prefix}-baseline.json"
    frozen = work / f"{prefix}-frozen-wta.json"
    audits = []
    for builder, suffix in ((structural, "-structural"), (serve, "")):
        try:
            contract, audit = builder.build_contract(replay, previous, frozen)
        except PromotionDeclined as exc:
            return {"promote": False, "reason": str(exc), "audits": audits + [exc.audit]}
        audits.append(audit)
        previous = work / f"{prefix}{suffix}.json"
        previous.write_text(
            json.dumps(contract, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    return {"promote": True, "reason": "BOTH_SUPPORTED", "audits": audits}


def main():
    work = Path(".tmp/v18")
    decision = select(work, Path(".tmp/contextual-rating-replay"))
    content = json.dumps(decision, indent=2, allow_nan=False)
    (work / "promotion-decision.json").write_text(content, encoding="utf-8")
    print(content)
    if not decision["promote"]:
        print("::warning::Mantidos os dois contratos aprovados. " + decision["reason"])
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(f"### Seleção ATP — {decision['reason']}\n\n```json\n{content}\n```\n")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"promote={json.dumps(decision['promote'])}\n")


if __name__ == "__main__":
    main()
