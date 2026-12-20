@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 打包蝦皮帳務工作台給群暉 Synology NAS

set DEST=E:\workbuddy\shopee_nas_deploy

echo ============================================
echo   打包蝦皮帳務工作台給群暉 Synology NAS
echo ============================================
echo 輸出資料夾：%DEST%
echo.

echo [1/4] 檢查本機 PostgreSQL 容器...
docker exec shopee-pg-v1 pg_isready -U shopee -d shopee_finance >nul 2>&1
if errorlevel 1 (
  echo [錯誤] 偵測不到執行中的 shopee-pg-v1 容器，請先啟動 Docker 與工作台資料庫。
  pause
  exit /b 1
)

echo [2/4] 準備目標資料夾並複製程式、Git 設定與檔案...
if exist "%DEST%" rmdir /s /q "%DEST%"
mkdir "%DEST%"
mkdir "%DEST%\initdb"
mkdir "%DEST%\pgdata"
mkdir "%DEST%\backups"
mkdir "%DEST%\storage"

copy /y "*.py" "%DEST%\" >nul
copy /y "*.html" "%DEST%\" >nul
copy /y "*.json" "%DEST%\" >nul
copy /y "*.sql" "%DEST%\" >nul
copy /y "VERSION" "%DEST%\" >nul
copy /y "requirements.txt" "%DEST%\" >nul
copy /y "Dockerfile" "%DEST%\" >nul
copy /y ".dockerignore" "%DEST%\" >nul
copy /y ".gitignore" "%DEST%\" >nul
copy /y "docker-compose.nas.yml" "%DEST%\docker-compose.yml" >nul
copy /y "群暉NAS部署指南.md" "%DEST%\" >nul
if exist ".git" (
  robocopy "%CD%\.git" "%DEST%\.git" /E /NFL /NDL /NJH /NJS /NC /NS >nul
)

echo [3/4] 匯出目前完整的 PostgreSQL 資料庫（群暉首次啟動將自動匯入）...
docker exec shopee-pg-v1 pg_dump -U shopee -d shopee_finance > "%DEST%\initdb\01_shopee_finance.sql"
if errorlevel 1 (
  echo [錯誤] 資料庫匯出失敗！
  pause
  exit /b 1
)

echo [4/4] 複製原件檔案庫 storage\（PDF 與 Excel 原件）...
robocopy "%CD%\storage" "%DEST%\storage" /E /NFL /NDL /NJH /NJS /NC /NS >nul
if %errorlevel% GEQ 8 (
  echo [錯誤] 複製 storage 資料夾失敗（robocopy code %errorlevel%）！
  pause
  exit /b 1
)

echo.
echo ============================================
echo   打包完成！
echo ============================================
echo 請將以下資料夾內的全部檔案（含隱藏的 .git 資料夾）上傳到群暉 NAS 的 /docker/shopee-workbench/ ：
echo   %DEST%
echo.
echo 群暉啟動後，日後只要點網頁左下角「檢查更新 → 立即更新」即可自動從 GitHub 更新！
explorer "%DEST%"
pause
