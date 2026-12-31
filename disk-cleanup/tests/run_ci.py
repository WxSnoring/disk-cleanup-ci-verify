"""Enforce native checks and the approved cleanup path, including skipped tests."""
from pathlib import Path
import sys
import unittest


class NativeResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = set()

    def addSuccess(self, test):
        self.passed.add(test.id())
        super().addSuccess(test)


def main():
    native = {
        "win32": {"test_junction"},
        "linux": {"test_symbolic_directory_loop", "test_linux_proc_mount_rejected"},
        "darwin": {"test_macos_temp_volume", "test_symbolic_directory_loop"},
    }[sys.platform]
    native.add("test_hardlinks_count_once_but_copies_stay_separate")
    required = {"test_space_audit.AuditTests." + name for name in native}
    required.update({
        "test_review.ReviewTests.test_live_link_barrier_blocks_verification",
        "test_review.ReviewTests.test_live_hardlink_is_never_hashed_or_approved",
        "test_execute.ExecutionTests.test_approved_pipeline",
        "test_execute.ExecutionTests.test_thousand_files_and_an_unselected_sibling",
        "test_execute.ExecutionTests.test_T01_dry_run_one_read",
        "test_execute.ExecutionTests.test_T02_apply_two_reads",
        "test_execute.ExecutionTests.test_T03_full_pipeline_five_reads",
        "test_execute.ExecutionTests.test_T04_unselected_content_never_read",
        "test_execute.ExecutionTests.test_T05_last_digest_mismatch_stops_batch",
        "test_execute.ExecutionTests.test_T06_change_after_preflight_blocks_removal",
        "test_review.ReviewTests.test_T07_new_directory_refuses_receipt",
        "test_review.ReviewTests.test_T08_replaced_directory_refuses_receipt",
        "test_managed.ManagedTests.test_isolated_pip_package",
    })
    if sys.platform == "linux":
        required.add("test_review.ReviewTests.test_linux_case_sensitive_and_reserved_names")
    suite = unittest.defaultTestLoader.discover(str(Path(__file__).resolve().parent))
    result = unittest.TextTestRunner(verbosity=2, resultclass=NativeResult).run(suite)
    missing = required - result.passed
    if missing:
        print("Required checks did not pass:", *sorted(missing), file=sys.stderr)
    return int(bool(missing) or not result.wasSuccessful())


if __name__ == "__main__":
    raise SystemExit(main())
