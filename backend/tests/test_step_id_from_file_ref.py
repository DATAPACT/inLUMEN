"""_step_id_from_file_ref gives the same result as the old regular expression.

The old expression (CodeQL py/polynomial-redos) is kept here as the reference.
Same method as tests/test_step_id_from_bucket.py.
"""

import random
import re
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from export.deployment_agents import _step_id_from_file_ref  # noqa: E402

OLD_STEP_ID = re.compile(r"files-step-id-(.+)$")


def old_step_id(file_ref):
    step_id = str(file_ref.get("step_id") or "").strip()
    if step_id:
        return step_id
    bucket = str(file_ref.get("bucket") or "").strip().lower()
    match = OLD_STEP_ID.search(bucket)
    return match.group(1).strip() if match else ""


class StepIdFromFileRefTest(unittest.TestCase):
    def test_known_names(self):
        for file_ref, expected in (
            ({"bucket": "files-step-id-7"}, "7"),
            ({"bucket": "Files-Step-Id-Node_2"}, "node_2"),
            ({"bucket": "inlumen/files-step-id-a/b"}, "a/b"),
            ({"bucket": "files-step-id-a-files-step-id-b"}, "a-files-step-id-b"),
            ({"bucket": "files-step-id-"}, ""),
            ({"bucket": "files-step-id-a\nb"}, ""),
            ({"bucket": "files-step-id-\nfiles-step-id-x"}, "x"),
            ({"bucket": "files-step-id- x "}, "x"),
            ({"bucket": "  files-step-id-4\n"}, "4"),
            ({"bucket": "", "step_id": " s1 "}, "s1"),
            ({"bucket": None}, ""),
            ({}, ""),
        ):
            with self.subTest(file_ref=file_ref):
                self.assertEqual(expected, _step_id_from_file_ref(file_ref))
                self.assertEqual(old_step_id(file_ref), _step_id_from_file_ref(file_ref))

    def test_matches_the_regular_expression_on_random_names(self):
        pieces = ["files-step-id-", "FILES-STEP-ID-", "files-step-id", "f", "-", "/",
                  "a", "1", "\n", "\r", " ", "\t", "_", ".", "İ", "\x85"]
        rng = random.Random(20261129)
        for _ in range(30000):
            bucket = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 12)))
            file_ref = {"bucket": bucket}
            self.assertEqual(old_step_id(file_ref), _step_id_from_file_ref(file_ref), repr(bucket))

    def test_long_repeated_marker_is_fast(self):
        bucket = "files-step-id-a" * 20000 + "\nx"
        started = time.perf_counter()
        self.assertEqual("", _step_id_from_file_ref({"bucket": bucket}))
        self.assertLess(time.perf_counter() - started, 0.5)


if __name__ == "__main__":
    unittest.main()
