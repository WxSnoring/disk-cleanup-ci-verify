"""Preflight or remove only previously reviewed, approved, hashed regular files.

Default: check-only. --apply is irreversible. No directories, shell commands,
wildcards, implicit recursions or tool-specific cleanups are accepted here.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys


def sibling(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


review = sibling("review")
ops = sibling("file_ops")
require = review.require


def files(batch):
    for item in batch["items"]:
        parents = {".": batch["root_identity"], **item["ancestors"]}
        for name, row in item["entries"].items():
            if row["kind"] == "dir":
                parents[name] = row["identity"]
        for name, row in sorted(item["entries"].items()):
            if row["kind"] == "file":
                yield item["id"], name, row, parents


def prepare(args):
    root = args.root
    require(root.is_absolute() and root != root.parent, "Use a dedicated directory, not a volume root")
    if args.apply:
        require(args.quiescent and args.expect_files is not None and args.expect_bytes is not None,
                "Apply requires a quiescent tree and explicit expected file and byte counts")
    # Match the complete live tree to the pinned selection before opening any
    # candidate content. Never source execution paths from the before report.
    batch = review.execution_scope(root, args.manifest, args.manifest_sha256,
                                   args.ids, args.before, args.log)
    mounts = review.audit.linux_mounts()
    before = review.parse(review.load(args.before, mounts, args.sha256))
    require(before["hash_files"] is True,
            "Execution requires a snapshot with --hash-files")
    require(before["version"] == 1 and before["kind"] == "before"
            and before["source_sha256"] == args.manifest_sha256.lower()
            and review.same_root(before["root"], root, batch["root_identity"], mounts)
            and all(before[k] == batch[k] for k in batch),
            "Before report does not match the selected manifest and current files")
    total = sum(item["files"] for item in batch["items"])
    size = sum(item["logical_bytes"] for item in batch["items"])
    require(total > 0, "No approved regular files")
    require(args.expect_files is None or args.expect_files == total, "File count mismatch")
    require(args.expect_bytes is None or args.expect_bytes == size, "Byte count mismatch")
    # One protected full read per candidate in each invocation. A mismatch
    # anywhere in the batch stops us before log creation or the first deletion.
    for _, rel, row, parents in files(batch):
        ops.remove_one(root, rel, row, parents, dry_run=True)
    return batch, total, size


def run(args):
    batch, count, size = prepare(args)
    summary = {"mode": "apply" if args.apply else "dry-run", "ids": args.ids,
               "files": count, "logical_bytes": size, "before_sha256": args.sha256.lower(),
               "removed": 0, "failed": 0, "skipped": 0}
    if not args.apply:
        return summary

    mounts = review.audit.linux_mounts()
    require(review.identity(review.audit.check_root(args.root, mounts)) == batch["root_identity"],
            "Root changed before execution")
    review.ensure_controls_outside(args.root, batch["items"] + batch["unselected"],
                                   [args.manifest, args.before, args.log], mounts)
    start_free = shutil.disk_usage(args.root).free
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    log_hash = hashlib.sha256()
    # Exclusive creation must succeed before the first operation. Never reuse a log.
    with os.fdopen(os.open(args.log, flags, 0o600), "wb", buffering=0) as stream:
        for key, rel, row, parents in files(batch):
            record = {"id": key, "path": rel, "before_sha256": summary["before_sha256"]}
            result = "skipped"
            if not summary["failed"]:
                try:
                    ops.remove_one(args.root, rel, row, parents, dry_run=False)
                    result = "removed"
                except (OSError, ValueError) as exc:
                    result = "failed"
                    record["note"] = str(exc)
                    summary["first_failure"] = rel
            summary[result] += 1
            record["result"] = result
            line = (json.dumps(record, ensure_ascii=True) + "\n").encode("ascii")
            require(stream.write(line) == len(line), "Short log write. Stop and reconcile manually.")
            log_hash.update(line)
        os.fsync(stream.fileno())
    summary["log_sha256"] = log_hash.hexdigest()
    summary["free_delta_bytes"] = shutil.disk_usage(args.root).free - start_free
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("root", type=Path)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True, help="Digest shown before approval")
    parser.add_argument("--before", type=Path, required=True, help="Successful verify report")
    parser.add_argument("--sha256", required=True, help="Pinned digest of that verify report")
    parser.add_argument("--ids", nargs="+", required=True, help="Exact approved IDs from verify")
    parser.add_argument("--log", type=Path, required=True, help="New external JSONL path, apply only")
    parser.add_argument("--expect-files", type=int)
    parser.add_argument("--expect-bytes", type=int)
    parser.add_argument("--quiescent", action="store_true", help="Trusted local tree, no concurrent writers")
    parser.add_argument("--apply", action="store_true", help="Irreversibly remove approved files")
    args = parser.parse_args()
    try:
        summary = run(args)
    except (OSError, ValueError, KeyError, AttributeError, TypeError, IndexError) as exc:
        print(f"Stopped: {exc}. Check for partial actions before retrying.", file=sys.stderr)
        return 2
    print(json.dumps(summary, ensure_ascii=True))
    return 1 if summary["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
