#!/usr/bin/env bash
# 백업: worker를 잠시 멈춰 쓰기·정리 작업을 중지하고 DB 스냅샷 + 참조 원본 + sha256 매니페스트를 ./backups/<시각>에 만든다.
# 실패해도 worker는 반드시 다시 켠다.
set -uo pipefail
cd "$(dirname "$0")/.."
name=${1:-$(date +%Y%m%d-%H%M%S)}; mkdir -p backups
docker compose stop worker
trap 'docker compose start worker >/dev/null' EXIT
if docker compose run --rm --no-deps -v "$PWD/backups:/backups" --user root api python -m inkwell.ops.cli backup --data /data --out "/backups/$name"; then
  echo "백업 완료: backups/$name (임시 검색 입력·저장하지 않은 공고·모델 파일은 포함하지 않음)"
else
  echo "백업 실패: 자료실은 그대로예요"; exit 1
fi
