"""서버 올리기를 로컬 git 저장소로 확인한다(네트워크 없음)."""
import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "server"), os.path.join(ROOT, "tests")]
import build_snapshot as bs  # noqa: E402
import publish  # noqa: E402
import test_snapshot as ts  # noqa: E402


def setUpModule():
    p = mock.patch.dict(bs.MIN_ROWS, ts.MIN_ROWS)
    p.start()
    unittest.addModuleCleanup(p.stop)
    global SNAP
    SNAP = bs.build(ts.KEY, ts.NOW, ts.Api(), wait=0)


class UploadTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name
        self.remote, self.work, self.other = (os.path.join(d.name, x) for x in ("remote.git", "work", "other"))
        self.sh("git", "init", "-q", "--bare", "-b", "main", self.remote)
        self.sh("git", "clone", "-q", self.remote, self.other)
        self.commit("README.md", "1")

    def sh(self, *args):
        return subprocess.run(args, check=True, capture_output=True, text=True).stdout

    def commit(self, name, text):
        if self.sh("git", "-C", self.remote, "branch", "--list", "main"):
            self.sh("git", "-C", self.other, "fetch", "-q", "origin", "main")
            self.sh("git", "-C", self.other, "checkout", "-q", "-f", "-B", "main", "FETCH_HEAD")
        with open(os.path.join(self.other, name), "w") as f:
            f.write(text)
        g = ("git", "-C", self.other, "-c", "user.name=t", "-c", "user.email=t@t")
        self.sh(*g, "add", "-A")
        self.sh(*g, "commit", "-q", "-m", name)
        self.sh(*g, "push", "-q", "origin", "HEAD:main")

    def send(self, **change):
        path = os.path.join(self.dir, "new.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({**copy.deepcopy(SNAP), **change}, f, ensure_ascii=False)
        return publish.upload(path, self.work, self.remote)

    def log(self):
        return self.sh("git", "-C", self.remote, "log", "--format=%s", "--name-only", "main").split("\n")

    def test_sends_one_file_and_skips_same_data(self):
        self.assertTrue(self.send())
        self.assertEqual([x for x in self.log() if x][:2], ["자료 2026-12-30", "data/latest.json"])
        self.assertFalse(self.send(generated_at="2027-01-04T16:07:00+09:00"))
        self.commit("lists.py", "바뀐 코드")
        self.assertFalse(self.send())
        self.assertTrue(self.send(basis_date="2026-12-31"))
        self.assertIn("lists.py", self.sh("git", "-C", self.remote, "ls-tree", "--name-only", "main"))

    def test_older_or_broken_data_is_not_sent(self):
        self.send()
        with self.assertRaisesRegex(bs.SnapshotError, "더 새것"):
            self.send(basis_date="2026-12-29")
        with self.assertRaises(bs.SnapshotError):
            self.send(account="1")

    def test_retries_when_someone_pushed_in_between(self):
        real, once = publish.git, [True]

        def git(folder, *args, **kw):
            if args[0] == "push" and once:
                once.pop()
                self.commit("a.txt", "x")
            return real(folder, *args, **kw)
        with mock.patch.object(publish, "git", git):
            self.assertTrue(self.send())
        self.assertIn("a.txt", self.sh("git", "-C", self.remote, "ls-tree", "--name-only", "main"))

    def test_main_hides_key_from_git(self):
        seen, out = [], io.StringIO()
        real = publish.git

        def git(folder, *args, **kw):
            seen.append("DATA_GO_KR_KEY" in os.environ)
            return real(folder, *args, **kw)
        build = bs.build
        with mock.patch.dict(os.environ, {"DATA_GO_KR_KEY": ts.KEY}), mock.patch.object(publish, "git", git), \
                mock.patch.object(bs, "build", lambda key, **kw: build(key, ts.NOW, ts.Api(), wait=0, **kw)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            warn = __import__("warnings").showwarning
            self.addCleanup(setattr, __import__("warnings"), "showwarning", warn)
            self.assertEqual(publish.main(os.path.join(self.dir), self.remote), 0)
            os.environ["DATA_GO_KR_KEY"] = ts.KEY
            self.assertEqual(publish.main(os.path.join(self.dir), self.remote), 0)
        self.assertTrue(seen)
        self.assertFalse(any(seen))
        self.assertIn("올림: 기준일 2026-12-30", out.getvalue())
        self.assertIn("새 자료 없음", out.getvalue())
        self.assertNotIn("SECRET", out.getvalue())


class CheckTest(unittest.TestCase):
    def run_check(self, text):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            path = os.path.join(d, "x.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            return bs.main(["--check", path])

    def test_check_mode(self):
        good = json.dumps(SNAP, ensure_ascii=False)
        self.assertEqual(self.run_check(good), 0)
        for bad in ("", "[]", "{", good.replace('"change_pct": 29.9', '"change_pct": NaN', 1), json.dumps({**SNAP, "markets": {"KOSPI": 1, "KOSDAQ": 2}}),
                    json.dumps({**SNAP, "x": 1}), good + " " * bs.MAX_BYTES):
            self.assertEqual(self.run_check(bad), 1)


class UnitFileTest(unittest.TestCase):
    def test_service_cannot_see_home(self):
        with open(os.path.join(ROOT, "server/market-snapshot.service"), encoding="utf-8") as f:
            text = f.read()
        for line in ("ProtectHome=yes", "ProtectSystem=strict", "NoNewPrivileges=yes", "User=market-snapshot", "StrictHostKeyChecking=yes"):
            self.assertIn(line, text)


if __name__ == "__main__":
    unittest.main()
