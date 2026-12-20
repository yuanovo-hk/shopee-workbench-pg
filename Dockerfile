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
    && git config --global --add safe.directory /app

# 先安裝 Python 套件
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# 複製應用程式碼（群暉實際運行時會掛載 .:/app 以支援一鍵拉取更新）
COPY *.py *.html *.json *.sql VERSION /app/

RUN mkdir -p /app/storage/attachments /app/storage/uploads /app/storage/open_cache

EXPOSE 8766

CMD ["python", "-B", "workbench_server.py"]
