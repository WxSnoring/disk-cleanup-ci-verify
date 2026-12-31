"""Black-box checks for the review CLI. Only the test fixtures are changed."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "review.py"
spec = importlib.util.spec_from_file_location("disk_review", SCRIPT)
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="cleanup-review-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "project [样例]"
        self.cache = self.root / "cache"
        self.cache.mkdir(parents=True)
        self.file = self.cache / "a.bin"
        self.file.write_bytes(b"abcd")
        self.control = self.base / "review"
        self.control.mkdir()
        self.manifest = self.control / "manifest.json"
        self.before = self.control / "before.json"

    def cli(self, command, *args, out, reject=False):
        run = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT), command, str(self.root),
             *map(str, args), "--out", str(out)],
            cwd=self.base, capture_output=True, timeout=30,
            env=dict(os.environ, TMPDIR=str(self.base), TEMP=str(self.base), TMP=str(self.base)),
        )
        if reject:
            self.assertNotEqual(run.returncode, 0, run.stdout[:500])
            if command == "verify":
                self.assertFalse(out.exists(), "failed verification produced a usable batch")
            return run
        self.assertEqual(run.returncode, 0, run.stderr[:1000])
        return json.loads(out.read_bytes())

    def snapshot(self, *paths, flags=(), reject=False):
        plan = self.control / "plan.json"
        items = [{"id": f"A{i:02d}", "path": path, "reason": "known build cache"}
                 for i, path in enumerate(paths or ("cache",), 1)]
        plan.write_text(json.dumps({"items": items}), encoding="utf-8")
        return self.cli("snapshot", "--plan", plan, *flags, out=self.manifest, reject=reject)

    def verify(self, *ids, sha=None, reject=False):
        return self.cli("verify", "--manifest", self.manifest, "--sha256",
                        sha or digest(self.manifest), "--ids", *(ids or ("A01",)),
                        out=self.before, reject=reject)

    def test_full_manifest_hashes_and_explicit_subset(self):
        nested = self.cache / "编译 [1]"
        nested.mkdir()
        for i in range(20):
            (nested / f"{i}.bin").write_bytes(bytes([i]))
        other = self.root / "other"
        other.mkdir()
        (other / "preserve").write_bytes(b"private")
        originals = {f: f.read_bytes() for f in self.root.rglob("*") if f.is_file()}
        snap = self.snapshot("cache", "other", flags=("--hash-files",))
        self.assertEqual({i["id"] for i in snap["items"]}, {"A01", "A02"})
        entries = next(i["entries"] for i in snap["items"] if i["id"] == "A01")
        expected = {p.relative_to(self.root).as_posix(): p
                    for p in (self.cache, *self.cache.rglob("*"))}
        self.assertEqual(set(entries), set(expected))
        for name, path in expected.items():
            if path.is_file():
                self.assertEqual(entries[name]["sha256"], digest(path))
        approved = self.verify()
        self.assertEqual([(i["id"], i["path"]) for i in approved["items"]], [("A01", "cache")])
        self.assertEqual(approved["items"][0]["entries"], entries)
        self.assertEqual(originals, {f: f.read_bytes() for f in self.root.rglob("*") if f.is_file()})

    def test_traversal_overlap_and_truncation_fail_closed(self):
        for paths in [("../review",), ("cache", "cache/a.bin"), ("cache", "cache")]:
            with self.subTest(paths=paths):
                self.snapshot(*paths, reject=True)
        (self.cache / "second.bin").write_bytes(b"second")
        self.snapshot(flags=("--max-entries", "1"), reject=True)
        self.assertEqual(self.file.read_bytes(), b"abcd")

    def test_existing_output_is_preserved(self):
        self.manifest.write_bytes(b"existing report")
        self.snapshot(reject=True)
        self.assertEqual(self.manifest.read_bytes(), b"existing report")

    def test_refuse_reports_inside_candidate_tree(self):
        self.manifest = self.cache / "oops.json"
        self.snapshot(reject=True)
        self.assertFalse(self.manifest.exists())

    def test_plan_in_candidate_or_itself_is_not_a_candidate(self):
        self.control = self.cache
        for path in ("cache", "cache/plan.json"):
            with self.subTest(path=path):
                self.snapshot(path, flags=("--hash-files",), reject=True)
                self.assertFalse(self.manifest.exists())

    def test_all_control_files_may_live_in_project_sibling(self):
        self.control = self.root / "cache-evidence"
        self.control.mkdir()
        self.manifest = self.control / "manifest.json"
        self.before = self.control / "before.json"
        self.snapshot()
        self.verify()
        log = self.control / "actions.jsonl"
        log.write_bytes(b'{"id":"A01","path":"cache/a.bin","result":"skipped"}\n')
        report = self.cli("receipt", "--before", self.before, "--sha256", digest(self.before),
                          "--log", log, out=self.control / "receipt.json")
        self.assertEqual(report["counts"], {"unchanged": 1})

    def test_manifest_and_output_cannot_use_unselected_scope(self):
        other = self.root / "unselected"
        other.mkdir()
        self.snapshot("cache", "unselected")
        original = self.manifest
        self.manifest = other / "copy.json"
        self.manifest.write_bytes(original.read_bytes())
        self.verify("A01", reject=True)
        self.manifest = original
        self.before = other / "before.json"
        self.verify("A01", reject=True)
        args = SimpleNamespace(command="verify", root=self.root, manifest=original,
                               sha256=digest(original), ids=["A01"], out=self.control / "log.jsonl",
                               controls=[self.before])
        with self.assertRaises(ValueError):
            review.run(args)
        # No unselected content needs to be inspected to verify A01.
        other.rename(self.base / "unavailable")
        args.controls = [self.control / "before.json"]
        self.assertEqual([i["id"] for i in review.run(args)["items"]], ["A01"])

    def test_receipt_rejects_before_and_log_inside_target(self):
        self.snapshot()
        self.verify()
        wrong_before = self.cache / "before.json"
        wrong_before.write_bytes(self.before.read_bytes())
        out = self.control / "receipt.json"
        self.cli("receipt", "--before", wrong_before, "--sha256", digest(wrong_before),
                 out=out, reject=True)
        log = self.cache / "actions.jsonl"
        log.write_bytes(b'{"id":"A01","path":"cache/a.bin","result":"skipped"}\n')
        self.cli("receipt", "--before", self.before, "--sha256", digest(self.before),
                 "--log", log, out=out, reject=True)
        self.assertFalse(out.exists())

    def test_receipt_protects_unselected_candidates_without_reading_them(self):
        other = self.root / "other"
        other.mkdir()
        (other / "private").write_bytes(b"leave this file alone")
        self.snapshot("cache", "other")
        approved = self.verify("A01")
        self.assertNotIn("private", json.dumps(approved))
        args = ("--before", self.before, "--sha256", digest(self.before))
        wrong = other / "receipt.json"
        self.cli("receipt", *args, out=wrong, reject=True)
        self.assertFalse(wrong.exists())
        log = other / "log.jsonl"
        log.write_bytes(b'{"id":"A01","path":"cache/a.bin","result":"skipped"}\n')
        out = self.control / "receipt.json"
        self.cli("receipt", *args, "--log", log, out=out, reject=True)
        self.assertFalse(out.exists())
        other.rename(self.base / "unavailable")
        self.assertEqual(self.cli("receipt", *args, out=out)["log_kind"], "none")

    def test_partial_and_unbound_logs_cannot_be_presented_as_executor_logs(self):
        (self.cache / "second.bin").write_bytes(b"second")
        self.snapshot()
        self.verify()
        before_hash = digest(self.before)
        log = self.control / "partial.jsonl"
        out = self.control / "receipt.json"
        args = ("--before", self.before, "--sha256", before_hash, "--log", log)
        row = {"id": "A01", "path": "cache/a.bin", "result": "skipped"}
        for data in (b"", json.dumps(row).encode(),
                     json.dumps(dict(row, before_sha256=before_hash)).encode()):
            log.write_bytes(data)
            self.cli("receipt", *args, "--log-sha256", digest(log), out=out, reject=True)
            self.assertFalse(out.exists())

    def test_executor_log_requires_two_matching_digests(self):
        self.snapshot()
        self.verify()
        before_hash = digest(self.before)
        args = ("--before", self.before, "--sha256", before_hash)
        out = self.control / "receipt.json"
        log = self.control / "executor.jsonl"
        row = {"id": "A01", "path": "cache/a.bin", "result": "skipped",
               "before_sha256": "0" * 64}
        log.write_text(json.dumps(row) + "\n", encoding="utf-8")
        self.cli("receipt", *args, "--log-sha256", digest(log), out=out, reject=True)
        self.cli("receipt", *args, "--log", log, "--log-sha256", digest(log),
                 out=out, reject=True)
        row["before_sha256"] = before_hash
        log.write_text(json.dumps(row) + "\n", encoding="utf-8")
        self.cli("receipt", *args, "--log", log, out=out, reject=True)
        self.cli("receipt", *args, "--log", log, "--log-sha256", "f" * 64,
                 out=out, reject=True)
        r = self.cli("receipt", *args, "--log", log, "--log-sha256", digest(log), out=out)
        self.assertEqual(r["log_sha256"], digest(log))
        self.assertEqual(r["observations"][0]["reported"], "skipped")

    def test_control_aliases_and_nested_mount_are_rejected(self):
        mount = self.root / "mounted-evidence"
        mount.mkdir()
        control = mount / "log"
        mounts = {str(mount): b"ext4"}
        plan = [{"id": "A01", "path": "cache", "reason": "known cache"}]
        with self.assertRaises(ValueError):
            review.ensure_controls_outside(self.root, plan, [control], mounts)
        with self.assertRaises(ValueError):
            review.ensure_controls_outside(self.root, plan, [control, control], {})

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux native names")
    def test_linux_case_sensitive_and_reserved_names(self):
        for name in ("Cache", "con"):
            folder = self.root / name
            folder.mkdir()
            (folder / "data").write_bytes(b"x")
        self.snapshot("cache", "Cache", "con")
        self.assertEqual(len(self.verify("A01", "A02", "A03")["items"]), 3)

    @unittest.skipUnless(os.name == "nt", "Windows native names")
    def test_windows_root_casing_and_reserved_names(self):
        review.validate([{"id": "A", "path": "safe", "reason": "sample"}])
        for rel in ("con", "NUL.txt", "aux/data", "cache:stream", "cache."):
            with self.subTest(path=rel), self.assertRaises(ValueError):
                review.validate([{"id": "A", "path": rel, "reason": "sample"}])
        self.snapshot()
        alternate = self.root.with_name(self.root.name.swapcase())
        if not alternate.exists():
            self.skipTest("Case-sensitive Windows directory")
        self.root = alternate
        self.assertEqual(self.verify()["root"], str(alternate))

    def test_live_link_barrier_blocks_verification(self):
        outside = self.base / "personal"
        outside.mkdir()
        sentinel = outside / "only-copy"
        sentinel.write_bytes(b"keep")
        link = self.cache / "redirect"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
            self.addCleanup(os.rmdir, link)
        else:
            link.symlink_to(outside, target_is_directory=True)
        snap = self.snapshot(flags=("--hash-files",))
        self.assertEqual(snap["items"][0]["blocked"], ["cache/redirect"])
        self.assertNotIn("only-copy", json.dumps(snap))
        self.verify(reject=True)
        self.assertEqual(sentinel.read_bytes(), b"keep")

    def test_live_hardlink_is_never_hashed_or_approved(self):
        os.link(self.file, self.base / "shared")
        snap = self.snapshot(flags=("--hash-files",))
        row = snap["items"][0]["entries"]["cache/a.bin"]
        self.assertEqual(row["reason"], "hardlink")
        self.assertNotIn("sha256", row)
        self.verify(reject=True)

    def test_manifest_is_bound_to_the_original_root(self):
        self.snapshot()
        self.root = self.base / "unrelated"
        self.root.mkdir()
        self.verify(reject=True)

    def test_receipt_never_recreates_missing_file_as_report(self):
        self.snapshot("cache/a.bin")
        self.verify()
        self.file.rename(self.base / "saved")
        self.cli("receipt", "--before", self.before, "--sha256", digest(self.before),
                 out=self.file, reject=True)
        self.assertFalse(self.file.exists())

    def test_receipt_rejects_directory_replaced_by_file(self):
        self.snapshot()
        self.verify()
        self.cache.rename(self.base / "saved")
        self.cache.write_bytes(b"new personal file")
        out = self.control / "receipt.json"
        self.cli("receipt", "--before", self.before, "--sha256", digest(self.before),
                 out=out, reject=True)
        self.assertFalse(out.exists())
        self.assertEqual(self.cache.read_bytes(), b"new personal file")

    def assert_directory_refuses_receipt(self, directory, log, *extra_files):
        out = self.control / "receipt.json"
        originals = {p: p.read_bytes() for p in
                     (self.manifest, self.before, log, self.file, *extra_files)}
        run = self.cli("receipt", "--before", self.before, "--sha256", digest(self.before),
                       "--log", log, out=out, reject=True)
        self.assertEqual(run.returncode, 2, run.stderr[:1000])
        self.assertIn(b"Receipt not generated", run.stderr)
        self.assertIn(b"New or replaced directory, cannot inspect", run.stderr)
        self.assertIn(bytes(directory.relative_to(self.root)), run.stderr)
        self.assertFalse(out.exists())
        self.assertTrue(directory.is_dir())
        for path, original in originals.items():
            self.assertEqual(path.read_bytes(), original, str(path))

    def test_T07_new_directory_refuses_receipt(self):
        self.snapshot(flags=("--hash-files",))
        self.verify()
        log = self.control / "actions.jsonl"
        log.write_bytes(b'{"id":"A01","path":"cache/a.bin","result":"skipped"}\n')
        added = self.cache / "new-folder"
        added.mkdir()
        with self.subTest(contents="empty"):
            self.assert_directory_refuses_receipt(added, log)
        with self.subTest(contents="nonempty"):
            sample = added / "private.bin"
            sample.write_bytes(b"not reviewed")
            self.assert_directory_refuses_receipt(added, log, sample)

    def test_T08_replaced_directory_refuses_receipt(self):
        folder = self.cache / "existing"
        folder.mkdir()
        self.snapshot(flags=("--hash-files",))
        approved = self.verify()
        old_id = approved["items"][0]["entries"]["cache/existing"]["identity"]
        log = self.control / "actions.jsonl"
        log.write_bytes(b'{"id":"A01","path":"cache/a.bin","result":"skipped"}\n')
        # Keep the original alive so the filesystem cannot reuse its ID.
        saved = folder.rename(self.base / "saved")
        folder.mkdir()
        self.assertNotEqual(review.identity(folder.stat()), old_id)
        self.assert_directory_refuses_receipt(folder, log)
        self.assertEqual(review.identity(saved.stat()), old_id)

    def test_inventory_is_not_an_approval_plan(self):
        data = self.cli("snapshot", "--inventory", out=self.manifest)
        self.verify(data["items"][0]["id"], reject=True)

    def test_unlisted_id_and_modified_manifest_are_rejected(self):
        self.snapshot()
        self.verify("A01", "A99", reject=True)
        pinned = digest(self.manifest)
        with self.manifest.open("ab") as out:
            out.write(b"\n")  # Valid JSON, different file digest.
        self.verify(sha=pinned, reject=True)

    def test_same_size_and_mtime_do_not_hide_content_changes(self):
        self.snapshot(flags=("--hash-files",))
        info = self.file.stat()
        self.file.write_bytes(b"wxyz")
        os.utime(self.file, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.verify(reject=True)
        self.assertEqual(self.file.read_bytes(), b"wxyz")

    def test_replacement_with_identical_content_has_different_identity(self):
        self.snapshot()
        info = self.file.stat()
        replacement = self.base / "replacement"
        replacement.write_bytes(self.file.read_bytes())
        os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
        replacement.replace(self.file)
        self.verify(reject=True)

    def test_new_file_is_not_implicitly_approved(self):
        self.snapshot()
        added = self.cache / "new.bin"
        added.write_bytes(b"not reviewed")
        self.verify(reject=True)
        self.assertEqual(added.read_bytes(), b"not reviewed")

    def test_receipt_distinguishes_observations_from_the_action_log(self):
        changed = self.cache / "change.bin"
        changed.write_bytes(b"before")
        (self.cache / "keep.bin").write_bytes(b"same")
        self.snapshot()
        self.verify()
        # Simulate disappearance without deleting data or claiming a cleanup.
        self.file.rename(self.base / "saved.bin")
        changed.write_bytes(b"after")
        (self.cache / "new.bin").write_bytes(b"new")
        args = ("--before", self.before, "--sha256", digest(self.before))
        r = self.cli("receipt", *args, out=self.control / "observed.json")
        for status in ("missing", "added", "changed", "unchanged"):
            self.assertEqual(r["counts"].get(status), 1, status)
        self.assertIsInstance(r["free_delta_bytes"], int)
        self.assertEqual(r["logged_removed_and_missing"], 0)
        self.assertEqual(r["logged_missing_logical_bytes"], 0)
        log = self.control / "actions.jsonl"
        log.write_text('{"id":"A01","path":"cache/a.bin","result":"removed"}\n', encoding="utf-8")
        logged = self.cli("receipt", *args, "--log", log, out=self.control / "logged.json")
        self.assertEqual(logged["counts"]["missing"], 1)
        self.assertEqual(logged["logged_removed_and_missing"], 1)
        self.assertEqual(logged["logged_missing_logical_bytes"], 4)
        log.write_text('{"id":"A01","path":"cache/new.bin","result":"removed"}\n', encoding="utf-8")
        self.cli("receipt", *args, "--log", log, out=self.control / "invalid.json", reject=True)
        self.assertEqual((self.base / "saved.bin").read_bytes(), b"abcd")


if __name__ == "__main__":
    unittest.main()
