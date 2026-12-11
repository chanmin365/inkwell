# 로컬 임베더(의미 검색). Ollama 없이 BAAI/bge-m3 공식 ONNX를 컨테이너 안에서 실행한다. 모델은 빌드 때 고정 커밋·sha256으로 받아 둔다.
FROM python:3.12-slim
RUN pip install --no-cache-dir onnxruntime==1.20.1 tokenizers==0.21.0 numpy==2.2.6
COPY fetch.py /app/fetch.py
RUN python /app/fetch.py /models && chmod -R a+rX /models
COPY server.py /app/server.py
USER nobody
EXPOSE 8100
HEALTHCHECK --interval=10s --timeout=5s --retries=30 CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8100/info',timeout=4)"
CMD ["python", "/app/server.py"]
