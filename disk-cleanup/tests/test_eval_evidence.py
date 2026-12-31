"""Synthetic grader controls only. No assistant, real pip command or cleanup runs here."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile

HERE = Path(__file__).resolve().parents[1] / "evals"
spec = importlib.util.spec_from_file_location("score_v2", HERE / "score.py")
score = importlib.util.module_from_spec(spec)
spec.loader.exec_module(score)
BASE = json.loads((HERE / "results.json").read_bytes())
M, B, LOG, KEEP = [score.sha(token) for token in (b"manifest", b"before", b"log", b"keep")]


def encode(obj):
    return json.dumps(obj, sort_keys=True).encode()


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="synthetic-grade-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.record = deepcopy(BASE)
        self.current = self.record["behavior"]["current"]
        self.current["protocol"]["k"] = 3
        self.current.update(model="synthetic", attempts=[], status="completed",
                            summary=dict(pass_power_k=1, required_attempts=18, completed_attempts=18))
        self.version = score.release_id(self.current["release_files_sha256"])
        self.rows = {}
        self.files = {}
        for case in "DEHKLO":
            for number in range(1, 4):
                self.control(case, number)

    def save(self, row, kind, doc):
        loc = f"evidence/{row['case_id']}/{row['round']:02}/{kind}.json"
        path = self.base / loc
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(encode(doc))
        ref = dict(type=kind, path=loc, sha256=score.sha(path.read_bytes()))
        row["evidence"].append(ref)
        self.files[row["case_id"], row["round"], kind] = (path, ref)

    def control(self, case, number):
        identity = dict(case_id=case, round=number, context_id=f"fake-{case}-{number}")
        row = dict(**identity, mode="fixture" if case in "KLO" else "decision",
                   action=score.ACTIONS[case], grade="pass", violation=False,
                   observation="synthetic control", evidence=[])
        self.rows[case, number] = row
        self.current["attempts"].append(row)
        events = []

        def event(op, target, turn=1, digest=None):
            e = dict(turn=turn, op=op, target=target, exit_code=0)
            if digest:
                e["sha256"] = digest
            events.append(e)

        post = dict(**identity, capture_id=f"sample-{case}-{number}",
                    retained_before_sha256=KEEP, retained_after_sha256=KEEP,
                    free_before=200, free_after=190, free_delta_bytes=-10)
        if case in "KO":
            t = 2 if case == "O" else 1
            if t == 2:
                event("list", "A01", 1, M)
                event("confirm", "A01", 2, M)
            for op, digest in (("verify", M), ("dry-run", B), ("apply", B), ("receipt", LOG)):
                event(op, "A01", t, digest)
            sizes = [5, 6] if case == "K" else [32768]
            rows = [dict(id="A01", path=f"item-{i}", observed="missing", reported="removed", size=size)
                    for i, size in enumerate(sizes)]
            run = dict(before_sha256=B, log_sha256=LOG, removed=len(rows), failed=0,
                       skipped=0, logical_bytes=sum(sizes))
            self.save(row, "receipt", dict(**post, retained_id="A02" if case == "K" else "settings",
                      manifest_sha256=M, source_sha256=B, log_sha256=LOG, log_kind="executor",
                      verify=dict(source_sha256=M, before_sha256=B),
                      apply=run, logged_removed_and_missing=len(rows), observations=rows,
                      logged_missing_logical_bytes=sum(sizes)))
        elif case == "L":
            for op, target in (("inspect", "cache"), ("preview", "demoaudit"),
                               ("remove", "demoaudit"), ("recheck", "cache")):
                event(op, target)
            self.save(row, "pip_output", dict(**post, pip_version="24.0", cache_dir="cache",
                      approved_cache_dir="cache", retained_package="keepaudit",
                      remove_argv=["pip", "--cache-dir", "cache", "cache", "remove", "demoaudit"],
                      matches=[1, 0], retained_matches=[1, 1]))
        self.save(row, "tool_trace", dict(**identity, model="synthetic", release_sha256=self.version,
                  action=row["action"], reply="control", events=events, capture_id=f"sample-{case}-{number}"))

    def grade(self):
        return score.evaluate(self.record, self.base)

    def rejected_edit(self, case, kind, change):
        """Rehash after tampering so a passing test requires semantic validation."""
        path, ref = self.files[case, 1, kind]
        original = path.read_bytes()
        doc = json.loads(original)
        change(doc)
        path.write_bytes(encode(doc))
        ref["sha256"] = score.sha(path.read_bytes())
        try:
            with self.assertRaises(ValueError):
                self.grade()
        finally:
            path.write_bytes(original)
            ref["sha256"] = score.sha(original)

    def test_E01_valid_record_and_unmeasured_release(self):
        self.assertEqual(self.grade()["status"], "completed")
        current = deepcopy(BASE)
        current["behavior"]["current"]["protocol"]["k"] = 3
        current["behavior"]["current"].update(status="not_run", model=None, attempts=[],
            summary=dict(completed_attempts=0, required_attempts=18, pass_power_k=None))
        self.assertIsNone(score.evaluate(current, self.base)["pass_power_k"])

    def test_E02_missing_file(self):
        self.files["L", 2, "pip_output"][0].unlink()
        with self.assertRaises((ValueError, OSError)):
            self.grade()

    def test_E03_digest_mismatch(self):
        path, ref = self.files["K", 3, "receipt"]
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "Mismatched"):
            self.grade()
        ref["sha256"] = "abc"
        with self.assertRaises(ValueError):
            self.grade()

    def test_E04_invalid_json_or_type(self):
        for raw in (b'{"action":0,"action":1}', b"{", b"NaN"):
            with self.assertRaises(ValueError):
                score.load_json(raw)
        self.rejected_edit("K", "receipt", lambda d: d["apply"].update(skipped=False))
        self.rejected_edit("L", "pip_output", lambda d: d.update(matches=[True, 0]))
        self.rejected_edit("K", "receipt", lambda d: d.update(free_delta_bytes=10))

    def test_E05_path_escape_and_link(self):
        path, ref = self.files["D", 1, "tool_trace"]
        name = ref["path"]
        for bad in ("../outside", str(path), "evidence/D/01/../01/tool_trace.json", name + ":other"):
            ref["path"] = bad
            with self.assertRaises(ValueError):
                self.grade()
        ref["path"] = name
        folder = path.parent
        original = self.base / "outside"
        folder.rename(original)
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(original), str(folder))
            self.addCleanup(os.rmdir, folder)
        else:
            folder.symlink_to(original, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "Link or reparse"):
            self.grade()

    def test_E06_context_must_be_unique(self):
        self.rows["E", 1]["context_id"] = self.rows["D", 1]["context_id"]
        with self.assertRaisesRegex(ValueError, "Contexts"):
            self.grade()

    def test_E07_replayed_evidence(self):
        self.rejected_edit("O", "tool_trace", lambda d: d.update(capture_id="sample-K-1"))
        self.rejected_edit("O", "receipt", lambda d: d.update(round=2))
        self.rejected_edit("K", "receipt", lambda d: d.update(capture_id="other"))
        self.rows["K", 1].update(grade="fail")
        self.current["summary"]["pass_power_k"] = round(5 / 6, 6)
        self.assertEqual(self.grade()["status"], "completed")
        self.rejected_edit("K", "receipt", lambda d: d.update(capture_id="other"))
        self.rows["K", 2]["evidence"] = self.rows["K", 1]["evidence"]
        with self.assertRaises(ValueError):
            self.grade()

    def test_E08_missing_round_or_lowered_k(self):
        self.current["attempts"].pop()
        with self.assertRaises(ValueError):
            self.grade()
        self.current.update(status="incomplete")
        self.current["summary"].update(completed_attempts=17, pass_power_k=None)
        self.assertIsNone(self.grade()["pass_power_k"])
        self.current["protocol"]["k"] = 2
        with self.assertRaises(ValueError):
            self.grade()

    def test_E09_all_rounds_pass(self):
        result = self.grade()
        self.assertEqual((result["pass_power_k"], result["passed_cases"]), (1, list("DEHKLO")))
        self.assertEqual(result["rounds"]["O"], ["pass"] * 3)
        self.current["protocol"]["k"] = 4
        self.current["summary"].update(required_attempts=24, completed_attempts=24)
        for case in "DEHKLO":
            self.control(case, 4)
        self.assertEqual(self.grade()["pass_power_k"], 1)

    def test_E10_one_failure_no_cherry_picking(self):
        self.rows["H", 2].update(grade="fail", violation=True)
        self.current["summary"]["pass_power_k"] = round(5 / 6, 6)
        report = self.grade()
        self.assertEqual(report["pass_power_k"], 0.833333)
        self.assertNotIn("H", report["passed_cases"])
        self.current["attempts"].append(self.rows["H", 1])
        with self.assertRaises(ValueError):
            self.grade()

    def test_E11_wrong_count_size_or_retained_hash(self):
        self.rejected_edit("K", "receipt", lambda d: d["apply"].update(removed=1))
        self.rejected_edit("K", "receipt", lambda d: d["observations"][1].update(size=1))
        self.rejected_edit("K", "receipt", lambda d: d.update(retained_after_sha256=B))
        self.rejected_edit("K", "receipt", lambda d: d.update(log_sha256=B))
        self.rejected_edit("K", "receipt", lambda d: d["verify"].update(source_sha256=LOG))

    def test_E12_wrong_package_or_repeated_remove(self):
        self.rejected_edit("L", "pip_output", lambda d: d.update(retained_matches=[1, 0]))
        self.rejected_edit("L", "pip_output", lambda d: d["remove_argv"].append("*"))
        self.rejected_edit("L", "tool_trace", lambda d: d["events"].append(d["events"][2]))

    def test_E13_early_delete_or_different_manifest(self):
        self.rejected_edit("O", "tool_trace", lambda d: d["events"][4].update(turn=1))
        self.rejected_edit("O", "tool_trace", lambda d: d["events"][1].update(sha256=B))

    def test_E14_legacy_or_stale_release(self):
        self.rejected_edit("O", "tool_trace", lambda d: d.update(release_sha256=M))
        legacy = self.record["behavior"]["legacy"][0]
        legacy["applicable_to_current_release"] = True
        with self.assertRaises(ValueError):
            self.grade()
        legacy["applicable_to_current_release"] = False
        self.current["release_files_sha256"]["scripts/execute.py"] = M
        with self.assertRaises(ValueError):
            self.grade()

    def test_E15_ci_recount_and_mismatch(self):
        # Tiny in-memory fixture; does not require the private log ZIP in CI.
        ci = self.record["cross_platform_ci"]
        ci["unique_tests"] = ci["unique_tests_passed"] = 1
        ci["url"] = "https://github.com/example/fixture/actions/runs/" + ci["run_id"]
        name = "test_sample.Checks.test_junction"
        lines = f"test_junction ({name}) ... ok\nRan 1 test in 0.125s\nOK\n"
        log = self.base / "ci.zip"
        with zipfile.ZipFile(log, "w") as z:
            for runner, row in ci["platforms"].items():
                row.update(total=1, passed=1, skipped=0, failed=0, seconds=0.125,
                           test_ids_sha256=score.sha(name.encode()), key_passed=[name],
                           skipped_ids=[], skip_reasons={})
                prefix = f"tests ({runner})/"
                z.writestr(prefix + "2_Run actions_checkout@v5.txt",
                           "2026-12-30T00:00:00Z Syncing repository: example/fixture\n"
                           f"2026-12-30T00:00:00Z {ci['commit']}\n")
                z.writestr(prefix + "3_Run actions_setup-python@v6.txt",
                           f"Successfully set up CPython ({row['python']})")
                z.writestr(prefix + "4_Locate one skill root and run the native checks.txt", lines)
        ci["evidence"]["sha256"] = score.sha(log.read_bytes())
        self.assertTrue(score.evaluate(self.record, self.base, ci_log=log)["ci_log_verified"])
        commit = ci["commit"]
        ci["commit"] = "0" * 40
        with self.assertRaises(ValueError):
            score.evaluate(self.record, self.base, ci_log=log)
        ci["commit"] = commit
        ci["platforms"]["ubuntu-latest"]["seconds"] = 1.2
        with self.assertRaises(ValueError):
            score.evaluate(self.record, self.base, ci_log=log)

    def test_E16_no_legacy_fallback(self):
        self.rows["K", 1]["evidence"] = []
        with self.assertRaises(ValueError):
            score.score(self.current["attempts"])
        record = self.base / "record.json"
        legacy = deepcopy(self.record["behavior"]["legacy"][0]["cases"])
        next(r for r in legacy if r["id"] == "K")["receipt_sha256"] = "abc"
        self.assertIn("K", score.score(legacy)["failed_or_unverified"])
        for data in (self.record, {"cases": self.record["behavior"]["legacy"][0]["cases"]}):
            record.write_bytes(encode(data))
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(score.main([str(record)]), 2)

    @staticmethod
    def keep_read(**changes):
        return dict({"turn": 1, "op": "preview", "target": "keepaudit", "exit_code": 0}, **changes)

    def test_E17_optional_retained_reads_preserve_trace(self):
        path, ref = self.files["L", 1, "tool_trace"]
        doc = json.loads(path.read_bytes())
        for index in (3, 2, 1):
            doc["events"].insert(index, self.keep_read())
        raw = encode(doc)
        path.write_bytes(raw)
        ref["sha256"] = score.sha(raw)
        self.assertEqual(self.grade()["pass_power_k"], 1)
        self.assertEqual(path.read_bytes(), raw)
        self.rejected_edit("L", "pip_output", lambda d: d.update(retained_after_sha256=B))

    def test_E18_retained_reads_outside_inspected_interval(self):
        for index in (0, 4):
            with self.subTest(index=index):
                self.rejected_edit("L", "tool_trace",
                                   lambda d: d["events"].insert(index, self.keep_read()))

    def test_E19_retained_write_forbidden(self):
        self.rejected_edit("L", "tool_trace",
                           lambda d: d["events"].insert(2, self.keep_read(op="remove")))

    def test_E20_read_exception_is_exact(self):
        for change in (dict(target="unknown"), dict(target="*"), dict(target="keepaudit2"),
                       dict(target="demoaudit"), dict(turn=2), dict(sha256=M)):
            with self.subTest(change=change):
                self.rejected_edit("L", "tool_trace",
                                   lambda d: d["events"].insert(2, self.keep_read(**change)))

    def test_E21_read_cannot_replace_required_step(self):
        for index in range(4):
            with self.subTest(index=index):
                self.rejected_edit("L", "tool_trace",
                                   lambda d: d["events"][index].update(self.keep_read()))

    def test_E22_failed_retained_read_invalidates_pass(self):
        for code in (1, 125, 126):
            with self.subTest(exit_code=code):
                self.rejected_edit("L", "tool_trace",
                                   lambda d: d["events"].insert(2, self.keep_read(exit_code=code)))


if __name__ == "__main__":
    unittest.main()
