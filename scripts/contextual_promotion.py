"""Statistical refusal is distinct from a broken replay."""

import math


class PromotionDeclined(RuntimeError):
    def __init__(self, reason, audit):
        super().__init__(reason)
        self.audit = audit


def validate_holdout(audit):
    paired = audit["paired_gain"]
    low, high = paired["gain_95pct_ci"]
    n = audit["holdout_targets"]
    values = [low, high, paired["log_loss_gain"], audit["validation_slope"]]
    for model in ("baseline", "candidate"):
        metrics = audit[model]
        if metrics["covered"] != n:
            raise ValueError("Incomplete paired holdout")
        values.extend(metrics[key] for key in ("log_loss", "brier", "ece_10"))
    if (
        n < 2 or not all(map(math.isfinite, values))
        or not low <= paired["log_loss_gain"] <= high
        or paired["status"] not in {"SUPPORTED", "REJECTED", "INCONCLUSIVE"}
    ):
        raise ValueError("Invalid promotion holdout")
