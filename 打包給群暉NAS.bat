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

echo [2/4] 準備目標資料夾並複製所有 Git 追蹤檔案、Compose 與 .git...
if exist "%DEST%" rmdir /s /q "%DEST%"
mkdir "%DEST%"
mkdir "%DEST%\initdb"
mkdir "%DEST%\pgdata"
mkdir "%DEST%\backups"
mkdir "%DEST%\storage"

python -B -c "import fnmatch, pathlib, shutil, subprocess, sys; src=pathlib.Path('.').resolve(); dst=pathlib.Path(sys.argv[1]).resolve(); pats=['*.py','*.html','*.json','*.sql','*.md','*.bat','VERSION','requirements.txt','Dockerfile','.dockerignore','.gitignore','.gitattributes','docker-compose.yml','docker-compose.local.yml','docker-compose.nas.yml']; excl={'config.local.json'}; names=set(); [names.add(p.name) for pat in pats for p in src.glob(pat) if p.is_file() and p.name not in excl and not fnmatch.fnmatch(p.name, '工作總結_*.md')]; r=subprocess.run(['git','ls-files','-z'], capture_output=True); [names.add(x.decode('utf-8','replace')) for x in (r.stdout.split(b'\0') if r.returncode==0 else []) if x]; files=[n for n in sorted(names) if (src/n).is_file()]; [(dst/n).parent.mkdir(parents=True, exist_ok=True) for n in files]; [shutil.copy2(src/n, dst/n) for n in files]; print(f'  已複製 {len(files)} 個專案檔案')" "%DEST%"
if errorlevel 1 (
  echo [錯誤] 複製專案檔案失敗！
  pause
  exit /b 1
)
if exist ".git" (
  robocopy "%CD%\.git" "%DEST%\.git" /E /NFL /NDL /NJH /NJS /NC /NS >nul
  if errorlevel 8 (
    echo [錯誤] 複製 .git 資料夾失敗！
    pause
    exit /b 1
  )
)
if exist "static" (
  robocopy "%CD%\static" "%DEST%\static" /E /NFL /NDL /NJH /NJS /NC /NS >nul
  if errorlevel 8 (
    echo [錯誤] 複製 static 資料夾失敗！
    pause
    exit /b 1
  )
)

echo [3/4] 匯出目前完整的 PostgreSQL 資料庫（群暉首次啟動將自動匯入）...
python -B -c "import pathlib, subprocess, sys; r=subprocess.run(['docker','exec','shopee-pg-v1','pg_dump','-U','shopee','-d','shopee_finance','--encoding=UTF8','--no-owner','--no-privileges'], capture_output=True, check=True); data=r.stdout; assert len(data)>10000 and not data.startswith(b'\xef\xbb\xbf'), f'invalid pg_dump size={len(data)}'; out=pathlib.Path(sys.argv[1]); out.write_bytes(data); print(f'  已匯出 {out} ({len(data):,} bytes, UTF-8 無 BOM)')" "%DEST%\initdb\01_shopee_finance.sql"
if errorlevel 1 (
  echo [錯誤] 資料庫匯出失敗！
  pause
  exit /b 1
)

echo [4/4] 複製原件檔案庫 storage\（PDF 與 Excel 原件）...
robocopy "%CD%\storage" "%DEST%\storage" /E /NFL /NDL /NJH /NJS /NC /NS >nul
if errorlevel 8 (
  echo [錯誤] 複製 storage 資料夾失敗！
  pause
  exit /b 1
)

echo.
echo ============================================
echo   打包完成！
echo ============================================
echo 請將以下資料夾內的全部檔案上傳到群暉 NAS 的 /docker/shopee-workbench/ ：
echo   %DEST%
echo.
echo （docker-compose.yml 已是完整群暉設定；即使上傳時略過隱藏的 .git，
echo   日後在網頁點「檢查更新 → 立即更新」也會自動重建 Git 並平滑更新！）
explorer "%DEST%"
pause
