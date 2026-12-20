# 蝦皮帳務工作台（PostgreSQL 獨立版 v1）

本專案位於 `E:\workbuddy\shopeePostgreSQL_v1`，與原本的 Lark 版（`E:\workbuddy\Kintone數據遷移`）**完全隔離、互不干擾**。

## 特色
- **無行數上限**：底層改用 Docker 跑 **PostgreSQL 16**，單表可輕鬆承載百萬筆以上明細，不再受 Lark 20,000 筆上限影響。
- **速度極快**：所有查詢、稅費統計、進帳／錢包勾稽都直接由 PostgreSQL 索引與 SQL 聚合完成。
- **介面原汁原味**：完整複刻原本工作台 v2.3.2 的全部功能與畫面，連接埠獨立為 **`8766`**（可與舊版 `8765` 同時開啟對照核帳）。
- **原件與資料庫分離**：PDF／Excel 原件統一存於 `storage\attachments\`，資料庫只存路徑與校驗值。

## 首次使用步驟
1. 打開 **Docker Desktop**（等待左下角顯示綠色執行中）。
2. 點兩下 **`啟動PostgreSQL與工作台.bat`**，會自動啟動 PostgreSQL 並打開瀏覽器 `http://127.0.0.1:8766`。
3. 點兩下 **`遷移Lark資料到PostgreSQL.bat`**，把目前 Lark 裡的全部資料（含主檔、帳務與附件）一次搬進 PostgreSQL 並核對筆數。
4. 平常要備份資料庫時，點兩下 **`備份資料庫.bat`**，會在 `backups\` 產生完整 `.sql` 備份檔。

## 連線資訊（可用 DBeaver / pgAdmin 直接檢視資料表）
- 主機：`127.0.0.1`
- 連接埠：`5433`
- 資料庫：`shopee_finance`
- 帳號：`shopee`
- 密碼：`shopee_local_2026`（可在 `config.json` 與 `docker-compose.yml` 自行修改）
