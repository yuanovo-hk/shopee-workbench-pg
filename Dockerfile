FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Taipei \
    SHOPEE_BIND_HOST=0.0.0.0

WORKDIR /app

# 安裝 git 以支援網頁內一鍵「檢查更新 → 立即更新」
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory '*'

# 先安裝 Python 套件
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --default-timeout=100 -r /app/requirements.txt

# 複製應用程式碼（群暉實際運行時會掛載 .:/app 以支援一鍵拉取更新）
COPY *.py *.html *.json *.sql VERSION /app/
COPY static /app/static

RUN mkdir -p /app/storage/attachments /app/storage/uploads /app/storage/open_cache

EXPOSE 8766

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8766/health', timeout=4)"]

CMD ["python", "-B", "workbench_server.py"]
