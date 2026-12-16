"""demo.py bootstrap: find uv, pick the user that runs it, run in .venv."""

import os
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import demo  # noqa: E402

# Any user but root, so the tests also work when root runs them.
OTHER = next((u for u in pwd.getpwall() if u.pw_uid != 0), None)
NO_OTHER = "no user but root on this host"


def user(home, name="alice", uid=4242, gid=4242):
    return types.SimpleNamespace(pw_name=name, pw_dir=str(home), pw_uid=uid,
                                 pw_gid=gid)


def make_exe(path, text="#!/bin/sh\n"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def make_uv(home, sub=".local/bin"):
    return make_exe(Path(home) / sub / "uv")


@unittest.skipIf(OTHER is None, NO_OTHER)
class VenvOwnerTest(unittest.TestCase):
    def owner(self, euid, clone_uid, home_exists=True):
        real_stat = os.stat

        def fake_stat(p, *a, **k):
            if Path(p) == demo.HERE:
                return types.SimpleNamespace(st_uid=clone_uid)
            return real_stat(p, *a, **k)
        with mock.patch.object(demo.os, "geteuid", return_value=euid), \
                mock.patch.object(demo.os, "stat", fake_stat), \
                mock.patch.object(demo.Path, "is_dir",
                                  return_value=home_exists):
            return demo.venv_owner()

    def test_not_root(self):
        self.assertIsNone(self.owner(euid=OTHER.pw_uid,
                                     clone_uid=OTHER.pw_uid))

    def test_root_in_user_clone(self):
        self.assertEqual(self.owner(euid=0, clone_uid=OTHER.pw_uid).pw_uid,
                         OTHER.pw_uid)

    def test_owner_without_home(self):
        self.assertIsNone(self.owner(euid=0, clone_uid=OTHER.pw_uid,
                                     home_exists=False))

    def test_root_in_root_clone(self):
        self.assertIsNone(self.owner(euid=0, clone_uid=0))

    def test_unknown_uid(self):
        with mock.patch.object(demo.pwd, "getpwuid", side_effect=KeyError):
            self.assertIsNone(self.owner(euid=0, clone_uid=OTHER.pw_uid))


class FindUvTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"    # $HOME
        self.root = self.tmp / "root"    # root's home in the pwd database
        self.other = self.tmp / "other"  # the clone owner's home
        for p in (
                mock.patch.object(demo.shutil, "which", return_value=None),
                mock.patch.object(demo.Path, "home", return_value=self.home),
                mock.patch.object(demo, "root_home",
                                  return_value=self.root.resolve()),
                mock.patch.object(demo.os, "geteuid", return_value=1000)):
            p.start()
            self.addCleanup(p.stop)

    def which(self, path):
        return mock.patch.object(demo.shutil, "which", return_value=path)

    def test_path(self):
        with self.which("/bin/uv"):
            self.assertEqual(demo.find_uv(None), "/bin/uv")
            self.assertEqual(demo.find_uv(user(self.other)), "/bin/uv")

    def test_own_home(self):
        uv = make_uv(self.home)
        self.assertEqual(demo.find_uv(None), uv)

    def test_cargo_bin(self):
        uv = make_uv(self.home, ".cargo/bin")
        self.assertEqual(demo.find_uv(None), uv)

    def test_home_before_path(self):
        uv = make_uv(self.other)
        with self.which("/bin/uv"):
            self.assertEqual(demo.find_uv(user(self.other)), uv)

    def test_root_ignores_home_env(self):
        # sudo can keep the caller's $HOME. Root must not run a uv from it.
        make_uv(self.home)
        uv = make_uv(self.root)
        with mock.patch.object(demo.os, "geteuid", return_value=0):
            self.assertEqual(demo.find_uv(None), uv)
            Path(uv).unlink()
            with self.assertRaises(SystemExit) as e:
                demo.find_uv(None)
        self.assertIn("as root", str(e.exception))

    def test_root_uv_on_path(self):
        # Root's PATH can point into root's home. Another user cannot run it.
        uv = make_uv(self.root, "bin")
        with self.which(uv):
            self.assertEqual(demo.find_uv(None), uv)
            with self.assertRaises(SystemExit) as e:
                demo.find_uv(user(self.other))
        self.assertIn("only in root's home", str(e.exception))
        self.assertIn("alice", str(e.exception))

    def test_symlink_into_root_home(self):
        link = self.tmp / "bin" / "uv"
        link.parent.mkdir()
        link.symlink_to(make_uv(self.root))
        with self.which(str(link)), self.assertRaises(SystemExit):
            demo.find_uv(user(self.other))

    def test_root_home_is_slash(self):
        with self.which("/usr/bin/uv"), \
                mock.patch.object(demo, "root_home", return_value=Path("/")):
            self.assertEqual(demo.find_uv(user(self.other)), "/usr/bin/uv")

    def test_missing(self):
        with self.assertRaises(SystemExit) as e:
            demo.find_uv(user(self.other))
        self.assertIn("needs uv", str(e.exception))
        self.assertIn("alice", str(e.exception))


class UvRunArgsTest(unittest.TestCase):
    ENV = {"PATH": "/p", "TERM": "t", "LANG": "C", "HTTPS_PROXY": "hp",
           "no_proxy": "np", "UV_CACHE_DIR": "/c", "XDG_CONFIG_HOME": "/x",
           "UV_PROJECT_ENVIRONMENT": "/e", "HOME": "/caller"}

    def args(self, owner, euid):
        with mock.patch.dict(demo.os.environ, self.ENV, clear=True), \
                mock.patch.object(demo.os, "geteuid", return_value=euid), \
                mock.patch.object(demo.os, "getgrouplist", return_value=[7]), \
                mock.patch.object(demo, "root_home",
                                  return_value=Path("/root")):
            return demo.uv_run_args(owner)

    def assert_clean(self, env, home, name):
        self.assertEqual(env, {"PATH": "/p", "TERM": "t", "LANG": "C",
                               "HTTPS_PROXY": "hp", "no_proxy": "np",
                               "HOME": home, "USER": name, "LOGNAME": name})

    def test_owner(self):
        kw = self.args(user("/home/alice"), euid=0)
        self.assertEqual((kw["user"], kw["group"], kw["extra_groups"]),
                         (4242, 4242, [7]))
        self.assert_clean(kw["env"], "/home/alice", "alice")

    def test_root(self):
        kw = self.args(None, euid=0)
        self.assertEqual(set(kw), {"env"})
        self.assert_clean(kw["env"], "/root", "root")

    def test_user(self):
        env = dict(self.ENV)
        del env["UV_PROJECT_ENVIRONMENT"]
        self.assertEqual(self.args(None, euid=1000), {"env": env})


class EnsureVenvTest(unittest.TestCase):
    def run_it(self, check=1, sync=0, prefix="/usr", python_ok=True,
               euid=1000, writable=True, environ=None):
        calls = {"run": []}
        self.environ = dict(environ or {})

        def fake_run(cmd, **kwargs):
            calls["run"].append((cmd, kwargs))
            code = check if "--check" in cmd else sync
            return types.SimpleNamespace(returncode=code)

        def fake_execv(path, argv):
            calls["execv"] = (path, argv)

        def fake_access(path, mode):
            return writable if mode == os.W_OK else python_ok
        with mock.patch.object(demo.sys, "prefix", prefix), \
                mock.patch.object(demo.sys, "argv", ["x", "--kiosk", "cr"]), \
                mock.patch.object(demo, "venv_owner", return_value=None), \
                mock.patch.object(demo, "uv_run_args",
                                  return_value={"env": {"A": "1"}}), \
                mock.patch.object(demo, "find_uv", return_value="/u/uv"), \
                mock.patch.object(demo.os, "access", fake_access), \
                mock.patch.dict(demo.os.environ, self.environ, clear=True), \
                mock.patch.object(demo.os, "geteuid", return_value=euid), \
                mock.patch.object(demo.subprocess, "run", fake_run), \
                mock.patch.object(demo.os, "execv", fake_execv):
            try:
                demo.ensure_venv()
            finally:
                self.environ = dict(demo.os.environ)
        return calls

    def test_in_venv(self):
        self.assertEqual(self.run_it(prefix=str(demo.VENV),
                                     environ={demo.BOOTSTRAP: "1"}),
                         {"run": []})
        # Programs that the demo starts do not get the marker.
        self.assertNotIn(demo.BOOTSTRAP, self.environ)

    def test_marks_restart(self):
        self.run_it(check=0)
        self.assertEqual(self.environ.get(demo.BOOTSTRAP), "1")

    def test_restart_not_in_venv(self):
        # .venv/bin/python started, but sys.prefix is not .venv: stop, do
        # not start again and again.
        with self.assertRaises(SystemExit) as e:
            self.run_it(environ={demo.BOOTSTRAP: "1"})
        self.assertIn("does not run in", str(e.exception))

    def test_in_sync(self):
        calls = self.run_it(check=0)
        (cmd, kw), = calls["run"]
        self.assertEqual(cmd[:2], ["/u/uv", "sync"])
        self.assertIn("--check", cmd)
        self.assertIn("--locked", cmd)
        self.assertEqual(cmd[cmd.index("--project") + 1], str(demo.HERE))
        self.assertEqual(kw["env"], {"A": "1"})
        self.assertIn("execv", calls)

    def test_out_of_sync(self):
        calls = self.run_it(check=1)
        self.assertEqual(len(calls["run"]), 2)
        cmd, kw = calls["run"][1]
        self.assertIn("--compile-bytecode", cmd)
        self.assertIn("--locked", cmd)
        self.assertNotIn("--check", cmd)
        self.assertEqual(kw, {"env": {"A": "1"}})

    def test_execv_keeps_args(self):
        path, argv = self.run_it()["execv"]
        self.assertEqual(path, demo.VENV / "bin" / "python")
        self.assertEqual(argv[1:], [str(demo.HERE / "demo.py"), "--kiosk",
                                    "cr"])

    def test_root_writes_no_bytecode(self):
        # Root must not write .pyc files in the clone or .venv: the owner
        # could not update or remove them. -I: no PYTHON* variables.
        _, argv = self.run_it(check=0, euid=0)["execv"]
        self.assertEqual(argv[1:4], ["-I", "-B", str(demo.HERE / "demo.py")])

    def test_sync_fails(self):
        with self.assertRaises(SystemExit) as e:
            self.run_it(sync=1)
        self.assertIn("uv sync failed", str(e.exception))
        self.assertNotIn("sudo", str(e.exception))

    def test_sync_fails_read_only_clone(self):
        with self.assertRaises(SystemExit) as e:
            self.run_it(sync=1, writable=False)
        self.assertIn("Run it with sudo", str(e.exception))

    def test_no_python(self):
        with self.assertRaises(SystemExit) as e:
            self.run_it(python_ok=False)
        self.assertIn("did not make", str(e.exception))


@unittest.skipUnless(os.access("/usr/bin/python3", os.X_OK), "no python3")
# As root, demo.py looks for uv in root's real home, not in the fake one.
@unittest.skipIf(os.geteuid() == 0, "root would find its own uv")
class BootstrapRunTest(unittest.TestCase):
    """Run demo.py for real on a Python that has no rich."""

    def test_runs_in_venv(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            shutil.copy(REPO / "demo.py", tmp)
            # Importing gvdemo before the re-exec would fail without rich.
            make_exe(tmp / "gvdemo" / "__init__.py", "raise SystemExit(9)\n")
            log = tmp / "uv.log"
            make_exe(tmp / "bin" / "uv", f"""#!/bin/sh
echo "$@" >> {log}
case "$*" in *--check*) exit 1;; esac
mkdir -p {tmp}/.venv/bin
printf '#!/bin/sh\\necho "$@"\\n' > {tmp}/.venv/bin/python
chmod +x {tmp}/.venv/bin/python
""")
            out = subprocess.run(
                # -S: no site-packages, so no rich.
                ["/usr/bin/python3", "-I", "-S",
                 str(tmp / "demo.py"), "--kiosk", "cr"],
                env={"PATH": f"{tmp}/bin:/usr/bin:/bin", "HOME": str(tmp)},
                capture_output=True, text=True, timeout=30)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stdout.split(),
                             [str(tmp / "demo.py"), "--kiosk", "cr"])
            calls = log.read_text().splitlines()
            self.assertEqual(len(calls), 2)
            self.assertIn("--check", calls[0])
            self.assertIn(f"--project {tmp}", calls[1])


def home_user():
    """Return a user, not root, whose home exists: the sudo caller first."""
    users = [u for u in pwd.getpwall()
             if u.pw_uid != 0 and Path(u.pw_dir).is_dir()]
    sudo_uid = os.environ.get("SUDO_UID", "")
    users.sort(key=lambda u: str(u.pw_uid) != sudo_uid)
    return users[0] if users else None


@unittest.skipUnless(os.geteuid() == 0, "needs root: uv runs as the owner")
class RootDropTest(unittest.TestCase):
    """As root, uv runs as the clone's owner, who then owns .venv."""

    def test_uv_runs_as_owner(self):
        owner = home_user()
        if owner is None:
            self.skipTest("no user with a home")
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp).chmod(0o755)
            clone = Path(tmp) / "clone"
            clone.mkdir()
            os.chown(clone, owner.pw_uid, owner.pw_gid)
            log = clone / "uv.log"
            uv = make_exe(Path(tmp) / "uv", f"""#!/bin/sh
id -u >> {log}
echo "$HOME" >> {log}
case "$*" in *--check*) exit 1;; esac
mkdir -p {clone}/.venv/bin
printf '#!/bin/sh\n' > {clone}/.venv/bin/python
chmod +x {clone}/.venv/bin/python
""")
            Path(uv).chmod(0o755)
            calls = {}
            with mock.patch.object(demo, "HERE", clone), \
                    mock.patch.object(demo, "VENV", clone / ".venv"), \
                    mock.patch.object(demo, "find_uv", return_value=uv), \
                    mock.patch.object(demo.sys, "prefix", "/usr"), \
                    mock.patch.object(demo.sys, "argv", ["x", "cr"]), \
                    mock.patch.dict(demo.os.environ), \
                    mock.patch.object(demo.os, "execv",
                                      lambda p, a: calls.update(argv=a)):
                demo.ensure_venv()
            # Two runs: --check, then the sync.
            self.assertEqual(log.read_text().split(),
                             [str(owner.pw_uid), owner.pw_dir] * 2)
            venv = clone / ".venv"
            for path in [venv, *venv.rglob("*")]:
                self.assertEqual(path.stat().st_uid, owner.pw_uid, path)
            self.assertEqual(calls["argv"][1:3], ["-I", "-B"])


if __name__ == "__main__":
    unittest.main()
