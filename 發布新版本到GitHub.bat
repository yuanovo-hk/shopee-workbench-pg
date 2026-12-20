@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 蝦皮帳務工作台（PostgreSQL 版）- 發布新版本到 GitHub

python -B -c "import os, pathlib, re, subprocess, sys, urllib.request; env=dict(os.environ); px=urllib.request.getproxies(); ph=px.get('https') or px.get('http'); (env.setdefault('HTTP_PROXY', ph), env.setdefault('HTTPS_PROXY', ph)) if ph else None; cur=pathlib.Path('VERSION').read_text(encoding='utf-8-sig').strip(); m=re.match(r'^(v\d+\.\d+\.)(\d+)(.*)$', cur); nxt=f'{m.group(1)}{int(m.group(2))+1}{m.group(3)}' if m else cur; print(f'目前版本：{cur}'); print('變更檔案：'); st=subprocess.check_output(['git','status','-s'], text=True, encoding='utf-8', errors='replace').strip(); print(st or '  （無未提交變更，仍可直接推送既有提交）'); nv=input(f'新版本號（直接按 Enter 使用 {nxt}）：').strip() or nxt; note=input('請輸入更新說明（勿填入帳號、密碼或個資）：').strip() or f'更新至 {nv}'; ok=input(f'即將發布 {nv} 到 GitHub (origin main)，輸入 yes 確認：').strip().lower(); sys.exit(2) if ok!='yes' else None; pathlib.Path('VERSION').write_text(nv+'\n', encoding='utf-8', newline='\n'); subprocess.run(['git','add','-A'], check=True); subprocess.run(['git','commit','-m',f'{nv} {note}']); subprocess.run(['git','tag','-f',nv], check=True); subprocess.run(['git','push','origin','main'], env=env, check=True); subprocess.run(['git','push','origin',nv,'--force'], env=env, check=True); print(f'\n[成功] 已發布 {nv}！現在可在群暉工作台點「檢查更新 → 立即更新」。')"
if errorlevel 2 (
  echo 已取消發布。
)
echo.
pause
