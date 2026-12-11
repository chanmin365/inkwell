# api·worker 공용 이미지(시작 명령만 다름). tesseract 한·영 OCR 포함, 문서 매크로·코드는 실행하지 않는다.
FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/src
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-kor tesseract-ocr-eng fonts-noto-cjk \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# 공고 링크: 화면에 그려져야 보이는 이미지형 공고를 맥 안에서 열어 캡처(2026-12-07 사용자 승인). 브라우저는 공용 경로에 설치
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN playwright install-deps chromium && playwright install chromium && chmod -R a+rx /ms-playwright && rm -rf /var/lib/apt/lists/*
COPY src ./src
COPY tests ./tests
COPY scripts ./scripts
RUN useradd -m -u 1000 inkwell && mkdir -p /data /temp /secrets && chown -R inkwell /data /temp /secrets && chmod 700 /secrets
USER inkwell
CMD ["python", "-m", "inkwell.adapters.http.app"]
