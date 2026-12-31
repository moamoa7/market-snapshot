#!/bin/bash
# 서울 서버 설치·코드 갱신. 저장소를 받은 폴더에서: sudo bash server/install.sh
# 다시 실행하면 코드만 새로 넣고 키와 받은 자료는 그대로 둔다. 예약은 켜지 않는다(마지막 안내 참고).
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "sudo로 실행해 주세요."; exit 1; }
src=$(cd "$(dirname "$0")/.." && pwd)
code=/opt/market-snapshot state=/var/lib/market-snapshot conf=/etc/market-snapshot user=market-snapshot
for c in git ssh-keygen python3 systemctl; do command -v $c >/dev/null || { echo "$c 이(가) 없습니다."; exit 1; }; done
/usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo "/usr/bin/python3가 3.9보다 낮습니다."; exit 1; }

id -u $user >/dev/null 2>&1 || useradd --system --user-group --home-dir $state --no-create-home --shell /usr/sbin/nologin $user
install -d -m 755 $code $code/server
install -m 644 "$src/build_snapshot.py" "$src/lists.py" $code/
install -m 644 "$src/server/publish.py" "$src/server/known_hosts" $code/server/
install -d -m 700 -o $user -g $user $state $state/ssh
install -d -m 700 $conf

if [ ! -s $conf/env ]; then
  read -rsp '금융위 인증키(화면에 보이지 않음): ' key; echo
  [[ "$key" =~ ^[A-Za-z0-9%+/=_-]{20,}$ ]] || { echo "키 모양이 이상합니다. 다시 실행해 주세요."; exit 1; }
  (umask 077; printf 'DATA_GO_KR_KEY=%s\n' "$key" > $conf/env)
  unset key
fi
if [ ! -s $state/ssh/id_ed25519 ]; then
  ssh-keygen -q -t ed25519 -N '' -C market-snapshot-server -f $state/ssh/id_ed25519
  chown $user:$user $state/ssh/id_ed25519 $state/ssh/id_ed25519.pub
fi
# 시험 실행에서 받아 둔 일별 시세가 있으면 그대로 쓴다
if [ ! -d $state/prices ] && compgen -G "$src/.cache/prices/*.json.gz" >/dev/null; then
  install -d -m 700 -o $user -g $user $state/prices
  install -m 600 -o $user -g $user "$src"/.cache/prices/*.json.gz $state/prices/
  echo "받아 둔 일별 시세 $(ls $state/prices | wc -l)일치를 옮겼습니다."
fi
install -m 644 "$src/server/market-snapshot.service" "$src/server/market-snapshot.timer" /etc/systemd/system/
systemctl daemon-reload

cat <<MSG

설치했습니다. 아래 한 줄은 공개돼도 되는 공개키입니다.

$(cat $state/ssh/id_ed25519.pub)

1. GitHub market-snapshot > Settings > Deploy keys > Add deploy key에 위 줄을 넣고 'Allow write access'를 켭니다.
2. 한 번 돌려 봅니다:  sudo systemctl start market-snapshot; journalctl -u market-snapshot -n 15 --no-pager -o cat
3. '올림: 기준일 …'이 나오면 예약을 켭니다:  sudo systemctl enable --now market-snapshot.timer
MSG
