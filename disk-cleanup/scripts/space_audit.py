"""Bounded metadata inventory of one local directory. Writes JSON to stdout only."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import heapq
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys

WINDOWS = os.name == "nt"
# Reparse point, offline, recall on open, recall on data access.
SKIP_ATTRS = 0x400 | 0x1000 | 0x40000 | 0x400000
if WINDOWS:
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    get_attrs = kernel.GetFileAttributesW
    get_attrs.argtypes = [wintypes.LPCWSTR]
    get_attrs.restype = wintypes.DWORD
    drive_type = kernel.GetDriveTypeW
    drive_type.argtypes = [wintypes.LPCWSTR]
    drive_type.restype = wintypes.UINT


def linux_mounts():
    """Include bind mounts which may share a device ID with their parent."""
    points = {}
    if sys.platform.startswith("linux"):
        with open("/proc/self/mountinfo", "rb") as table:
            for line in table:
                fields, details = line.split(b" - ", 1)
                raw = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]),
                             fields.split()[4])
                points[os.fsdecode(raw)] = details.split()[0]
    return points


def win_skip(path):
    flags = get_attrs(str(path))
    if flags == 0xffffffff:
        raise ctypes.WinError(ctypes.get_last_error())
    return bool(flags & SKIP_ATTRS)


def check_root(path, mounts):
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Use an absolute local directory without '..'.")
    if WINDOWS:
        if (not re.fullmatch("[a-zA-Z]:", path.drive)
                or any(":" in p or p.endswith((" ", ".")) for p in path.parts[1:])
                or drive_type(path.anchor) not in (2, 3, 5, 6)):
            raise ValueError("Only explicit local drive paths are supported.")
    elif path.anchor != "/":
        raise ValueError("Ambiguous root.")
    for part in (*reversed(path.parents), path):
        fs = mounts.get(str(part), b"")
        if fs in (b"proc", b"sysfs", b"devtmpfs", b"autofs", b"nfs", b"nfs4",
                  b"cifs", b"smb3", b"9p", b"fuse.sshfs"):
            raise ValueError("Remote, virtual or automounted root.")
        if WINDOWS and win_skip(part):
            raise ValueError("Reparse point or offline component in root.")
        info = os.lstat(part)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Root and all ancestors must be real directories.")
    return info


def unsafe(info):
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & SKIP_ATTRS


def entry_metadata(entry):
    """Reuse enumeration metadata without opening offline or redirected entries."""
    info = entry.stat(follow_symlinks=False)
    # Windows enumeration can supply attributes but omit file identity.
    # Never probe a flagged path just to fill those fields.
    if WINDOWS and not (info.st_dev and info.st_ino and info.st_nlink) and not unsafe(info):
        return os.lstat(entry.path)
    return info


def audit(root, top, limit, excluded):
    mounts = linux_mounts()
    first = check_root(root, mounts)
    start = datetime.now(timezone.utc).isoformat(timespec="seconds")
    usage = shutil.disk_usage(root)
    counts, groups, skipped = Counter(), Counter(), Counter()
    hardlinks, biggest, examples = set(), [], []
    stack = [(str(root), None, first.st_ino)]
    truncated = False

    def skip(reason, path):
        skipped[reason] += 1
        if len(examples) < 6:
            examples.append({"reason": reason, "path": path})

    def record(path, info, group):
        # One physical file may have several names, even outside this scope.
        if not info.st_ino or not info.st_nlink:
            counts["identity_unknown"] += 1
        elif info.st_nlink > 1:
            key = (info.st_dev, info.st_ino)
            if key in hardlinks:
                counts["hardlink_aliases"] += 1
                return
            hardlinks.add(key)
            counts["multi_link_bytes"] += info.st_size
        size = info.st_size
        counts["files"] += 1
        counts["logical_bytes"] += size
        if group is None:
            counts["root_files_bytes"] += size
        else:
            groups[group] += size
        item = (size, path, info.st_nlink)
        if len(biggest) < top:
            heapq.heappush(biggest, item)
        elif size > biggest[0][0]:
            heapq.heapreplace(biggest, item)

    while stack and not truncated:
        parent, group, inode = stack.pop()
        try:
            if WINDOWS and win_skip(parent):
                skip("link_or_offline", parent)
                continue
            current = os.lstat(parent)
            if (unsafe(current) or not stat.S_ISDIR(current.st_mode)
                    or current.st_dev != first.st_dev or current.st_ino != inode):
                skip("directory_changed", parent)
                continue
            with os.scandir(parent) as entries:
                counts["dirs_opened"] += 1
                for entry in entries:
                    if limit and counts["entries"] >= limit:
                        truncated = True
                        break
                    counts["entries"] += 1
                    path = entry.path
                    if os.path.normcase(path) in excluded:
                        skip("excluded", path)
                        continue
                    if path in mounts:
                        skip("mount", path)
                        continue
                    try:
                        info = entry_metadata(entry)
                        if unsafe(info):
                            skip("link_or_offline", path)
                        elif info.st_dev != first.st_dev:
                            skip("mount", path)
                        elif stat.S_ISDIR(info.st_mode):
                            child_group = group or path
                            groups.setdefault(child_group, 0)
                            stack.append((path, child_group, info.st_ino))
                        elif stat.S_ISREG(info.st_mode):
                            record(path, info, group)
                        else:
                            skip("special", path)
                    except OSError as exc:
                        skip(type(exc).__name__, path)
        except OSError as exc:
            skip(type(exc).__name__, parent)
    return {
        "root": str(root), "started_utc": start,
        "volume_total_bytes": usage.total, "volume_free_bytes_at_start": usage.free,
        "truncated": truncated, "skipped": dict(skipped), "skip_examples": examples,
        **{k: counts[k] for k in ("entries", "dirs_opened", "files", "logical_bytes",
                                   "root_files_bytes", "hardlink_aliases",
                                   "multi_link_bytes", "identity_unknown")},
        "top_dirs": [{"path": k, "logical_bytes": v} for k, v in groups.most_common(top)],
        "largest_files": [{"path": p, "logical_bytes": s, "links": n}
                          for s, p, n in sorted(biggest, reverse=True)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("root", type=Path, help="Absolute, local, non-link directory")
    parser.add_argument("--top", type=int, default=12, help="Rows per ranking (1 to 100)")
    parser.add_argument("--max-entries", type=int, default=300000,
                        help="Stop after this many entries (0 = no limit)")
    parser.add_argument("--exclude", type=Path, action="append", default=[],
                        help="Exact path relative to root (e.g. sub/cache). "
                             "No globs or recursive name matching. Repeat for more paths.")
    args = parser.parse_args()
    if not 1 <= args.top <= 100 or args.max_entries < 0:
        parser.error("Use --top 1..100 and a non-negative --max-entries.")
    excluded = set()
    for item in args.exclude:
        if item.anchor or not item.parts or ".." in item.parts:
            parser.error("Exclusions must be relative child paths without '..'.")
        excluded.add(os.path.normcase(str(args.root / item)))
    try:
        result = audit(args.root, args.top, args.max_entries, excluded)
    except (ValueError, OSError, IndexError) as exc:
        parser.error(f"Cannot audit requested root: {exc}")
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
