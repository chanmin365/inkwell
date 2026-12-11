# INKWELL 내 자료실

노트북에서 Docker Compose로 실행하는 개인 자료 검색엔진이에요. 파일을 넣으면 원본을 보관하고, 원문 위치(PDF 쪽·시트 셀·슬라이드·문단·행)까지 찾아 줘요.
기준 문서는 `../PRD.md`·`../SRS.md`(v1.5)와 설계서 2판이에요. 결과표는 [RESULTS.md](RESULTS.md)에 있어요.

## 1. 처음 실행

**미리 필요한 것**
- Docker Desktop
- 맥에서 도는 gpt-oss. 아래는 Ollama 기준이에요.

```bash
# (1) 맥에서 로컬 AI 준비 — 최초 1회만 내려받기(gpt-oss:20b 약 13GB, bge-m3 약 1.2GB). 이후 인터넷 없이 동작
ollama pull gpt-oss:20b
ollama pull bge-m3          # 의미 검색용 임베딩 모델(gpt-oss는 임베딩을 만들지 못함)
ollama serve                # 이미 앱으로 실행 중이면 생략

# (2) 자료실 실행
cd gift-funding
cp .env.example .env        # LM Studio를 쓰면 AI_BASE_URL을 http://host.docker.internal:1234/v1 로, 모델 이름도 맞게
docker compose up -d --build
```

브라우저에서 **http://localhost:8080** 을 열어요(127.0.0.1에만 열려 있어요).

- **최초 빌드:** 이미지 내려받기와 빌드에 약 1.5GB, 몇 분이 걸려요. 여기에는 python·node·nginx와 tesseract 한국어 OCR이 들어 있어요.
- **외부 연결:** API 키나 외부 계정은 필요 없어요.
- **AI 상태:** 모델이 아직 준비되지 않았으면 왼쪽 위에 ‘로컬 AI 미준비’가 표시돼요. 이 상태에서도 원본 저장, 이미 색인된 자료의 검색, 원문 열기는 그대로 돼요. AI가 필요한 단계는 대기했다가 모델이 준비되면 중복 없이 다시 이어서 처리해요.
- **임베딩 모델이 없을 때:** 정확 검색만 동작하고 ‘의미 검색 일시 중지’로 표시돼요.

중지는 `docker compose down`이에요. 자료는 `data` 볼륨에 남아요.

## 2. 첫 파일 넣고 원문 위치 찾기

1. 카메라에 파일을 끌어다 놓거나 오른쪽 위 **파일 넣기**를 눌러요. 왼쪽 위 줄에 ‘원본 보관됨 → 처리 중 → 완료’가 표시돼요.
   - 글이나 링크는 카메라 아래 **텍스트·링크**로 넣어요.
   - 이미지는 화면에 붙여넣어도 돼요.
2. 처리가 끝나면 아래 필름통 독에 통이 생겨요. 아직 주제가 둘 이상 겹치지 않은 자료는 ‘미분류’ 통에 들어가요.
3. 위 검색창에 파일 안의 문구를 쳐요(예: `무선 마이크`). 결과 카드의 밑줄 위치(예: `음향!A8:D8`, `p.2`)를 누르면 **그 버전의 그 위치**가 강조된 원문이 열려요.
4. 필름통을 열면 카메라 슬롯에서 필름이 내려와요.
   - **넘기기:** 왼쪽으로 끌면 펼치고 오른쪽으로 끌면 감아요. ←/→ 키와 휠은 한 컷씩 움직여요.
   - **열기:** 컷을 누르면 선택되고, 다시 누르거나 Enter를 누르면 원문이 열려요.
   - **닫기:** Esc는 한 단계씩 닫아요.

자연어 요청 예시는 다음과 같아요.
- `학교 축제에서 내가 만든 파일만 모아줘`: 목적 통을 만들고, 근거 링크와 되돌리기를 같이 보여줘요.
- `무선 마이크 찾아줘`: 결과만 보여줘요.
- 결과에서 쓸 수 있는 버튼은 `검색 결과 모으기`, `이 요청 저장`이에요.

공고 맞춤은 위 메뉴의 **공고 맞춤**에 공고를 붙여넣으면 돼요. 공고는 저장하지 않고, 1시간 뒤나 창을 닫으면 지워져요.

## 3. 백업과 복원

```bash
./scripts/backup.sh                       # backups/<시각>/ 에 DB 스냅샷 + 원본 + sha256 매니페스트
./scripts/restore.sh backups/<시각>       # 해시 검증 → 빈 별도 폴더에 풀기 → 교체
```

- **백업 중 처리:** 백업하는 동안 worker를 잠시 멈춰서 쓰기와 정리 작업을 중지해요.
- **백업에 넣지 않는 것:** 임시 검색 입력, 저장하지 않은 공고와 그 분석 결과, 모델 파일, 캐시예요. 공고 매칭 실행 기록은 세션 ID만 남겨요.
- **복원:** 서비스를 켜 둔 채 해시를 먼저 검증해서, 손상된 백업이면 아무것도 멈추지 않고 끝나요. 복원 중 실패해도 지금 자료실을 그대로 두고, 성공이든 실패든 마지막에 서비스를 다시 켜고 health를 확인해요. 교체할 때 기존 자료는 지우지 않고 볼륨 안 `before-restore-<시각>` 폴더로 옮겨 둬요.
- **복원 후:** **처리함 › 로컬 AI**에서 모델 상태를 다시 확인해 주세요.
- **영구 삭제와 백업:** 휴지통에서 영구 삭제해도, 그 전에 만든 백업에는 과거 사본이 남아 있어요.

## 4. 구성

| 서비스 | 하는 일 |
|---|---|
| web | React+TypeScript 정적 화면(nginx). `/api`를 같은 출처로 api에 넘김. Three.js(r158)를 이미지에 포함 |
| api | Starlette(FastAPI의 기반) HTTP API. 업로드 스트리밍, 원본·근거 조회, 편집, 검색, 요청 접수. 모델을 직접 부르지 않음 |
| worker | 형식별 파서·OCR·임베딩·로컬 AI 호출, 작업 임대·재시도, 요청 실행 |
| 볼륨 `data` | SQLite DB(WAL) + 내용 해시로 이름 붙인 원본(`originals/ab/cd/<sha256>`) — 백업 대상 |
| 볼륨 `temp` | 캡처 검색 입력·공고 분석(temp.db, TTL 1시간) — 백업 제외 |
| 맥의 gpt-oss | `AI_BASE_URL`(OpenAI 호환 API). worker만 호출 |

**설계서와 다르게 결정한 것**(SRS 1절의 ‘스택 교체 허용’ 범위이고 되돌릴 수 있는 결정이에요)

- **DB:** PostgreSQL+pgvector 대신 SQLite를 써요. 단일 사용자 노트북 서비스이고, 이 저장소의 시험 환경에서 실제로 돌려볼 수 있어서예요. 설계서의 규칙은 다음처럼 옮겼어요.
  - `SELECT … FOR UPDATE` → `BEGIN IMMEDIATE`
  - 소속 삽입 거부 트리거는 같은 의미로 구현
  - 벡터 검색 → numpy 코사인
- **API:** FastAPI 대신 Starlette를 써요.
- **로컬 AI:** Compose 내부 `ai` 컨테이너 대신 맥에서 도는 gpt-oss를 연결해요(사용자 결정). Docker 안에서는 맥 GPU를 못 쓰기 때문이에요.
- **저장소 포트:** 테이블별로 나누지 않았어요. SQL을 받는 UnitOfWork 포트 하나로 단순화했고, 유스케이스 시험은 실제 SQLite(임시 파일)로 해요.

**형식 지원**

| 형식 | 지원 범위 |
|---|---|
| PDF | 텍스트 페이지를 추출하고, 글자 없는 페이지만 OCR 해요 |
| 이미지 | OCR과 시각 특징(dHash와 색)을 써요 |
| DOCX, PPTX, XLSX, CSV | XLSX는 수식과 표시값을 구분해요. CSV는 UTF-8과 CP949를 읽어요 |
| HWPX | 지원해요 |
| HWP 5.0 | olefile로 읽어요. 암호 걸린 파일은 ‘보완 필요’로 표시해요 |
| TXT, MD, 카톡 문장, 코드 | 행 번호를 보존하고, 코드는 실행하지 않아요 |
| 링크 | 저장 시점 사본을 남겨요. 내부 주소로는 수집하지 않아요 |
| VTT, SRT | 지원해요 |
| 구형 DOC, XLS, PPT, HWP 3.x | 원본만 보관하고 ‘지원 범위 밖’으로 표시해요 |

## 5. 개발과 시험

```bash
cd backend && python -m pytest -q              # 도메인·유스케이스·HTTP·실제 형식(tesseract 필요) 시험
python tests/fixtures/build.py ./fx             # 합성 검수 자료(실제 XLSX·PDF·PPTX·HWPX·PNG…) 만들기
python scripts/dev_server.py --seed             # 개발 도구: 모의 AI로 화면 확인(제품 기본 실행 아님)
python tests/e2e/ui_check.py http://localhost:8765 /tmp/ui   # 브라우저 확인(Playwright)
python scripts/bench_search.py /tmp/bench       # M02 검색 지연 측정
cd ../frontend && npm install && npm test && npm run typecheck && npm run build
```
