#!/usr/bin/env bash
# 복원: (1) 서비스가 켜진 채 매니페스트 해시를 먼저 검증 → 손상이면 아무것도 멈추지 않고 종료
#       (2) 서비스를 멈추고 빈 별도 폴더에 푼 뒤 다시 검증하고 교체
#       (3) 성공·실패와 상관없이 마지막에 서비스를 다시 켜고 health를 확인한다(trap)
# 기존 자료는 지우지 않고 data 볼륨 안 before-restore-<시각> 폴더로 옮겨 둔다.
set -uo pipefail
cd "$(dirname "$0")/.."
src=${1:?사용법: scripts/restore.sh backups/<폴더>}
[ -d "$src" ] || { echo "백업 폴더가 없어요: $src"; exit 1; }
abs=$(cd "$src" && pwd)
run() { docker compose run --rm --no-deps -v "$abs:/restore:ro" --user root api python -m inkwell.ops.cli "$@"; }

echo "1/3 백업 검증 중(서비스는 계속 켜져 있어요)…"
if ! run verify --backup /restore; then
  echo "복원 중단: 백업이 손상됐어요. 지금 자료실과 서비스는 그대로예요."; exit 1
fi

restarted=0
bring_up() {
  [ "$restarted" = 1 ] && return; restarted=1
  echo "3/3 서비스 다시 켜는 중…"
  docker compose up -d >/dev/null
  for i in $(seq 1 30); do
    if docker compose exec -T api python -c "import urllib.request as u;u.urlopen(u.Request('http://localhost:8000/api/v1/health',headers={'Host':'localhost'}))" >/dev/null 2>&1; then
      echo "서비스가 다시 열렸어요 · http://localhost:${WEB_PORT:-8080}"; return; fi
    sleep 2
  done
  echo "경고: 서비스 health 확인 실패 — docker compose logs api 를 확인해 주세요"
}
trap bring_up EXIT

echo "2/3 서비스 멈추고 복원 중…"
docker compose stop api worker web >/dev/null
if run restore --backup /restore --data /data; then
  docker compose run --rm --no-deps --user root api chown -R 1000 /data >/dev/null
  echo "복원 완료 · 처리함 > 로컬 AI 상태를 다시 확인해 주세요"
else
  echo "복원 실패: 지금 자료실을 그대로 두었어요"; bring_up; exit 1
fi
