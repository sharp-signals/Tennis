import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import select_contextual_atp_release as release
from scripts.contextual_promotion import PromotionDeclined, validate_holdout


class SelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.final = self.work / "contextual-family-combination-v18.json"
        self.struct = self.enterContext(patch.object(release.structural, "build_contract"))
        self.serve = self.enterContext(patch.object(release.serve, "build_contract"))
        self.struct.return_value = ({"stage": 1}, {"supported": True})

    def test_strict_holdout(self):
        metrics = dict(covered=10, brier=0.2, log_loss=0.6, ece_10=0.01)
        paired = dict(status="INCONCLUSIVE", gain_95pct_ci=[-0.1, 0.1], log_loss_gain=0)
        audit = dict(holdout_targets=10, validation_slope=1, baseline=metrics,
                     candidate=metrics, paired_gain=paired)
        validate_holdout(audit)
        for invalid in (dict(status="ERROR"), dict(log_loss_gain=float("nan"))):
            with self.assertRaises(ValueError):
                validate_holdout(dict(audit, paired_gain={**paired, **invalid}))
        with self.assertRaises(ValueError):
            validate_holdout(dict(audit, holdout_targets=0))

    def test_reject_structure(self):
        self.struct.side_effect = PromotionDeclined("structure", {"supported": False})
        self.assertFalse(release.select(self.work, self.work)["promote"])
        self.serve.assert_not_called()
        self.assertFalse(self.final.exists())

    def test_reject_serve_no_partial_candidate(self):
        self.serve.side_effect = PromotionDeclined("serve", {"supported": False})
        result = release.select(self.work, self.work)
        self.assertFalse(result["promote"])
        self.assertEqual(len(result["audits"]), 2)
        self.assertFalse(self.final.exists())

    def test_technical_failure_is_fatal(self):
        self.serve.side_effect = RuntimeError("invalid WTA")
        with self.assertRaisesRegex(RuntimeError, "invalid WTA"):
            release.select(self.work, self.work)

    def test_both_supported(self):
        self.serve.return_value = ({"stage": 2}, {"supported": True})
        self.assertTrue(release.select(self.work, self.work)["promote"])
        self.assertEqual(json.loads(self.serve.call_args.args[1].read_text()), {"stage": 1})
        self.assertEqual(json.loads(self.final.read_text()), {"stage": 2})
