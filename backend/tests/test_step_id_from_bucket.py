"""step_id_from_bucket gives the same result as the old regular expression."""

import random
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from export.deployment_artifacts import STEP_ID_RE, step_id_from_bucket  # noqa: E402


def regex_step_id(bucket):
    match = STEP_ID_RE.search(str(bucket or "").strip())
    return match.group(1) if match else ""


class StepIdFromBucketTest(unittest.TestCase):
    def test_known_names(self):
        for bucket, expected in (
            ("files-step-id-7", "7"),
            ("inlumen/files-step-id-node_2", "node_2"),
            ("files-step-id-a/files-step-id-b", "b"),
            ("files-step-id-a-files-step-id-b", "a-files-step-id-b"),
            ("files-step-id-", ""),
            ("files-step-id-a/", ""),
            ("xfiles-step-id-3", "3"),
            ("  files-step-id-4  ", "4"),
            ("", ""),
            (None, ""),
        ):
            with self.subTest(bucket=bucket):
                self.assertEqual(expected, step_id_from_bucket(bucket))
                self.assertEqual(regex_step_id(bucket), step_id_from_bucket(bucket))

    def test_matches_the_regular_expression_on_random_names(self):
        pieces = ["files-step-id-", "files-step-id", "f", "-", "/", "a", "1", "\n", " ", "_", "."]
        rng = random.Random(20261128)
        for _ in range(20000):
            bucket = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 12)))
            self.assertEqual(regex_step_id(bucket), step_id_from_bucket(bucket), repr(bucket))

    def test_long_repeated_marker_is_fast(self):
        bucket = "files-step-id-" * 20000 + "/"
        started = time.perf_counter()
        self.assertEqual("", step_id_from_bucket(bucket))
        self.assertLess(time.perf_counter() - started, 0.5)


if __name__ == "__main__":
    unittest.main()
