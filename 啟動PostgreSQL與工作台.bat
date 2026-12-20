@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 蝦皮帳務工作台（PostgreSQL 內網版）

echo ============================================
echo    蝦皮帳務工作台（PostgreSQL 內網版）啟動
echo ============================================
echo.

echo [1/3] 檢查 Docker 與啟動 PostgreSQL 資料庫...
docker info >nul 2>&1
if errorlevel 1 (
  echo.
  echo [提示] 偵測到 Docker Desktop 尚未啟動，請先開啟 Docker Desktop，
  echo        等左下角顯示 Engine running 後，再重新執行本檔案。
  echo.
  pause
  exit /b 1
)

docker compose -f docker-compose.local.yml up -d
if errorlevel 1 (
  echo [錯誤] 啟動 PostgreSQL 容器失敗，請檢查上方訊息。
  pause
  exit /b 1
)

echo 等待 PostgreSQL 就緒...
set READY=0
for /L %%i in (1,1,30) do (
  docker exec shopee-pg-v1 pg_isready -U shopee -d shopee_finance >nul 2>&1
  if not errorlevel 1 (
    set READY=1
    goto :pg_ok
  )
  timeout /t 1 /nobreak >nul
)

:pg_ok
if "%READY%"=="0" (
  echo [錯誤] PostgreSQL 啟動逾時，請查看 docker logs shopee-pg-v1
  pause
  exit /b 1
)
echo   PostgreSQL 已就緒（僅限本機 127.0.0.1:5433）
echo.

echo [2/3] 檢查連接埠 8766...
for /f %%a in ('python -c "import re,subprocess; out=subprocess.check_output('netstat -ano',shell=True,text=True,errors='replace'); print('\n'.join(sorted({m.group(1) for l in out.splitlines() for m in [re.search(r':8766\s+\S+\s+LISTENING\s+(\d+)',l)] if m})))" 2^>nul') do (
  echo   釋放舊實例 PID %%a
  taskkill /F /PID %%a >nul 2>&1
)

echo [3/3] 啟動工作台服務（支援本機與公司內網連線）...
echo 關閉本視窗即停止工作台網頁服務（資料庫容器會持續留在背景保護資料）。
echo 若其他內網電腦連不上，請先以系統管理員執行一次「開放內網防火牆.bat」。
echo.

start "" /b python -c "import time,urllib.request,webbrowser; u='http://127.0.0.1:8766'; ok=lambda: urllib.request.urlopen(u+'/health',timeout=1).status==200; exec('for _ in range(30):\n try:\n  if ok(): break\n except Exception: pass\n time.sleep(0.4)'); webbrowser.open(u)"

python -B workbench_server.py

echo.
echo 服務已停止，按任意鍵關閉視窗...
pause >nul
