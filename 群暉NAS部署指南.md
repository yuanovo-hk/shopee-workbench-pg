# 群暉 Synology NAS 部署指南（Container Manager 一鍵啟動）

本指南適用於 **群暉 DSM 7.2 以上**（已安裝套件中心的 **Container Manager**）。全程只需用網頁介面操作，不需要打指令就能上線。

---

## 第一步：在目前這台 Windows 電腦一鍵打包

1. 確認這台電腦的 Docker 正在執行（PostgreSQL 容器 `shopee-pg-v1` 運行中）。
2. 雙擊執行 **`打包給群暉NAS.bat`**。
3. 等它跑完（約 10～30 秒），會在 `E:\workbuddy\shopee_nas_deploy\` 產出一個已經整理好的資料夾，裡面包含：
   - 所有工作台程式碼、`Dockerfile`、開箱即用的 **`docker-compose.yml`**（已是完整群暉 `postgres` + `workbench` 堆疊，無需覆蓋或改名，且與 Git 版本一致）
   - `initdb/01_shopee_finance.sql`（你目前全部 2026 帳庫的完整 UTF-8 資料庫備份，NAS 第一次啟動時會**自動匯入**，不用手動操作！）
   - `storage/`（全部 PDF 與 Excel 原件檔案庫）
   - `pgdata/` 與 `backups/`（空白資料夾，給 NAS 的 PostgreSQL 存資料與備份用）

---

## 第二步：上傳到群暉 NAS

1. 打開群暉 DSM 網頁 → **File Station**。
2. 進到 **`docker`** 共用資料夾，在裡面新建一個資料夾，命名為 **`shopee-workbench`**。
3. 把剛才電腦上的 `E:\workbuddy\shopee_nas_deploy\` **裡面的全部檔案與子資料夾**，全部上傳（或透過網路芳鄰 SMB 複製）到群暉的 `/docker/shopee-workbench/` 裡面。
   - 上傳完成後，確認 `/docker/shopee-workbench/` 第一層直接看得到 `docker-compose.yml`、`Dockerfile`、`initdb`、`storage`、`pgdata`、`backups`。
   - **貼心提醒**：若透過 File Station 拖曳上傳時略過了隱藏的 `.git` 資料夾也沒關係！群暉容器啟動後，日後點選網頁左下角「檢查更新 → 立即更新」時，系統會**自動補建 `.git` 並平滑同步 GitHub 最新程式碼**，同時 100% 保留 `pgdata/`、`storage/`、`backups/`、`initdb/`、`.env` 與 `config.local.json`。

---

## 第三步：在 Container Manager 一鍵建立專案

1. 打開群暉 DSM → **Container Manager**。
2. 左側點選 **「專案（Project）」** → 右上角點 **「新增（Create）」**。
3. 填寫以下 3 格：
   - **專案名稱**：`shopee-workbench`
   - **路徑**：選擇剛剛上傳的 `/docker/shopee-workbench`
   - **來源**：Container Manager 會自動偵測到資料夾裡開箱即用的 `docker-compose.yml`（若問你是否使用既有的 `docker-compose.yml`，選 **使用既有的**）。
4. 一直點「下一步」→ **「完成」**。
   - 第一次建置映像檔並自動匯入資料庫大約需要 **1～3 分鐘**（會下載 `python:3.12-slim`、`postgres:16-alpine` 與安裝 Python 套件）。
   - 等看到專案狀態變成綠色「**正在執行（Running）**」（兩個容器 `shopee-pg-nas` 和 `shopee-workbench-nas` 都是綠燈）就大功告成！

---

## 第四步：內網開啟使用

- 打開瀏覽器輸入：**`http://<群暉NAS的IP>:8766`**（例如 `http://192.168.0.50:8766`）。
- 檢查「營運總覽」數字是否與原本一致（稅單 2,688 筆、對帳單 87 份、進帳報表 65 份、錢包報表 186 份）。
- 若連不上，請到群暉 DSM 的 **控制台 → 安全性 → 防火牆 → 編輯規則**，新增一條允許 **TCP 連接埠 8766**（來源選公司區網子網路即可）。
- 若建置時出現 `docker.io` 連線逾時，請在群暉 **Container Manager → 登錄檔（Registry）→ 設定** 或 **控制台 → 網路 → 代理伺服器** 確認 NAS 能正常拉取 Docker 映像（或設定鏡像加速來源）。

---

## 建議設定：群暉每日自動備份資料庫

在群暉 DSM 的 **控制台 → 任務排程表 → 新增 → 排程任務 → 使用者定義的指令碼**：
- **帳號**：`root`
- **排程**：每天凌晨 03:00
- **指令碼內容**：
  ```bash
  docker exec shopee-pg-nas pg_dump -U shopee -d shopee_finance > /volume1/docker/shopee-workbench/backups/shopee_finance_$(date +%Y%m%d).sql
  find /volume1/docker/shopee-workbench/backups -name "shopee_finance_*.sql" -mtime +30 -delete
  ```
  （每天自動備份一份 `.sql` 並保留最近 30 天，不佔空間又安心！）

---

## 日後更新工作台（網頁內一鍵完成）

1. 在你自己的電腦改好程式後，雙擊執行 **`發布新版本到GitHub.bat`**（會自動遞增版本號並推送到 GitHub `yuanovo-hk/shopee-workbench-pg`）。
2. 打開群暉上的工作台網頁（`http://<群暉NAS的IP>:8766`），點左側底部的 **「檢查更新」** → 點 **「立即更新」**。
3. 工作台會自動從 GitHub 拉取最新程式碼（即使先前上傳時漏掉 `.git` 也會自動重建並同步）、不更動任何資料庫與 PDF／Excel 原件，並於 2 秒內自動重啟並重新整理頁面！
