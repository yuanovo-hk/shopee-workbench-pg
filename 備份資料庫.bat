@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 備份 PostgreSQL 資料庫

for /f %%t in ('python -c "import time; print(time.strftime('%%Y%%m%%d_%%H%%M%%S'))"') do set TS=%%t
if not exist backups mkdir backups
set OUT=backups\shopee_finance_%TS%.sql

echo 正在備份 PostgreSQL 資料庫至 %OUT% ...
docker exec shopee-pg-v1 pg_dump -U shopee -d shopee_finance > "%OUT%"
if errorlevel 1 (
  echo [錯誤] 備份失敗，請確認 Docker 與 shopee-pg-v1 容器正在執行。
  del /q "%OUT%" >nul 2>&1
  pause
  exit /b 1
)
echo 備份完成：%CD%\%OUT%
echo （提醒：PDF／Excel 原件保存在 storage\attachments 資料夾，建議定期一起複製到 NAS。）
pause
