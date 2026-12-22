# 蝦皮帳務工作台（PostgreSQL 獨立單帳套版 v1）

本專案採用本機 **PostgreSQL 16** 單帳套跨年共庫架構，完全獨立運作。

## 特色
- **無行數上限**：底層使用 Docker 執行 **PostgreSQL 16**，單表可輕鬆承載百萬筆以上明細，無外部雲端表單筆數限制。
- **速度極快**：所有查詢、稅費統計、進帳／錢包勾稽都直接由 PostgreSQL 索引與 SQL 聚合完成。
- **單帳套跨年共庫**：所有年度資料統一保存於單一 PostgreSQL 資料庫，年份與月份僅作報表與明細篩選。
- **原件與資料庫分離**：PDF／Excel 原件統一存於 `storage\attachments\`，資料庫只存路徑與校驗值。

## 首次使用步驟
1. 打開 **Docker Desktop**（等待左下角顯示綠色執行中）。
2. 點兩下 **`啟動PostgreSQL與工作台.bat`**，會自動啟動 PostgreSQL 並打開瀏覽器 `http://127.0.0.1:8766`。
3. 平常要備份資料庫時，點兩下 **`備份資料庫.bat`**，會在 `backups\` 產生完整 `.sql` 備份檔。

## 連線資訊（可用 DBeaver / pgAdmin 直接檢視資料表）
- 主機：`127.0.0.1`
- 連接埠：`5433`
- 資料庫：`shopee_finance`
- 帳號：`shopee`
- 密碼：`shopee_local_2026`（可在 `config.json` 與 `docker-compose.yml` 自行修改）
