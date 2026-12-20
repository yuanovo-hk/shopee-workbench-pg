@echo off
chcp 65001 >nul
setlocal
title 蝦皮帳務工作台 - 開放內網防火牆（TCP 8766）

net session >nul 2>&1
if errorlevel 1 (
  echo 正在請求系統管理員權限以設定 Windows 防火牆...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

echo ============================================
echo   設定 Windows 防火牆：僅放行「同網段內網（LocalSubnet）」TCP 8766
echo ============================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$name = 'Shopee Workbench LAN 8766';" ^
  "Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule;" ^
  "New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8766 -RemoteAddress LocalSubnet -Profile Any | Out-Null;" ^
  "Write-Host '[成功] 已新增防火牆規則：' $name '（僅限同網段內網 TCP 8766）' -ForegroundColor Green;" ^
  "Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' -and $_.InterfaceAlias -notlike '*vEthernet*' -and $_.InterfaceAlias -notlike '*WSL*' -and $_.InterfaceAlias -notlike '*Docker*' } | ForEach-Object { Write-Host ('  內網存取網址：http://' + $_.IPAddress + ':8766  (' + $_.InterfaceAlias + ')') -ForegroundColor Cyan }"

echo.
echo 完成！按任意鍵關閉視窗...
pause >nul
