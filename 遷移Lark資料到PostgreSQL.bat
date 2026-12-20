@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 搬遷 Lark 資料至 PostgreSQL

echo ============================================
echo   Lark Base → 本機 PostgreSQL 資料搬遷工具
echo ============================================
echo.
echo 此工具只會「讀取」Lark 資料並寫入本機 PostgreSQL，
echo 絕不會修改或刪除任何 Lark 資料與舊專案檔案。
echo.

docker exec shopee-pg-v1 pg_isready -U shopee -d shopee_finance >nul 2>&1
if errorlevel 1 (
  echo PostgreSQL 尚未啟動，正在啟動容器...
  docker compose up -d
  timeout /t 4 /nobreak >nul
)

set /p DL="是否一併從 Lark 下載尚未快取的 PDF/Excel 原件？(y/n，預設 n) "
if /i "%DL%"=="y" (
  python -B -X utf8 migrate_from_lark.py --with-attachments
) else (
  python -B -X utf8 migrate_from_lark.py
)

echo.
pause
