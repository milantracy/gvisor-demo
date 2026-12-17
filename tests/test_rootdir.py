"""root_only_dir() and the demo's lock in /tmp."""

import os
import shutil
import stat
import sys
import tempfile
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import demo  # noqa: E402
from gvdemo import rootdir  # noqa: E402
from gvdemo.scenes import systemd  # noqa: E402

DIR = Path("/tmp/gvisor-demo")
STICKY = stat.S_IFDIR | 0o1777  # as /tmp


class RootOnlyDirTest(unittest.TestCase):
    """Each term of the checks, with lstat mocked."""

    def check(self, mode, uid, parent_mode=STICKY, parent_uid=0):
        sts = {DIR.parent: types.SimpleNamespace(st_mode=parent_mode,
                                                 st_uid=parent_uid),
               DIR: types.SimpleNamespace(st_mode=mode, st_uid=uid)}
        with mock.patch.object(Path, "mkdir"), \
                mock.patch.object(rootdir.os, "lstat",
                                  lambda p: sts[Path(p)]):
            rootdir.root_only_dir(DIR)

    def refused(self, *args, **kw):
        with self.assertRaises(SystemExit) as e:
            self.check(*args, **kw)
        return str(e.exception)

    def test_root_folder(self):
        self.check(stat.S_IFDIR | 0o755, 0)

    def test_other_owner(self):
        self.assertIn("sudo rm -rf /tmp/gvisor-demo",
                      self.refused(stat.S_IFDIR | 0o755, 1000))

    def test_not_a_folder(self):
        # Not writable by others, so only the folder check refuses it.
        self.refused(stat.S_IFLNK | 0o755, 0)

    def test_group_writable(self):
        self.refused(stat.S_IFDIR | 0o775, 0)

    def test_other_writable(self):
        self.refused(stat.S_IFDIR | 0o757, 0)

    def test_parent_root_only(self):
        self.check(stat.S_IFDIR | 0o755, 0, parent_mode=stat.S_IFDIR | 0o755)

    def test_parent_not_sticky(self):
        # Another user could rename the folder after the check.
        self.assertIn("of root that is sticky", self.refused(
            stat.S_IFDIR | 0o755, 0, parent_mode=stat.S_IFDIR | 0o777))

    def test_parent_group_writable(self):
        self.refused(stat.S_IFDIR | 0o755, 0, parent_mode=stat.S_IFDIR | 0o775)

    def test_parent_other_writable(self):
        self.refused(stat.S_IFDIR | 0o755, 0, parent_mode=stat.S_IFDIR | 0o757)

    def test_parent_of_other_user(self):
        self.refused(stat.S_IFDIR | 0o755, 0,
                     parent_mode=stat.S_IFDIR | 0o755, parent_uid=1000)

    def test_sticky_parent_of_other_user(self):
        # The owner of a sticky folder can rename all entries in it.
        self.refused(stat.S_IFDIR | 0o755, 0, parent_uid=1000)


class RealDirTest(unittest.TestCase):
    """root_only_dir() and take_lock() on real folders.

    Paths directly in /tmp have the parent that the demo uses: root's,
    sticky. self.tmp is a folder of the user who runs the tests.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def in_tmp(self):
        """Return a new path in /tmp, removed after the test."""
        path = Path("/tmp") / f"gvdemo-test-{uuid.uuid4().hex}"
        self.addCleanup(lambda: path.unlink() if path.is_symlink() else
                        shutil.rmtree(path, ignore_errors=True))
        return path

    def refused(self, path):
        with self.assertRaises(SystemExit) as e:
            rootdir.root_only_dir(path)
        self.assertIn("sudo rm -rf", str(e.exception))

    def test_symlink_refused(self):
        (self.tmp / "real").mkdir()
        link = self.in_tmp()
        link.symlink_to(self.tmp / "real")
        self.refused(link)

    def test_dangling_symlink_refused(self):
        link = self.in_tmp()
        link.symlink_to(self.tmp / "nowhere")
        self.refused(link)

    def test_sticky_parent_of_other_user(self):
        # The owner of a sticky folder can rename all entries in it.
        self.tmp.chmod(0o1777)
        if os.geteuid() == 0:
            os.chown(self.tmp, 65534, 65534)  # nobody
        with self.assertRaises(SystemExit) as e:
            rootdir.root_only_dir(self.tmp / "demo")
        self.assertIn("of root that is sticky", str(e.exception))
        self.assertFalse((self.tmp / "demo").exists())

    @unittest.skipIf(os.geteuid() == 0, "root owns the folder it makes")
    def test_lock_needs_root_folder(self):
        # The check runs before the lock file is made in the folder.
        folder = self.in_tmp()
        with self.assertRaises(SystemExit) as e:
            demo.take_lock(folder / "work")
        self.assertIn("sudo rm -rf", str(e.exception))
        self.assertEqual(list(folder.iterdir()), [])

    @unittest.skipUnless(os.geteuid() == 0, "needs root")
    def test_root_folder_locks(self):
        folder = self.in_tmp()
        lock = demo.take_lock(folder / "work")
        self.addCleanup(lock.close)
        self.assertEqual((folder / ".work.lock").read_text(),
                         str(os.getpid()))
        folder.chmod(0o775)
        with self.assertRaises(SystemExit):
            rootdir.root_only_dir(folder)

    def test_second_run_refused(self):
        (self.tmp / "demo").mkdir()
        with mock.patch.object(demo, "root_only_dir"):
            first = demo.take_lock(self.tmp / "demo" / "work")
            self.addCleanup(first.close)
            with self.assertRaises(SystemExit) as e:
                demo.take_lock(self.tmp / "demo" / "work")
        self.assertIn(f"Another demo (pid {os.getpid()}) is running",
                      str(e.exception))



class SystemdRootfsTest(unittest.TestCase):
    def test_checks_before_using_rootfs(self):
        # Root boots the rootfs, so the check runs even if one exists.
        with tempfile.TemporaryDirectory() as tmp:
            rootfs = Path(tmp) / "gvisor-demo" / "systemd-chromium" / "rootfs"
            (rootfs / "sbin").mkdir(parents=True)
            (rootfs / "sbin" / "init").touch()
            with mock.patch.object(systemd, "ROOTFS", rootfs), \
                    mock.patch.object(systemd, "root_only_dir",
                                      side_effect=SystemExit("refused")) as chk, \
                    self.assertRaises(SystemExit):
                systemd.ensure_rootfs()
            chk.assert_called_once_with(Path(tmp) / "gvisor-demo")


if __name__ == "__main__":
    unittest.main()
