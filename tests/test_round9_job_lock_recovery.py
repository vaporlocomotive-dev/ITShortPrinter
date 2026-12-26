from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
for _path in (str(SRC_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _load_script_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class JobLockRecoveryRound9Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.job_dir = Path(self._tmp.name) / "two_hour_job"
        self.lock_file = self.job_dir / "run.lock"
        self.job = _load_script_module(
            "run_two_hour_short_job_round9", SCRIPTS_DIR / "run_two_hour_short_job.py"
        )
        self.patch_job_dir = patch.object(self.job, "JOB_DIR", self.job_dir)
        self.patch_lock_file = patch.object(self.job, "LOCK_FILE", self.lock_file)
        self.patch_job_dir.start()
        self.patch_lock_file.start()
        self.addCleanup(self.patch_job_dir.stop)
        self.addCleanup(self.patch_lock_file.stop)
        self.job._LOCK_OWNER_TOKEN = None
        self.addCleanup(setattr, self.job, "_LOCK_OWNER_TOKEN", None)

    def test_acquire_lock_write_failure_removes_partial_lock_file(self):
        with patch.object(self.job.json, "dump", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.job.acquire_lock(10)

        self.assertFalse(self.lock_file.exists())
        self.assertIsNone(self.job._LOCK_OWNER_TOKEN)

    def test_stale_lock_unlink_permission_failure_stays_safe_and_retryable(self):
        self.job_dir.mkdir(parents=True, exist_ok=True)
        self.lock_file.write_text(
            json.dumps(
                {
                    "pid": 999999,
                    "started_at": self.job._now() - 3600,
                    "owner_token": "old-owner",
                }
            ),
            encoding="utf-8",
        )

        with patch.object(
            Path, "unlink", autospec=True, side_effect=PermissionError("antivirus lock")
        ), patch.object(self.job.time, "sleep"):
            self.assertFalse(self.job.acquire_lock(10))

        self.assertTrue(self.lock_file.exists())
        self.assertIsNone(self.job._LOCK_OWNER_TOKEN)

        # A later retry can acquire once the stale lock becomes removable.
        self.assertTrue(self.job.acquire_lock(10))
        self.assertTrue(self.lock_file.exists())
        stored = json.loads(self.lock_file.read_text(encoding="utf-8"))
        self.assertEqual(stored["owner_token"], self.job._LOCK_OWNER_TOKEN)

    def test_stale_lock_retries_transient_unlink_permission_error(self):
        self.job_dir.mkdir(parents=True, exist_ok=True)
        self.lock_file.write_text(
            json.dumps(
                {
                    "pid": 999999,
                    "started_at": self.job._now() - 3600,
                    "owner_token": "old-owner",
                }
            ),
            encoding="utf-8",
        )
        real_unlink = Path.unlink
        attempts: list[int] = []

        def flaky_unlink(path_self, *args, **kwargs):
            if path_self == self.lock_file:
                attempts.append(1)
                if len(attempts) <= 2:
                    raise PermissionError("transient lock")
            return real_unlink(path_self, *args, **kwargs)

        with patch.object(
            Path, "unlink", autospec=True, side_effect=flaky_unlink
        ), patch.object(self.job.time, "sleep"):
            self.assertTrue(self.job.acquire_lock(10))

        self.assertEqual(len(attempts), 3)
        self.assertEqual(self.job._LOCK_OWNER_TOKEN is None, False)

    def test_release_lock_retries_and_does_not_raise_when_held_by_another_process(self):
        self.assertTrue(self.job.acquire_lock(10))
        real_unlink = Path.unlink
        attempts: list[int] = []

        def flaky_unlink(path_self, *args, **kwargs):
            if path_self == self.lock_file:
                attempts.append(1)
                if len(attempts) <= 2:
                    raise PermissionError("transient lock")
            return real_unlink(path_self, *args, **kwargs)

        with patch.object(
            Path, "unlink", autospec=True, side_effect=flaky_unlink
        ), patch.object(self.job.time, "sleep"):
            self.job.release_lock()

        self.assertEqual(len(attempts), 3)
        self.assertFalse(self.lock_file.exists())
        self.assertIsNone(self.job._LOCK_OWNER_TOKEN)

        self.assertTrue(self.job.acquire_lock(10))
        with patch.object(
            Path, "unlink", autospec=True, side_effect=PermissionError("still locked")
        ) as unlink_mock, patch.object(self.job.time, "sleep"):
            self.job.release_lock()

        self.assertTrue(self.lock_file.exists())
        self.assertIsNone(self.job._LOCK_OWNER_TOKEN)
        self.assertEqual(unlink_mock.call_count, 8)


if __name__ == "__main__":
    unittest.main()
