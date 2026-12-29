"""Tests for the calibrated SVM open-set acceptance threshold."""
import unittest

import numpy as np

from train_sign_detector.open_set import ALGORITHM, classify_with_envelope


class SVMRejectionThresholdTests(unittest.TestCase):
    def setUp(self):
        self.calibration = {
            "algorithm": ALGORITHM,
            "features": np.asarray([[0.0], [10.0]], dtype=np.float32),
            "labels": np.asarray([4, 1], dtype=np.int32),
            "thresholds": {"4": 2.0, "1": 2.0},
        }

    def test_multiplier_makes_svm_open_set_decision_stricter_or_more_permissive(self):
        strict = classify_with_envelope(
            np.asarray([1.5], dtype=np.float32),
            4,
            self.calibration,
            threshold_multiplier=0.5,
        )
        default = classify_with_envelope(
            np.asarray([1.5], dtype=np.float32), 4, self.calibration
        )
        permissive = classify_with_envelope(
            np.asarray([1.5], dtype=np.float32),
            4,
            self.calibration,
            threshold_multiplier=1.5,
        )

        self.assertFalse(strict["accepted"])
        self.assertEqual(strict["reason"], "outside_class_envelope")
        self.assertTrue(default["accepted"])
        self.assertTrue(permissive["accepted"])
        self.assertAlmostEqual(strict["threshold"], 1.0)
        self.assertAlmostEqual(default["threshold"], 2.0)
        self.assertAlmostEqual(permissive["threshold"], 3.0)

    def test_multiplier_rejects_non_positive_non_finite_and_boolean_values(self):
        for value in (0, -1, float("inf"), float("nan"), True, "bad"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                classify_with_envelope(
                    np.asarray([1.5], dtype=np.float32),
                    4,
                    self.calibration,
                    threshold_multiplier=value,
                )


if __name__ == "__main__":
    unittest.main()
