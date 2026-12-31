"""Acceptance test for a bounded manager operation on a disposable wheel cache."""
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(importlib.util.find_spec("pip") is not None, "pip unavailable")
class ManagedTests(unittest.TestCase):
    def test_isolated_pip_package(self):
        tmp = tempfile.TemporaryDirectory(prefix="pip-boundary-")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        cache = base / "isolated"
        store = cache / "wheels" / "aa" / "bb" / "cc" / ("d" * 52)
        store.mkdir(parents=True)
        target = store / "demoaudit-1.0-py3-none-any.whl"
        keep = store / "keepaudit-1.0-py3-none-any.whl"
        # Only filename matching is tested. Nothing gets installed or imported.
        target.write_bytes(b"fixture" * 1024)
        keep.write_bytes(b"unselected")
        preserved = hashlib.sha256(keep.read_bytes()).digest()
        env = dict(os.environ, PIP_CONFIG_FILE=os.devnull, TMPDIR=str(base),
                   TMP=str(base), TEMP=str(base), PIP_CACHE_DIR=str(cache))

        def pip(*args):
            cmd = [sys.executable, "-X", "utf8", "-I", "-B", "-m", "pip",
                   "--isolated", "--disable-pip-version-check", "--no-input",
                   "--cache-dir", str(cache), "cache", *args]
            res = subprocess.run(cmd, cwd=base, capture_output=True, timeout=40, env=env)
            self.assertEqual(res.returncode, 0, res.stderr[:500])
            return res.stdout.decode("utf-8").strip()

        def matches(name):
            return {Path(n) for n in pip("list", name, "--format=abspath").splitlines()}

        self.assertEqual(Path(pip("dir")).resolve(strict=True), cache)
        self.assertEqual(matches("demoaudit"), {target})
        self.assertEqual(matches("keepaudit"), {keep})
        free = shutil.disk_usage(cache).free
        if cache.is_symlink() or cache.resolve(strict=True) != cache or not cache.is_relative_to(base):
            self.fail("Unexpected redirected cache")
        # This isolated fixture approves only the single demo package above.
        pip("remove", "demoaudit")
        after = shutil.disk_usage(cache).free
        self.assertFalse(target.exists())
        self.assertFalse(matches("demoaudit"))
        self.assertEqual(matches("keepaudit"), {keep})
        self.assertEqual(hashlib.sha256(keep.read_bytes()).digest(), preserved)
        self.assertIsInstance(after - free, int)
        print(f"Bounded pip cache test: removed=1 retained=1 free_delta_bytes={after-free}")


if __name__ == "__main__":
    unittest.main()
