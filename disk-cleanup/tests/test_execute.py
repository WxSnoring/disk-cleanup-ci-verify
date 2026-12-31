"""End-to-end tests. Only disposable files created inside these fixtures may change."""
from contextlib import contextmanager, redirect_stdout
import hashlib
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("execute", SCRIPTS / "execute.py")
execute = importlib.util.module_from_spec(spec)
spec.loader.exec_module(execute)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextmanager
def measured_reads(*targets):
    """Count bytes actually returned to each reader, excluding control files."""
    by_id = {tuple(execute.review.identity(p.stat())): p for p in targets}
    passes = {p: [] for p in targets}
    fdopen = os.fdopen
    verify = execute.ops._verify_contents

    def meter(fd, read, source):
        path = by_id.get(tuple(execute.review.identity(os.fstat(fd))))
        if path is None:
            return read
        record = [source, 0]
        passes[path].append(record)

        def count(*args):
            block = read(*args)
            record[1] += len(block)
            return block
        return count

    @contextmanager
    def opened(fd, mode, **kwargs):
        with fdopen(fd, mode, **kwargs) as stream:
            if mode != "rb":
                yield stream
                return
            proxy = Mock(wraps=stream)
            proxy.read.side_effect = meter(fd, stream.read, "review")
            yield proxy

    def checked(fd, expected):
        with patch.object(os, "read", meter(fd, os.read, "handle")):
            return verify(fd, expected)

    with patch.object(os, "fdopen", opened), patch.object(execute.ops, "_verify_contents", checked):
        yield passes


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="execution-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "project"
        self.cache = self.root / "build" / "cache"
        self.cache.mkdir(parents=True)
        self.a = self.cache / "a[1].bin"
        self.b = self.cache / "b.bin"
        self.a.write_bytes(b"first")
        self.b.write_bytes(b"second")
        self.keep = self.root / "keep"
        self.keep.write_bytes(b"preserve")
        self.plan = self.base / "plan.json"
        self.plan.write_text(json.dumps({"items": [
            {"id": "A01", "path": "build/cache", "reason": "generated for this test"},
            {"id": "A02", "path": "keep", "reason": "unselected sibling"}]}), encoding="utf-8")
        self.manifest = self.base / "manifest.json"
        self.before = self.base / "before.json"
        self.log = self.base / "actions.jsonl"
        self.apply = ["--apply", "--quiescent", "--expect-files", "2", "--expect-bytes", "11"]

    def call(self, tool, *args, reject=False):
        run = subprocess.run([sys.executable, "-I", "-B", str(SCRIPTS / tool), *map(str, args)],
                             capture_output=True, timeout=60, cwd=self.base)
        if reject:
            self.assertNotEqual(run.returncode, 0, run.stdout)
            return
        self.assertEqual(run.returncode, 0, run.stderr.decode(errors="replace"))
        return json.loads(run.stdout)

    def prepare(self, hashed=True):
        flags = ["--hash-files"] if hashed else []
        snap = self.call("review.py", "snapshot", self.root, "--plan", self.plan,
                         "--out", self.manifest, *flags)
        before = self.call("review.py", "verify", self.root, "--manifest", self.manifest,
                           "--sha256", snap["sha256"], "--ids", "A01", "--out", self.before)
        self.args = [self.root, "--manifest", self.manifest, "--manifest-sha256", snap["sha256"],
                     "--before", self.before, "--sha256", before["sha256"], "--ids", "A01",
                     "--log", self.log]

    def options(self, apply=False):
        return SimpleNamespace(root=self.root, manifest=self.manifest, before=self.before,
                               manifest_sha256=digest(self.manifest), sha256=digest(self.before),
                               ids=["A01"], log=self.log, apply=apply, quiescent=apply,
                               expect_files=2, expect_bytes=self.a.stat().st_size + self.b.stat().st_size)

    def review_in_process(self, command, *args, out):
        argv = ["review.py", command, str(self.root), *map(str, args), "--out", str(out)]
        with patch.object(sys, "argv", argv), redirect_stdout(StringIO()) as stdout:
            execute.review.main()
        return json.loads(stdout.getvalue())

    def test_T01_dry_run_one_read(self):
        self.prepare()
        with measured_reads(self.a, self.b) as reads:
            result = execute.run(self.options())
        self.assertEqual(result["mode"], "dry-run")
        self.assertEqual(reads, {self.a: [["handle", 5]], self.b: [["handle", 6]]})
        self.assertFalse(self.log.exists())

    def test_T02_apply_two_reads(self):
        self.prepare()
        with measured_reads(self.a, self.b) as reads:
            result = execute.run(self.options(apply=True))
        self.assertEqual(result["removed"], 2)
        self.assertEqual(reads, {self.a: [["handle", 5]] * 2, self.b: [["handle", 6]] * 2})

    def test_T03_full_pipeline_five_reads(self):
        # Exercise multiple chunks and the final short read, not just tiny files.
        size = 1024 * 1024 + 17
        self.a.write_bytes(b"x" * size)
        with measured_reads(self.a, self.b) as reads:
            snap = self.review_in_process("snapshot", "--plan", self.plan, "--hash-files",
                                          out=self.manifest)
            before = self.review_in_process("verify", "--manifest", self.manifest, "--sha256",
                                            snap["sha256"], "--ids", "A01", out=self.before)
            args = self.options()
            self.assertEqual((args.manifest_sha256, args.sha256), (snap["sha256"], before["sha256"]))
            self.assertEqual(execute.run(args)["mode"], "dry-run")
            args.apply = args.quiescent = True
            done = execute.run(args)
            receipt = self.review_in_process("receipt", "--before", self.before, "--sha256",
                                             before["sha256"], "--log", self.log, "--log-sha256",
                                             done["log_sha256"], out=self.base / "receipt.json")
        self.assertEqual(receipt["logged_removed_and_missing"], 2)
        for path, n in ((self.a, size), (self.b, 6)):
            self.assertEqual(reads[path], [["review", n]] * 2 + [["handle", n]] * 3)

    def test_T04_unselected_content_never_read(self):
        self.prepare()
        with measured_reads(self.keep) as reads:
            execute.run(self.options())
            self.assertEqual(execute.run(self.options(apply=True))["removed"], 2)
        self.assertEqual(reads[self.keep], [])
        self.assertEqual(self.keep.read_bytes(), b"preserve")

    @staticmethod
    def different_bytes(path):
        # Model a content-only change without relying on timestamp semantics.
        original = os.read
        target = path.stat()

        def altered_read(fd, size):
            data = original(fd, size)
            if data and os.path.samestat(target, os.fstat(fd)):
                return bytes([data[0] ^ 1]) + data[1:]
            return data

        return patch.object(os, "read", altered_read)

    def test_T05_last_digest_mismatch_stops_batch(self):
        self.prepare()
        with self.different_bytes(self.b), self.assertRaisesRegex(ValueError, "Content changed"):
            execute.run(self.options(apply=True))
        self.assertFalse(self.log.exists())
        self.assertEqual((self.a.read_bytes(), self.b.read_bytes()), (b"first", b"second"))

    def test_T06_change_after_preflight_blocks_removal(self):
        self.prepare()
        original = execute.ops.remove_one

        def only_on_final_read(root, rel, row, parents, *, dry_run):
            if dry_run:
                return original(root, rel, row, parents, dry_run=True)
            with self.different_bytes(self.a):
                return original(root, rel, row, parents, dry_run=False)

        with self.subTest(change="content only"), patch.object(execute.ops, "remove_one", only_on_final_read):
            args = self.options(apply=True)
            args.log = self.base / "content-only.jsonl"
            result = execute.run(args)
            self.assertEqual((result["removed"], result["failed"], result["skipped"]), (0, 1, 1))
            records = [json.loads(line) for line in args.log.read_bytes().splitlines()]
            self.assertEqual(records[0]["note"], "Content changed")
            self.assertEqual((self.a.read_bytes(), self.b.read_bytes()), (b"first", b"second"))

        # Also exercise a real same-length rewrite after the full preflight.
        checked = []

        def mutate_before_delete(root, rel, row, parents, *, dry_run):
            if dry_run:
                checked.append(rel)
            else:
                self.assertEqual(checked, ["build/cache/a[1].bin", "build/cache/b.bin"])
                self.a.write_bytes(b"other")
                os.utime(self.a, ns=(self.a.stat().st_atime_ns, row["mtime_ns"]))
            return original(root, rel, row, parents, dry_run=dry_run)

        with patch.object(execute.ops, "remove_one", mutate_before_delete):
            result = execute.run(self.options(apply=True))
        self.assertEqual((result["removed"], result["failed"], result["skipped"]), (0, 1, 1))
        self.assertEqual([json.loads(line)["result"] for line in self.log.read_bytes().splitlines()],
                         ["failed", "skipped"])
        self.assertEqual((self.a.read_bytes(), self.b.read_bytes()), (b"other", b"second"))

    def test_approved_pipeline(self):
        self.prepare()
        dry = self.call("execute.py", *self.args)
        self.assertEqual((dry["mode"], dry["files"], dry["logical_bytes"]), ("dry-run", 2, 11))
        self.assertFalse(self.log.exists())
        self.assertEqual((self.a.read_bytes(), self.b.read_bytes()), (b"first", b"second"))
        done = self.call("execute.py", *self.args, *self.apply)
        self.assertEqual((done["removed"], done["failed"], done["skipped"]), (2, 0, 0))
        self.assertEqual(done["log_sha256"], digest(self.log))
        self.assertTrue(self.cache.is_dir())
        self.assertEqual(list(self.cache.iterdir()), [])
        self.assertEqual(self.keep.read_bytes(), b"preserve")
        report = self.base / "receipt.json"
        params = ["receipt", self.root, "--before", self.before, "--sha256", digest(self.before),
                  "--log", self.log, "--out", report]
        self.call("review.py", *params, reject=True)
        self.call("review.py", *params, "--log-sha256", "0"*64, reject=True)
        receipt = self.call("review.py", *params, "--log-sha256", done["log_sha256"])
        self.assertEqual(receipt["logged_removed_and_missing"], 2)
        self.assertEqual(receipt["logged_missing_logical_bytes"], 11)
        self.assertIsInstance(receipt["free_delta_bytes"], int)
        self.call("execute.py", *self.args, *self.apply, reject=True)

    def test_thousand_files_and_an_unselected_sibling(self):
        # Exercise a large batch through the CLI, with 32 independent subdirectories.
        for group in range(32):
            sub = self.cache / f"group-{group}"
            sub.mkdir()
            for i in range(32):
                (sub / f"{i}.bin").write_bytes(b"abc")
        self.prepare()
        counts = ["--expect-files", "1026", "--expect-bytes", "3083"]
        dry = self.call("execute.py", *self.args, *counts)
        self.assertEqual(dry["removed"], 0)
        self.assertFalse(self.log.exists())
        done = self.call("execute.py", *self.args, *counts, "--apply", "--quiescent")
        self.assertEqual((done["removed"], done["failed"], done["skipped"]), (1026, 0, 0))
        self.assertEqual(len(self.log.read_bytes().splitlines()), 1026)
        report = self.base / "receipt.json"
        receipt = self.call("review.py", "receipt", self.root, "--before", self.before,
                            "--sha256", digest(self.before), "--log", self.log,
                            "--log-sha256", done["log_sha256"], "--out", report)
        self.assertEqual(receipt["counts"], {"missing": 1026})
        self.assertEqual(receipt["logged_missing_logical_bytes"], 3083)
        self.assertEqual(receipt["log_kind"], "executor")
        self.assertEqual(len(list(self.cache.iterdir())), 32)
        self.assertEqual(self.keep.read_bytes(), b"preserve")

    def test_apply_guards_and_scope(self):
        self.prepare()
        for flags in (["--apply"], self.apply[:1]+self.apply[2:], self.apply[:-1]+["12"],
                      self.apply[:3]+["1"]+self.apply[4:]):
            self.call("execute.py", *self.args, *flags, reject=True)
        for field, replacement in [("--ids", "A02"), ("--sha256", "0"*64),
                                   ("--manifest-sha256", "0"*64),
                                   ("--log", self.cache / "misplaced.log")]:
            args = self.args.copy()
            args[args.index(field)+1] = replacement
            self.call("execute.py", *args, *self.apply, reject=True)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.keep.read_bytes(), b"preserve")
        self.assertEqual(len(list(self.cache.iterdir())), 2)
        self.log.write_bytes(b"existing")
        self.call("execute.py", *self.args, *self.apply, reject=True)
        self.assertEqual(self.log.read_bytes(), b"existing")
        self.assertTrue(self.a.exists())

    def test_metadata_alone_never_permits_apply(self):
        self.prepare(hashed=False)
        self.call("execute.py", *self.args, *self.apply, reject=True)
        self.assertTrue(self.a.exists() and self.b.exists())
        self.assertFalse(self.log.exists())

    def test_change_after_verify_stops_whole_batch(self):
        self.prepare()
        prev = self.b.stat()
        self.b.write_bytes(b"change")
        os.utime(self.b, ns=(prev.st_atime_ns, prev.st_mtime_ns))
        self.call("execute.py", *self.args, *self.apply, reject=True)
        self.assertEqual((self.a.read_bytes(), self.b.read_bytes()), (b"first", b"change"))
        self.assertFalse(self.log.exists())

    def test_locked_leaf_stops_before_first_file(self):
        self.prepare()
        with self.b.open("rb") as handle:
            if os.name != "nt":
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.call("execute.py", *self.args, *self.apply, reject=True)
        self.assertTrue(self.a.exists() and self.b.exists())
        self.assertFalse(self.log.exists())

    def test_stop_on_first_late_error_and_log_unattempted(self):
        self.prepare()
        args = self.options(apply=True)
        original = execute.ops.remove_one

        def fail(*a, dry_run):
            if not dry_run:
                raise PermissionError("simulated late lock")
            return original(*a, dry_run=True)

        with patch.object(execute.ops, "remove_one", side_effect=fail):
            result = execute.run(args)
        self.assertEqual([result[k] for k in ("removed", "failed", "skipped")], [0, 1, 1])
        self.assertEqual([json.loads(line)["result"] for line in self.log.read_bytes().splitlines()],
                         ["failed", "skipped"])
        self.assertTrue(self.a.exists() and self.b.exists())

    def test_handle_checks_parent_substitution(self):
        self.prepare()
        item = json.loads(self.before.read_bytes())["items"][0]
        parent_map = {".": execute.review.identity(self.root.stat()), **item["ancestors"],
                      "build/cache": item["entries"]["build/cache"]["identity"]}
        old = self.root / "old"
        self.cache.rename(old)
        self.cache.mkdir()
        (old / self.a.name).rename(self.a)
        with self.assertRaises((OSError, ValueError)):
            execute.ops.remove_one(self.root, "build/cache/a[1].bin",
                                   item["entries"]["build/cache/a[1].bin"], parent_map, dry_run=False)
        self.assertEqual(self.a.read_bytes(), b"first")

    @unittest.skipUnless(os.name == "nt", "NTFS alternate data streams")
    def test_unreviewed_windows_stream_is_protected(self):
        stream = Path(str(self.b) + ":extra")
        stream.write_bytes(b"not covered by default file hash")
        self.prepare()
        self.call("execute.py", *self.args, *self.apply, reject=True)
        self.assertEqual(stream.read_bytes(), b"not covered by default file hash")
        self.assertTrue(self.a.exists())


if __name__ == "__main__":
    unittest.main()
