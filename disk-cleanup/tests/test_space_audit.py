"""Run with python -I -B tests/test_space_audit.py -v. Never creates mounts."""
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "space_audit.py"
spec = importlib.util.spec_from_file_location("space_audit", SCRIPT)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


class AuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="space-audit-")
        self.addCleanup(tmp.cleanup)
        # macOS may expose its temp root via /var -> /private/var.
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "scan [样例]"
        self.root.mkdir()

    def scan(self, limit=0):
        return audit.audit(self.root, top=5, limit=limit, excluded=set())

    def cli(self, root, *args, invalid=False):
        run = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), str(root), *args],
                             cwd=self.base, capture_output=True, timeout=20)
        self.assertEqual(run.returncode, 2 if invalid else 0, run.stderr)
        if invalid:
            self.assertFalse(run.stdout)
        else:
            return json.loads(run.stdout)

    def test_invalid_roots_and_exclusions(self):
        file = self.root / "data"
        file.write_bytes(b"a")
        for root in (self.root.name, file, self.root / "..", self.root / "missing"):
            with self.subTest(root=root):
                self.cli(root, invalid=True)
        for bad in ("../outside", str(self.root), "."):
            with self.subTest(exclude=bad):
                self.cli(self.root, "--exclude", bad, invalid=True)

    def test_exclude_is_root_relative_and_literal(self):
        for prefix in (self.root, self.root / "sub"):
            (prefix / "Keep").mkdir(parents=True)
            (prefix / "Keep" / "item").write_bytes(b"12")
            (prefix / "x[1]").write_bytes(b"abc")
        (self.root / "sub" / "x1").write_bytes(b"z")
        report = self.cli(self.root, "--exclude", "Keep", "--exclude", "sub/x[1]")
        self.assertEqual(report["skipped"], {"excluded": 2})
        self.assertEqual(report["entries"], 7)
        self.assertEqual(report["logical_bytes"], 6)
        self.assertEqual({Path(row["path"]).relative_to(self.root)
                          for row in report["largest_files"]},
                         {Path("sub/Keep/item"), Path("x[1]"), Path("sub/x1")})

    def test_limit_boundary_and_top_are_independent(self):
        for i in range(3):
            (self.root / str(i)).write_bytes(b"ab")
        for limit, seen, cut in [(2, 2, True), (3, 3, False), (0, 3, False)]:
            with self.subTest(limit=limit):
                r = self.cli(self.root, "--max-entries", str(limit), "--top", "1")
                self.assertIs(r["truncated"], cut)
                self.assertEqual((r["entries"], r["files"], r["logical_bytes"]),
                                 (seen, seen, 2 * seen))
                self.assertEqual(len(r["largest_files"]), 1)

    def test_mountinfo_escapes_and_same_device_bind_mount(self):
        point = self.root / "bind mount"
        point.mkdir()
        (point / "hidden").write_bytes(b"external")
        (self.root / "keep").write_bytes(b"ok")
        encoded = os.fsencode(point).replace(b"\\", b"\\134").replace(b" ", b"\\040")
        table = io.BytesIO(b"25 1 8:1 /src " + encoded + b" rw - ext4 /dev/mock rw\n")
        with patch.object(sys, "platform", "linux"), patch("builtins.open", return_value=table):
            mounts = audit.linux_mounts()
        self.assertEqual(mounts, {str(point): b"ext4"})
        with patch.object(audit, "linux_mounts", return_value=mounts):
            r = self.scan()
        self.assertEqual(r["skipped"], {"mount": 1})
        self.assertEqual((r["logical_bytes"], r["dirs_opened"]), (2, 1))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux mount namespace")
    def test_linux_proc_mount_rejected(self):
        # Inspect the real mount table, but do not traverse /proc.
        mounts = audit.linux_mounts()
        self.assertEqual(mounts.get("/proc"), b"proc")
        with self.assertRaises(ValueError):
            audit.check_root(Path("/proc"), mounts)

    @unittest.skipUnless(sys.platform == "darwin", "macOS local volume")
    def test_macos_temp_volume(self):
        temp = Path(tempfile.gettempdir()).resolve(strict=True)
        self.assertEqual(self.root.parent.parent, temp)
        item = self.root / "volume test"
        item.write_bytes(b"abc")
        report = self.cli(self.root)
        self.assertEqual(report["root"], str(self.root))
        self.assertEqual(report["logical_bytes"], 3)
        self.assertEqual(item.stat().st_dev, temp.stat().st_dev)
        volume = os.statvfs(temp)
        self.assertEqual(report["volume_total_bytes"], volume.f_blocks * volume.f_frsize)
        alias = self.base / "volume alias"
        alias.symlink_to(self.root, target_is_directory=True)
        self.cli(alias, invalid=True)

    def test_different_device_skipped_without_mount_table(self):
        sub = self.root / "other-volume"
        sub.mkdir()
        (sub / "outside").write_bytes(b"external")
        info = SimpleNamespace(st_mode=stat.S_IFDIR, st_dev=self.root.stat().st_dev + 1)
        with patch.object(audit, "linux_mounts", return_value={}), \
                patch.object(audit, "entry_metadata", return_value=info):
            r = self.scan()
        self.assertEqual(r["skipped"], {"mount": 1})
        self.assertEqual((r["files"], r["dirs_opened"], r["top_dirs"]), (0, 1, []))

    def create_link(self, operation, *args, **kwargs):
        try:
            operation(*args, **kwargs)
        except OSError as exc:
            if exc.errno in (errno.EPERM, errno.EACCES, errno.ENOSYS, errno.ENOTSUP) or \
                    getattr(exc, "winerror", None) in (1, 5, 50, 1314):
                self.skipTest(f"Link creation unavailable: {exc}")
            raise

    def test_hardlinks_count_once_but_copies_stay_separate(self):
        source = self.root / "a"
        source.write_bytes(b"abc")
        (self.root / "copy").write_bytes(b"abc")
        self.create_link(os.link, source, self.root / "alias")
        r = self.scan()
        self.assertEqual((r["files"], r["logical_bytes"], r["multi_link_bytes"],
                          r["hardlink_aliases"]), (2, 6, 3, 1))
        self.assertTrue(source.samefile(self.root / "alias"))

    def assert_link_skipped(self, link):
        r = self.scan()
        self.assertEqual(r["skipped"], {"link_or_offline": 1})
        self.assertEqual((r["files"], r["dirs_opened"]), (0, 1))
        self.cli(link, invalid=True)
        self.cli(link / self.root.name, invalid=True)

    def test_symbolic_directory_loop(self):
        link = self.root / "loop"
        self.create_link(os.symlink, self.base, link, target_is_directory=True)
        self.assert_link_skipped(link)

    def test_symlink_mode_skipped_even_without_link_privileges(self):
        # Simulate a POSIX symlink as the only entry returned by scandir.
        entry = Mock(path=str(self.root / "link"))
        entry.stat.return_value = SimpleNamespace(st_mode=stat.S_IFLNK, st_ino=1,
                                                 st_dev=1, st_nlink=1)
        with patch.object(os, "scandir") as scan:
            scan.return_value.__enter__.return_value = [entry]
            r = self.scan()
            scan.assert_called_once_with(str(self.root))
        entry.stat.assert_called_once_with(follow_symlinks=False)
        self.assertEqual(r["skipped"], {"link_or_offline": 1})
        self.assertEqual((r["files"], r["logical_bytes"]), (0, 0))

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_junction(self):
        import _winapi
        if not hasattr(_winapi, "CreateJunction"):
            self.skipTest("CPython junction helper unavailable")
        link = self.root / "junction"
        self.create_link(_winapi.CreateJunction, str(self.base), str(link))
        self.addCleanup(os.rmdir, link)
        self.assert_link_skipped(link)

    def test_metadata_reuses_cache_and_never_probes_unsafe_paths(self):
        entry = Mock(path="fixture")
        with patch.object(audit, "WINDOWS", True), patch.object(os, "lstat") as probe:
            for attrs in (0x400, 0x1000, 0x40000, 0x400000):
                info = SimpleNamespace(st_dev=0, st_ino=0, st_nlink=0,
                                       st_mode=stat.S_IFREG, st_file_attributes=attrs)
                entry.stat.return_value = info
                self.assertIs(audit.entry_metadata(entry), info)
                self.assertTrue(audit.unsafe(info))
            info = SimpleNamespace(st_dev=1, st_ino=12, st_nlink=1, st_mode=stat.S_IFREG)
            entry.stat.return_value = info
            self.assertIs(audit.entry_metadata(entry), info)
            probe.assert_not_called()
            info.st_nlink = 0
            self.assertIs(audit.entry_metadata(entry), probe.return_value)
            probe.assert_called_once_with(entry.path)
            entry.stat.assert_called_with(follow_symlinks=False)


if __name__ == "__main__":
    unittest.main()
