# 국내 시장 공개 스냅샷

금융위원회 공공데이터로 만든 국내 주식 순위·조건 목록과 시장 폭을 하루 한 번 JSON으로 배포합니다. 기준일 종가이며 실시간 시세가 아닙니다.

- 자료: `https://<계정>.github.io/<저장소>/latest.json` / 미리보기: 같은 주소의 첫 화면
- 갱신: 평일 14:07(KST), 늦게 올라오는 날을 위해 16:07·19:07에 한 번 더 확인. 금융위 자료가 다음 영업일 13시 이후에 올라오므로 보통 직전 거래일 종가입니다.

## 출처

본 자료는 금융위원회가 공공데이터포털에서 **공공누리 제1유형(출처표시)**으로 개방한 [금융위원회_주식시세정보](https://www.data.go.kr/data/15094808/openapi.do)와 [금융위원회_지수시세정보](https://www.data.go.kr/data/15094807/openapi.do)를 가공해 만들었습니다. 이용 조건은 2026-12-31에 확인했습니다. 조건이 바뀌면 배포를 멈추고 다시 확인합니다.

## 담긴 것 (`schema` 1)

- `basis_date`, `generated_at`, `source`, `notice`
- `markets.KOSPI|KOSDAQ`
  - `index`: 종가, 등락률, 52주 고점(장중)과 날짜, 고점 대비 %, RSI(14)
  - `breadth`: 상승·보합·하락·거래 없음 종목 수(우선주·스팩 포함 전체 상장 종목)
  - `rankings.value|up|turnover`: 거래대금·상승률·회전율 상위 50개(우선주·스팩·거래 없는 종목 제외, 아래 목록도 같음)
  - `periods.1w|1mo.value|up`: 최근 5·20거래일 거래대금 합계(`value_won`)와 기간 등락률(`period_change_pct`) 상위 50개. `change_pct`는 당일 등락률이다. 기간 중 상장했거나 가격을 보정할 수 없으면 `period_change_pct`가 `null`이고 상승 순위에서 빠진다
  - `leaders`: 주도주 후보. 당일 +15%↑, 또는 +10%↑이면서 거래대금 1,000억↑(상장 첫날·리츠 제외). 화면에서 세 조건으로 다시 거른다
- `lists` (코스피·코스닥 합친 목록. `candidates` 후보 수, `excluded_adjust` 가격을 보정할 수 없어 뺀 수, `items`)
  - `aligned`: 거래대금 상위 500 중 `kind` 정배열(5>10>20>60일선)·`pre_aligned` 정배열 직전(5>60>20일선), 종가가 20일선 위. `group`은 pullback 눌림 구간 / trend 추세 유지 / overheat 과열(20일선 +10% 초과) / broken 이탈
  - `ma200_dir`: 200일선 방향 `상승`/`하락`/`횡보`. 지금 200일선과 20거래일 전 200일선의 변화율(%)을 소수 첫째 자리에서 사사오입해 0.0이면 횡보. 보정한 가격으로 계산하며, 봉이 220개 미만이거나 그 안에 보정할 수 없는 급변이 있으면 `null`
  - `ref_candle`: 거래대금 상위 500(리츠 제외) 중 최근 20거래일에 양봉·+15%↑·거래대금 500억↑·거래량 직전 20일 평균 5배↑ 봉이 나온 종목. `status`는 breakout 돌파 / sideways 대기 / pullback 눌림 / broken 이탈
  - `drawdown`: 시총 상위 200 중 52주 고점 대비 -30% 이하 또는 RSI 30 이하. 코스피 대비 5·10·15%p는 화면에서 거른다. 저점 판정이 아니다
- `adjustments`: 52주 안에 기준가가 바뀐 날(`code, date, ratio, change_pct`). 수정주가가 아닌 다른 일봉을 맞출 때 `date` 전 가격에 `ratio`를 곱한다. `change_pct`는 그날 공식 등락률
- `price_note`: 가격 조정 안내

2단계 항목은 모두 더해진 것이라 `schema`는 1 그대로이고, 1단계만 읽던 앱은 고치지 않아도 됩니다.

### 가격 조정(액면분할·병합·무상증자·권리락) 보정

금융위 시세는 수정주가가 아니다. 거래소 등락률(`fltRt`)은 그날 기준가로 계산되므로, 종가와 등락률에서 기준가를 되살려 과거 가격을 맞춘다(`lists.adjust`).

- 전일 종가로 직접 계산한 등락률과 `fltRt`가 0.5%p 이상 다르면 기준가가 바뀐 날이다. 그 전 가격에 `기준가 ÷ 전일 종가`를 곱하고 거래량은 나눈다. 거래대금은 그대로다. 해당 종목은 `adjusted: true`이고 이름은 서버 로그에 남는다
- 보정은 계산에 쓰는 구간(정배열 60일, 기준봉 40일, 낙폭 260일, 기간 순위 5·20일) 안에서만 한다
- 하루 ±30.5%를 넘는 변화가 `fltRt`로 설명되지 않으면 보정하지 않고 뺀다(`excluded_adjust`)
- 보정·제외가 후보의 30%를 넘으면 자료나 전제가 잘못된 것으로 보고 배포하지 않는다
- 한계: 인적분할·감자 재상장은 첫날 시초가가 기준가라, 거래 정지 전 가격과의 차이를 모두 조정으로 본다. 현금배당과 0.5%p보다 작은 권리락은 반영하지 않는다
- 근거: 2026-12-31 첫 실행에서 걸린 8종목이 모두 실제 분할·병합·무상증자·인적분할이었고, LS ELECTRIC 거래 재개일(4/13) 등락률 13.71%는 분할 기준가 15만 7,600원과 맞았다

### 지난 시세 보관

약 52주치 일별 시세를 서버의 `/var/lib/market-snapshot/prices`에 두고 매번 최근 3일만 다시 받는다. 첫 실행은 780번 안팎(개발계정 하루 한도 10,000번)을 부른다. 연결이 끊기거나 5xx가 오면 1→2→4→8→16초 쉬며 6번까지 시도하고, 요청은 0.15초 이상 띄워 동시에 2개까지만 보낸다. 45분이 지나면 스스로 멈춘다. 중간에 멈춰도 받은 만큼 남아 다음 실행이 이어받는다. 하루라도 비면 올리지 않는다.

회전율 = 거래량 / 상장주식수. 거래량·거래대금은 한국거래소 거래만 포함합니다. 정리매매처럼 가격제한폭이 없는 종목도 자료에 표시가 없어 상승 순위에 나올 수 있습니다.

## 구조

1. **서울 서버**(`server/`): 금융위 API로 `latest.json`을 만들고, 자료가 바뀌었을 때만 이 저장소의 `data/latest.json` 하나를 커밋해 올린다.
2. **GitHub Actions**: 올라온 파일을 `--check`로 다시 검사하고 Pages에 배포만 한다. 금융위 API를 부르지 않고 비밀값도 쓰지 않는다.

GitHub 서버에서 직접 받던 방식은 2026-12-31에 바꿨다. 금융위 API가 실행마다 되다 말다 했다(같은 날 성공 1번, 도중 끊김 1번, 첫 호출부터 무응답 1번). 서울 서버에서는 연결이 안정적이었다.

## 서버 설치

공공데이터포털에서 위 두 API를 활용신청하고, 저장소 Settings > Pages > Source를 **GitHub Actions**로 둔 뒤 서버에서 실행한다(systemd, Python 3.9 이상).

```bash
git clone https://github.com/moamoa7/market-snapshot ~/market-snapshot   # 이미 있으면 git pull
cd ~/market-snapshot && sudo bash server/install.sh
```

안내에 나온 공개키를 Settings > Deploy keys에 **Allow write access**로 넣고, 한 번 돌려 본 다음 예약을 켠다.

```bash
sudo systemctl start market-snapshot; journalctl -u market-snapshot -n 15 --no-pager -o cat
sudo systemctl enable --now market-snapshot.timer
```

- 코드 갱신: `git pull` 뒤 `sudo bash server/install.sh`를 다시 실행한다(키와 받은 자료는 유지). 서버는 GitHub의 코드를 저절로 가져와 실행하지 않는다.
- 키 바꾸기: `sudo rm /etc/market-snapshot/env` 뒤 `install.sh`를 다시 실행한다.
- 끄기: `sudo systemctl disable --now market-snapshot.timer`

## 안전 규칙

- 금융위 API 말고 다른 자료를 읽지 않습니다. 증권사·포털 시세, 계좌, 관심종목, 신호 기록을 이 저장소에 넣지 않습니다.
- 서버 작업은 전용 계정 `market-snapshot`으로 돌고 `/home`을 볼 수 없다(`ProtectHome`). 같은 서버의 `stock-analyzer`, 계좌, 토스·키움 키, `signal_log`를 읽지 못한다. 메모리는 400MB까지만 쓴다.
- 금융위 키는 서버의 `/etc/market-snapshot/env`(root만 읽음)에만 둔다. git을 부르기 전에 환경에서 지우고, 로그와 오류 문구에 키와 요청 주소를 남기지 않는다.
- 배포 키는 이 저장소에만 쓸 수 있다. 다만 쓰기 권한이라 새어 나가면 이 저장소의 코드와 공개 자료를 바꿀 수 있으므로, 의심되면 Deploy keys에서 바로 지운다.
- `check()`가 허용한 항목 말고 하나라도 더 있거나 값이 이상하면 배포하지 않습니다. 서버와 GitHub에서 두 번 검사하며, 걸리면 직전 정상 화면이 그대로 남습니다.
- 기준일이 멈췄다면 서버에서 `journalctl -u market-snapshot -n 30 -o cat`을 본다. 올리기가 됐는데 화면이 그대로면 Actions 화면을 본다.

공유 앱에서 읽는 예시는 `client/public_snapshot.py`에 있습니다. 테스트: `python3 -m unittest discover -s tests`
