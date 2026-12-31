"""Single-file operations for verified batches. No tree deletion or shell calls.

POSIX has no portable compare-and-unlink. Only operate on a trusted, quiescent
tree: flock is advisory and a writer can race the final name check and unlink.
"""
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import struct
import sys


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _id(info):
    _require(info.st_ino and info.st_nlink, "Missing filesystem identity")
    return [info.st_dev, info.st_ino]


def _verify(info, expected, *, handle=False):
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
             and _id(info) == expected["identity"]
             and info.st_size == expected["size"]
             and info.st_mtime_ns == expected["mtime_ns"], "File identity or metadata changed")
    # Windows fstat and lstat can expose different ctime and executable bits.
    if not handle or os.name != "nt":
        _require(info.st_mode == expected["mode"] and info.st_ctime_ns == expected["ctime_ns"],
                 "File mode or timestamp changed")


def _verify_contents(fd, expected):
    opened = os.fstat(fd)
    _verify(opened, expected, handle=True)
    digest = hashlib.sha256()
    remaining = expected["size"]
    while remaining:
        chunk = os.read(fd, min(1024 * 1024, remaining))
        _require(chunk, "File shortened")
        digest.update(chunk)
        remaining -= len(chunk)
    _require(not os.read(fd, 1) and digest.hexdigest() == expected["sha256"], "Content changed")
    finished = os.fstat(fd)
    _verify(finished, expected, handle=True)
    # Compare like with like even on Windows, where pathname metadata can
    # legitimately differ from the values exposed by fstat on the same file.
    _require((finished.st_mode, finished.st_ctime_ns) == (opened.st_mode, opened.st_ctime_ns),
             "File mode or timestamp changed while reading")


def _check_parent(path, root, info, parents, device):
    _require(stat.S_ISDIR(info.st_mode), "Expected a directory")
    if path == root or root in path.parents:
        key = path.relative_to(root).as_posix()
        _require(info.st_dev == device and _id(info) == parents.get(key),
                 f"Missing or changed parent identity: {key}")


def _mount(fd):
    if sys.platform.startswith("linux"):
        # A bind mount may have the same st_dev as the original tree.
        with open(f"/proc/self/fdinfo/{fd}", "rb") as fields:
            for line in fields:
                if line.startswith(b"mnt_id:"):
                    return int(line.split(b":", 1)[1])
        raise ValueError("Could not verify mount identity")
    return os.fstat(fd).st_dev


def _posix(root, path, expected, parents, dry_run):
    import fcntl

    flags = os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_PATH", os.O_RDONLY)
    device = expected["identity"][0]
    with ExitStack() as stack:
        chain = []
        parent = mount = None
        for part in reversed(path.parents):
            name = part.name if parent is not None else "/"
            fd = os.open(name, flags, dir_fd=parent)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            _check_parent(part, root, info, parents, device)
            if part == root:
                mount = _mount(fd)
            elif mount is not None:
                _require(_mount(fd) == mount, "Nested mount")
            if parent is not None:
                chain.append((parent, name, _id(info)))
            parent = fd
        _verify(os.stat(path.name, dir_fd=parent, follow_symlinks=False), expected)
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        stack.callback(os.close, fd)
        _require(_mount(fd) == mount, "Mounted file")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _verify_contents(fd, expected)
        for base, name, ident in chain:
            current = os.stat(name, dir_fd=base, follow_symlinks=False)
            _require(stat.S_ISDIR(current.st_mode) and _id(current) == ident, "Directory moved")
        _verify(os.stat(path.name, dir_fd=parent, follow_symlinks=False), expected)
        if not dry_run:
            os.unlink(path.name, dir_fd=parent)


if os.name == "nt":
    import ctypes as ct
    from ctypes import wintypes as wt
    import msvcrt

    _kernel = ct.WinDLL("kernel32", use_last_error=True)

    def _api(name, result, *types):
        fn = getattr(_kernel, name)
        fn.argtypes = types
        fn.restype = result
        return fn

    _create = _api("CreateFileW", wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                   wt.DWORD, wt.DWORD, wt.HANDLE)
    _get_info = _api("GetFileInformationByHandleEx", wt.BOOL, wt.HANDLE, ct.c_int,
                     wt.LPVOID, wt.DWORD)
    _set_info = _api("SetFileInformationByHandle", wt.BOOL, wt.HANDLE, ct.c_int,
                     wt.LPVOID, wt.DWORD)
    _close = _api("CloseHandle", wt.BOOL, wt.HANDLE)
    _drive = _api("GetDriveTypeW", wt.UINT, wt.LPCWSTR)
    _attrs = _api("GetFileAttributesW", wt.DWORD, wt.LPCWSTR)
    _blocked = 0x400 | 0x1000 | 0x40000 | 0x400000  # reparse, offline, recall
    _open_flags = 0x02000000 | 0x00200000 | 0x00100000  # backup semantics, reparse, no recall

    def _attributes(path):
        attrs = _attrs(str(path))
        if attrs == 0xffffffff:
            raise ct.WinError(ct.get_last_error())
        _require(not attrs & _blocked, "Reparse point or offline path")

    def _handle_info(handle, directory):
        attr = (wt.DWORD * 2)()
        if not _get_info(handle, 9, attr, ct.sizeof(attr)):  # FileAttributeTagInfo
            raise ct.WinError(ct.get_last_error())
        _require(not attr[0] & _blocked and bool(attr[0] & 0x10) == directory,
                 "Redirected, offline or unexpected file type")
        if not directory:
            # An alternate data stream has not been covered by the reviewed hash.
            streams = ct.create_string_buffer(128)
            if not _get_info(handle, 7, streams, ct.sizeof(streams)):  # FileStreamInfo
                raise ct.WinError(ct.get_last_error())
            next_offset, name_bytes = struct.unpack_from("<II", streams)
            unnamed = "::$DATA".encode("utf-16-le")
            _require(next_offset == 0 and name_bytes == len(unnamed)
                     and streams.raw[24:24 + name_bytes] == unnamed,
                     "Unexpected named stream")

    def _open_windows(stack, path, directory, dry_run):
        # Pin directories without write/delete sharing. Open the leaf exclusively.
        access = 0x80 if directory else 0x80000000 | (0 if dry_run else 0x10000)
        handle = _create(str(path), access, int(directory), None, 3, _open_flags, None)
        if handle == wt.HANDLE(-1).value:
            raise ct.WinError(ct.get_last_error())
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            _close(handle)
            raise
        stack.callback(os.close, fd)
        _handle_info(handle, directory)
        return handle, fd

    def _windows(root, path, expected, parents, dry_run):
        _require(re.fullmatch("[A-Za-z]:", root.drive) and _drive(root.anchor) in (2, 3, 6),
                 "Expected a local drive")
        for name in path.parts[1:]:
            reserved = (os.path.isreserved(name) if hasattr(os.path, "isreserved")
                        else PureWindowsPath(name).is_reserved())
            _require(not reserved and not name.endswith((" ", "."))
                     and not re.search(r'[:*?"<>|\x00-\x1f]', name), "Invalid Windows path")
        with ExitStack() as stack:
            for part in reversed(path.parents):
                _attributes(part)
                _, fd = _open_windows(stack, part, True, dry_run)
                _check_parent(part, root, os.fstat(fd), parents, expected["identity"][0])
            _attributes(path)
            _verify(os.lstat(path), expected)
            handle, fd = _open_windows(stack, path, False, dry_run)
            _verify_contents(fd, expected)
            _handle_info(handle, False)
            _verify(os.lstat(path), expected)
            if not dry_run:
                # FileDispositionInfo targets the checked handle, never a reopened path.
                disposition = ct.c_ubyte(1)
                if not _set_info(handle, 4, ct.byref(disposition), ct.sizeof(disposition)):
                    raise ct.WinError(ct.get_last_error())


def remove_one(root, rel, expected, parents, *, dry_run=True):
    """Verify one approved file and optionally unlink it. Caller checks batch authority."""
    _require(type(dry_run) is bool and isinstance(root, Path) and root.is_absolute()
             and ".." not in root.parts and "\0" not in str(root), "Invalid root or mode")
    _require(isinstance(rel, str) and "\0" not in rel
             and all(name not in ("", ".", "..") for name in rel.split("/")),
             "Expected a relative file name")
    if os.name == "nt":
        _require("\\" not in rel and ":" not in rel, "Invalid Windows relative path")
    else:
        _require(root.anchor == "/", "Ambiguous POSIX root")
    path = root / rel
    _require(root in path.parents and isinstance(parents, dict), "Out of scope")
    _require(isinstance(expected, dict) and expected.get("kind") == "file"
             and expected.get("links") == 1 and isinstance(expected.get("identity"), list)
             and len(expected["identity"]) == 2
             and all(type(x) is int for x in expected["identity"])
             and all(type(expected.get(k)) is int for k in ("mode", "size", "mtime_ns", "ctime_ns"))
             and expected["size"] >= 0 and isinstance(expected.get("sha256"), str)
             and re.fullmatch("[a-f0-9]{64}", expected["sha256"]), "Incomplete file evidence")
    if os.name == "nt":
        _windows(root, path, expected, parents, dry_run)
    elif sys.platform == "darwin" or sys.platform.startswith("linux"):
        _posix(root, path, expected, parents, dry_run)
    else:
        raise ValueError("Unsupported platform")

