"""서울 서버에서 하루 몇 번 도는 실행 파일: 스냅샷을 만들어 data/latest.json 하나만 GitHub에 올린다.

금융위 키는 만들기에만 쓰고, git을 부르기 전에 환경에서 지운다. 올리는 저장소는 자료를 싣는 통로일 뿐이며
거기 있는 코드는 실행하지 않는다(실행 코드는 /opt/market-snapshot, install.sh로만 바뀐다).
"""
import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import build_snapshot as bs  # noqa: E402
import lists  # noqa: E402

REPO = "git@github.com:moamoa7/market-snapshot.git"
DATA = "data/latest.json"
PUSH_TRIES = 3


def git(folder, *args, check=True):
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "GIT_SSH_COMMAND") if k in os.environ}
    r = subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, timeout=180, env={**env, "GIT_TERMINAL_PROMPT": "0"})
    if check and r.returncode:
        raise bs.SnapshotError(f"git {args[0]} 실패: {(r.stderr or r.stdout).strip()[-300:]}")
    return r


def same(a, b):
    """만든 시각만 다르면 같은 자료로 본다."""
    return {**a, "generated_at": ""} == {**b, "generated_at": ""}


def upload(new_path, folder, repo=REPO):
    """새 자료면 올리고 True, 이미 같은 자료가 있으면 False."""
    new = bs.read_checked(new_path)
    if not os.path.isdir(os.path.join(folder, ".git")):
        shutil.rmtree(folder, ignore_errors=True)
        os.makedirs(folder)
        git(folder, "init", "-q", "-b", "main")
        git(folder, "remote", "add", "origin", repo)
    for n in range(PUSH_TRIES):
        git(folder, "fetch", "-q", "--depth", "1", "origin", "main")
        git(folder, "checkout", "-q", "-f", "-B", "main", "FETCH_HEAD")
        git(folder, "clean", "-q", "-ffdx")
        target = os.path.join(folder, DATA)
        try:
            old = bs.read_checked(target)
        except (OSError, ValueError, bs.SnapshotError, lists.ListError):
            old = None                          # 처음이거나 형식이 바뀐 옛 자료
        if old and same(old, new):
            return False
        if old and old["basis_date"] > new["basis_date"]:
            raise bs.SnapshotError(f"올라가 있는 자료({old['basis_date']})가 더 새것이라 올리지 않습니다.")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(new_path, target)
        git(folder, "add", "-f", DATA)
        git(folder, "-c", "user.name=market-snapshot-server", "-c", "user.email=market-snapshot@users.noreply.github.com",
            "commit", "-q", "-m", f"자료 {new['basis_date']}")
        if git(folder, "push", "-q", "origin", "HEAD:main", check=n == PUSH_TRIES - 1).returncode == 0:
            return True
    return False


def main(state=None, repo=REPO):
    state = state or os.environ.get("STATE_DIRECTORY") or os.path.expanduser("~/market-snapshot-state")
    out = os.path.join(state, "latest.json")
    rc = bs.main(["--out", out + ".new", "--cache", os.path.join(state, "prices")])
    os.environ.pop("DATA_GO_KR_KEY", None)
    if rc:
        return rc
    os.replace(out + ".new", out)
    try:
        done = upload(out, os.path.join(state, "repo"), repo)
    except (bs.SnapshotError, lists.ListError, subprocess.TimeoutExpired, OSError) as exc:
        text = "git 시간 초과" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
        print(f"올리지 못함: {text}", file=sys.stderr)
        return 1
    with open(out, encoding="utf-8") as f:
        basis = json.load(f)["basis_date"]
    print(f"올림: 기준일 {basis}" if done else f"새 자료 없음: 기준일 {basis} 그대로")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    sys.exit(main())
