"""Create review evidence, compare approved files, or reconcile an action log.

This program never performs cleanup. Its only write is a new report file.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import sys
import unicodedata

# Load only the bundled scanner, also under python -I.
spec = importlib.util.spec_from_file_location("space_audit", Path(__file__).with_name("space_audit.py"))
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def parse(data):
    return json.loads(data, object_pairs_hook=unique_keys)


def identity(info):
    require(info.st_ino and info.st_nlink, "Missing file identity")
    return [info.st_dev, info.st_ino]


def stamp(info):
    return {"identity": identity(info), "size": info.st_size, "mtime_ns": info.st_mtime_ns,
            "ctime_ns": info.st_ctime_ns, "links": info.st_nlink, "mode": info.st_mode}


def read_checked(path, info, hash_only=False):
    """Check the opened handle before reading and refuse changed files."""
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not audit.unsafe(info),
            f"Not a single local regular file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        # Windows handle and pathname metadata may disagree on ctime and mode bits.
        # Compare shared fields across the two APIs, then compare each with itself.
        require(stat.S_ISREG(opened.st_mode) and identity(opened) == identity(info)
                and opened.st_nlink == 1 and opened.st_size == info.st_size
                and opened.st_mtime_ns == info.st_mtime_ns, f"Replaced: {path}")
        if hash_only:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
            value = digest.hexdigest()
        else:
            value = stream.read()
        require(stamp(os.fstat(stream.fileno())) == stamp(opened)
                and stamp(os.lstat(path)) == stamp(info),
                f"Changed while reading: {path}")
    return value


def check_control(path, mounts):
    require(path.is_absolute() and ".." not in path.parts and path.name, "Use absolute report paths")
    audit.check_root(path.parent, mounts)
    if audit.WINDOWS:
        require(":" not in path.name and not path.name.endswith((" ", "."))
                and not PureWindowsPath(path).is_reserved(), "Invalid Windows report path")
    require(str(path) not in mounts, "Control file cannot be a mount point")


def load(path, mounts, expected=None):
    check_control(path, mounts)
    require(not audit.WINDOWS or not audit.win_skip(path), "Linked or offline control file")
    data = read_checked(path, os.lstat(path))
    if expected is not None:
        require(hashlib.sha256(data).hexdigest() == expected.lower(), "Pinned SHA-256 mismatch")
    return data


def validate(items, inventory=False):
    require(isinstance(items, list) and items, "Supply at least one candidate")
    ids, paths = set(), set()
    for item in items:
        key, rel = item["id"], item["path"]
        require(re.fullmatch(r"[A-Za-z0-9_-]{1,48}", key) and key not in ids, "Duplicate or invalid ID")
        ids.add(key)
        require(isinstance(item["reason"], str) and item["reason"].strip(), "Missing reason")
        if inventory:
            require(len(items) == 1 and rel == ".", "Invalid inventory")
            continue
        require(isinstance(rel, str) and rel and not re.search(r'[\\*?\x00-\x1f]', rel)
                and all(x not in ("", ".", "..") for x in rel.split("/")),
                f"Need a literal root-relative path using /: {rel!r}")
        if audit.WINDOWS:
            require(not re.search(r'[:"<>|]', rel) and all(
                not x.endswith((" ", ".")) and not PureWindowsPath(x).is_reserved()
                for x in rel.split("/")), f"Invalid Windows path: {rel!r}")
        # Native Path equality preserves case on POSIX. The identity check in
        # run() additionally catches aliases on case-insensitive volumes.
        path = Path(rel)
        require(path not in paths, "Duplicate paths")
        paths.add(path)
    for path in paths:
        require(paths.isdisjoint(path.parents), "Overlapping candidates")


def name_key(name):
    """Use native casing, allowing for Unicode aliases on default macOS volumes."""
    if sys.platform == "darwin":
        return unicodedata.normalize("NFC", name.casefold())
    return os.path.normcase(name)


def same_root(recorded, root, root_id, mounts):
    """Comparable native spellings still have to identify the original directory."""
    original = Path(recorded)
    if str(original) == str(root):
        return True
    return (name_key(str(original)) == name_key(str(root))
            and identity(audit.check_root(original, mounts)) == root_id)


def ensure_controls_outside(root, items, paths, mounts):
    """Keep both existing inputs and future outputs outside the entire candidate set.

    Use recorded identities for unselected candidates. Never descend into them to
    check evidence. A fresh snapshot also runs this check on its completed rows.
    """
    root_key = tuple(identity(audit.check_root(root, mounts)))
    inventory = len(items) == 1 and items[0]["path"] == "." and items[0]["id"] == "inventory"
    validate(items, inventory)
    names, protected, slots = set(), set(), set()
    for path in paths:
        if path is None:
            continue
        check_control(path, mounts)
        names.add(path)
        names.update(path.parents)
        for parent in path.parents:
            if root in parent.parents:
                require(str(parent) not in mounts, "Control path crosses a nested mount")
            protected.add(tuple(identity(os.lstat(parent))))
        parent_id = tuple(identity(os.lstat(path.parent)))
        slot = (parent_id, name_key(path.name))
        require(slot not in slots, "Control paths must be distinct")
        slots.add(slot)
        try:
            require(not audit.WINDOWS or not audit.win_skip(path), "Linked or offline control path")
            info = os.lstat(path)
        except FileNotFoundError:
            continue
        require(stat.S_ISREG(info.st_mode) and not audit.unsafe(info) and info.st_nlink == 1,
                f"Control must be an unlinked regular file: {path}")
        key = tuple(identity(info))
        require(key not in protected, "Aliased control files")
        protected.add(key)

    for item in items:
        target = root / item["path"]
        require(target not in names, f"Control inside candidate {item['id']}")
        if "entries" in item:
            # Include historical file IDs and all directory IDs. A bind mount
            # or alternate spelling may hide a control's lexical prefix.
            for row in item["entries"].values():
                if "identity" in row:
                    require(tuple(row["identity"]) not in protected,
                            f"Control aliases candidate {item['id']}")
            if inventory:
                continue
            parent_id = (root_key if target.parent == root
                         else tuple(item["ancestors"][Path(item["path"]).parent.as_posix()]))
        else:
            # Plans contain no IDs yet. Probe only named components, never a
            # link target or children of the proposed directory.
            parent_id = root_key
            if inventory:
                require(root_key not in protected, "Control inside inventory")
                continue
            current = root
            for part in Path(item["path"]).parts[:-1]:
                current /= part
                require(str(current) not in mounts, f"Mounted ancestor: {current}")
                parent_id = tuple(identity(audit.check_root(current, mounts)))
                require(parent_id[0] == root_key[0], f"Different volume: {current}")
            try:
                if str(target) not in mounts and not (audit.WINDOWS and audit.win_skip(target)):
                    info = os.lstat(target)
                    if not audit.unsafe(info):
                        require(tuple(identity(info)) not in protected,
                                f"Control aliases candidate {item['id']}")
            except FileNotFoundError:
                pass
        require((parent_id, name_key(target.name)) not in slots,
                f"Control collides with candidate {item['id']}")


def inspect(root, root_id, mounts, item, budget, hash_files, prior=None, after=False):
    """Capture every name in a selected subtree. A barrier blocks the entire item."""
    start = root / item["path"]
    ancestors = {}
    if start != root:
        current = root
        for part in Path(item["path"]).parts[:-1]:
            current = current / part
            require(str(current) not in mounts, f"Mounted ancestor: {current}")
            info = audit.check_root(current, mounts)
            require(info.st_dev == root_id[0], f"Different volume: {current}")
            ancestors[current.relative_to(root).as_posix()] = identity(info)
    if prior is not None:
        require(ancestors == prior["ancestors"], f"Ancestor changed: {start}")

    entries = {}
    stack = [(start, None)]
    while stack:
        path, expected_dir = stack.pop()
        rel = path.relative_to(root).as_posix()
        if expected_dir is not None:
            require(not audit.WINDOWS or not audit.win_skip(path), f"Changed directory: {path}")
            info = os.lstat(path)
            require(stat.S_ISDIR(info.st_mode) and not audit.unsafe(info)
                    and identity(info) == expected_dir, f"Directory changed: {path}")
            with os.scandir(path) as children:
                for child in children:
                    require(len(stack) < budget[0], "Entry limit exceeded, split this batch")
                    stack.append((Path(child.path), None))
            continue
        require(budget[0] > 0, "Entry limit exceeded, split this batch")
        budget[0] -= 1
        try:
            if str(path) in mounts and path != root:
                entries[rel] = {"kind": "blocked", "reason": "mount"}
                continue
            if audit.WINDOWS and audit.win_skip(path):
                entries[rel] = {"kind": "blocked", "reason": "reparse_or_offline"}
                continue
            info = os.lstat(path)
        except FileNotFoundError:
            if after and path == start:
                continue
            raise
        mode = info.st_mode
        if (audit.unsafe(info) or info.st_dev != root_id[0]
                or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))):
            entries[rel] = {"kind": "blocked", "reason": "link_device_or_special"}
            continue
        old = prior["entries"].get(rel) if prior else None
        if old and old.get("kind") == "dir":
            require(stat.S_ISDIR(mode), f"Directory replaced by a non-directory: {path}")
        if prior is not None and not after:
            require(old is not None and stamp(info)["identity"] == old.get("identity"),
                    f"New or replaced entry: {path}")
        if stat.S_ISDIR(mode):
            if prior is not None:
                require(old and old.get("kind") == "dir" and old["identity"] == identity(info),
                        f"New or replaced directory, cannot inspect: {path}")
            entries[rel] = dict(stamp(info), kind="dir")
            stack.append((path, identity(info)))
        elif info.st_nlink != 1:
            entries[rel] = dict(stamp(info), kind="blocked", reason="hardlink")
        else:
            row = dict(stamp(info), kind="file")
            # Never hash a new file during a receipt, or an unapproved replacement.
            if hash_files and (prior is None or (old and old.get("identity") == row["identity"])):
                row["sha256"] = read_checked(path, info, hash_only=True)
            entries[rel] = row

    blocked = [p for p, v in entries.items() if v["kind"] == "blocked"]
    files = [v for v in entries.values() if v["kind"] == "file"]
    return {"id": item["id"], "path": item["path"], "reason": item["reason"],
            "ancestors": ancestors, "entries": entries, "blocked": blocked,
            "files": len(files), "logical_bytes": sum(v["size"] for v in files)}

def reconcile(before, current, log, before_hash=None, log_hash=None):
    """Compare regular files only. Action claims and observations stay separate."""
    def files(items):
        return {(item["id"], p): v for item in items
                for p, v in item["entries"].items() if v["kind"] == "file"}

    past, now = files(before), files(current)
    actions = {}
    bound = None
    for line in log.splitlines():
        a = parse(line)
        if bound is None:
            bound = "before_sha256" in a
        require(bound == ("before_sha256" in a), "Mixed executor and manual action logs")
        if bound:
            require(log_hash and a["before_sha256"] == before_hash,
                    "Executor log requires --log-sha256 and matching before_sha256")
        key = (a["id"], a["path"])
        require(key in past and key not in actions, f"Unknown or duplicate action: {key}")
        require(a["result"] in ("removed", "skipped", "failed"), "Unknown result")
        actions[key] = a["result"]
    if bound:
        require(actions.keys() == past.keys(), "Incomplete executor log; reconcile without a log")
    if log_hash:
        require(bound, "Pinned log must contain executor rows with before_sha256")
    rows, counts = [], Counter()
    logged_missing = logical = 0
    for key in sorted(past.keys() | now.keys()):
        if key not in past:
            state = "added"
        elif key not in now:
            state = "missing"
        else:
            state = "unchanged" if past[key] == now[key] else "changed"
        counts[state] += 1
        action = actions.get(key, "unreported")
        if state == "missing" and action == "removed":
            logged_missing += 1
            logical += past[key]["size"]
        rows.append({"id": key[0], "path": key[1], "observed": state, "reported": action})
    return {"observations": rows, "counts": dict(counts), "logged_removed_and_missing": logged_missing,
            "log_kind": "executor" if bound else "manual" if actions else "none",
            "logged_missing_logical_bytes": logical, "log_sha256": hashlib.sha256(log).hexdigest() if log else None}


def boundaries(items, selected):
    """Retain unselected candidate boundaries only. Never make their files actionable."""
    result = []
    for x in items:
        if x["id"] in selected:
            continue
        path = x["path"]
        row = x["entries"][path]
        boundary = {"identity": row["identity"]} if "identity" in row else {}
        result.append({"id": x["id"], "path": path, "reason": "unselected",
                       "ancestors": x["ancestors"], "entries": {path: boundary}})
    return result


def _metadata_only(item):
    """Project a pinned item onto the fields collected without reading contents."""
    entries = {}
    for path, row in item["entries"].items():
        if row["kind"] == "file":
            require(isinstance(row.get("sha256"), str)
                    and re.fullmatch("[0-9a-f]{64}", row["sha256"]),
                    f"Missing or invalid approved SHA-256: {path}")
            row = row.copy()
            del row["sha256"]
        entries[path] = row
    return dict(item, entries=entries)


def execution_scope(root, manifest, digest, ids, before, log):
    """Internal only. Return the pinned selection after a live metadata comparison.

    This cannot issue a before report. The executor must still validate every
    file's contents under a protected handle before attempting any removal.
    """
    args = argparse.Namespace(command="verify", root=root, manifest=manifest,
                              sha256=digest, ids=ids, controls=[before], out=log)
    return _collect(args, for_execution=True)


def run(args):
    return _collect(args, for_execution=False)


def _collect(args, *, for_execution):
    mounts = audit.linux_mounts()
    root = args.root
    root_id = identity(audit.check_root(root, mounts))
    check_control(args.out, mounts)
    require(not os.path.lexists(args.out), "Output already exists")
    mode = args.command
    require(not for_execution or mode == "verify", "Invalid execution scope")
    source = None
    unselected = []
    controls = [args.out, *getattr(args, "controls", ())]
    log_hash = getattr(args, "log_sha256", None)
    inventory = mode == "snapshot" and args.inventory
    if mode == "snapshot":
        if inventory:
            items = [{"id": "inventory", "path": ".", "reason": "metadata inventory only"}]
        else:
            controls.append(args.plan)
            plan = parse(load(args.plan, mounts))
            require(set(plan) == {"items"} and all(set(x) == {"id", "path", "reason"}
                    for x in plan["items"]), "Unexpected plan fields")
            items = plan["items"]
        limit, hash_files = args.max_entries, args.hash_files
        require(not inventory or not hash_files, "Only named candidates may be hashed")
    else:
        verifying = mode == "verify"
        evidence = args.manifest if verifying else args.before
        controls.append(evidence)
        if not verifying:
            require(not log_hash or args.log, "--log-sha256 requires --log")
            controls.append(args.log)
        source = parse(load(evidence, mounts, args.sha256))
        expected = "manifest" if verifying else "before"
        require(source["version"] == 1 and source["kind"] == expected, f"Expected {expected}")
        require(source["root_identity"] == root_id
                and same_root(source["root"], root, root_id, mounts),
                "Root path or identity mismatch")
        items = source["items"]
        require(all("entries" in item for item in items), "Missing inventory entries")
        if not verifying:
            unselected = source.get("unselected", [])
        ensure_controls_outside(root, items + unselected, controls, mounts)
        if verifying:
            wanted = set(args.ids)
            unselected = boundaries(items, wanted)
            items = [x for x in items if x["id"] in wanted]
            require(len(items) == len(wanted) == len(args.ids), "Unknown or repeated ID")
        require(not any(x["blocked"] for x in items), "Blocked entries in requested scope")
        hash_files, limit = source["hash_files"], source["max_entries"]

    if for_execution:
        require(hash_files is True, "Execution requires a snapshot with --hash-files")
    validate(items, inventory)
    if mode == "snapshot":
        ensure_controls_outside(root, items, controls, mounts)
    require(1 <= limit <= 1000000, "Use a batch limit of 1..1000000")
    seen = set()
    budget, current = [limit], []
    for item in items:
        row = inspect(root, root_id, mounts, item, budget, hash_files and not for_execution,
                      prior=item if source else None, after=mode == "receipt")
        for p, entry in row["entries"].items():
            if entry["kind"] in ("dir", "file"):
                key = tuple(entry["identity"])
                require(key not in seen, f"Repeated file identity or alias: {p}")
                seen.add(key)
        if mode == "verify":
            expected = _metadata_only(item) if for_execution else item
            require(row == expected, f"Changed or missing entries in {item['id']}. Re-review required.")
        if mode == "receipt":
            if row["blocked"]:
                raise ValueError(f"New barrier in {item['id']}: {row['blocked'][0]}")
        current.append(row)

    mounts = audit.linux_mounts()
    require(root_id == identity(audit.check_root(root, mounts)), "Root changed")
    ensure_controls_outside(root, current + unselected, controls, mounts)
    if for_execution:
        # Only the pinned manifest supplies expected hashes. None of these
        # hashes is represented as a fresh observation or serialized by the CLI.
        return {"root_identity": root_id, "items": items, "unselected": unselected,
                "max_entries": limit}
    free = shutil.disk_usage(root).free
    result = {"version": 1, "root": str(root), "root_identity": root_id,
              "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "free_bytes": free, "kind": {"snapshot": "inventory" if inventory else "manifest",
                                          "verify": "before", "receipt": "receipt"}[mode],
              "hash_files": hash_files, "max_entries": limit, "items": current}
    if source:
        result["source_sha256"] = args.sha256.lower()
    if mode == "verify":
        result["unselected"] = unselected
    if mode == "receipt":
        result["free_delta_bytes"] = free - source["free_bytes"]
        log = load(args.log, mounts, expected=log_hash) if args.log else b""
        result.update(reconcile(items, current, log, args.sha256.lower(), log_hash))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cmds = parser.add_subparsers(dest="command", required=True)
    for name in ("snapshot", "verify", "receipt"):
        cmd = cmds.add_parser(name, allow_abbrev=False)
        cmd.add_argument("root", type=Path, help="Approved absolute local root")
        cmd.add_argument("--out", type=Path, required=True, help="New absolute report path outside targets")
        if name == "snapshot":
            group = cmd.add_mutually_exclusive_group(required=True)
            group.add_argument("--inventory", action="store_true", help="Inventory only; cannot verify")
            group.add_argument("--plan", type=Path)
            cmd.add_argument("--max-entries", type=int, default=100000)
            cmd.add_argument("--hash-files", action="store_true", help="Read approved candidate contents")
        else:
            cmd.add_argument("--sha256", required=True, help="Digest pinned at the previous step")
            if name == "verify":
                cmd.add_argument("--manifest", type=Path, required=True)
                cmd.add_argument("--ids", nargs="+", required=True)
            else:
                cmd.add_argument("--before", type=Path, required=True)
                cmd.add_argument("--log", type=Path)
                cmd.add_argument("--log-sha256", help="Pin the raw action log (required for executor logs)")
    args = parser.parse_args()
    result = None
    try:
        result = run(args)
        data = json.dumps(result, ensure_ascii=True, sort_keys=True, indent=1).encode("ascii")
        check_control(args.out, audit.linux_mounts())
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(args.out, flags, 0o600), "wb") as out:
            out.write(data)
        summary = {k: v for k, v in result.items() if k not in ("items", "observations", "unselected")}
        summary["sha256"] = hashlib.sha256(data).hexdigest()
        summary["items"] = [{k: v for k, v in x.items() if k not in ("entries", "ancestors", "blocked")}
                            | {"barriers": len(x["blocked"])} for x in result["items"]]
        print(json.dumps(summary, ensure_ascii=True))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        # Only claim that no report was created for failures before output I/O.
        if args.command == "receipt" and result is None:
            parser.error(f"Receipt not generated: {exc}. Keep original evidence for review.")
        parser.error(str(exc))


if __name__ == "__main__":
    main()
