# 十方月刊・電子法寶 V2.9.1

此目錄為獨立靜態網站及 PDF 預先轉換工具。請先確認基金會公開發布授權。僅上傳本 Website 目錄至 GitHub，不要上傳 LINE BOT 的 GAS 或 Token。

- `site/` 靜態網站：內建一份實際 2024-10、34 頁的轉換樣本，第 5 頁 OCR 未校對。
- `tools/build.py` 擷取官網 DearFlip 目錄、預先轉換圖文與可選 OCR。
- `.github/workflows/magazine.yml` GitHub Actions：每日同步、存入 repo 並部署 Pages。
- 首次 Actions 手動執行 `limit=0, ocr=false` 發布內建資料；之後分批轉換其餘月刊。
- 在 GitHub Settings > Pages 選 GitHub Actions。尚未轉換的期數有官網原版入口。
- OCR 試讀不等同核定原文；請以原始月刊為準。站點容量有限，官網改版需調整解析器。

## V2.9.1 同步維護
- 每次實際連線同步完成後更新 `site/last_sync.json`，記錄 UTC 時間、成功／部分失敗／失敗、發現新刊、完成刊期、失敗刊期、上次完整成功時間及 Actions run ID。即使沒有新刊，也會提交這次真實同步紀錄。
- `limit=0` 只發布，不會覆蓋最後一次官網同步紀錄。`site/status.json` 仍記錄本次建置結果。Actions 摘要會顯示本次同步狀態；deploy job 才代表 Pages 發布結果。
- 保留台灣時間每日約 03:23、每次最多兩期、排程啟用 OCR。使用既有 GITHUB_TOKEN，不需額外 Token。
- 已有 V2.9 儲存庫請只替換 `.github/workflows/magazine.yml`、`tools/build.py` 並新增 `tools/report_sync.py`，不要覆蓋已轉換的 `site/`。先 pull 最新資料、提交再 push。不要 force push。
- 若排程已停用：Actions > 十方月刊同步及發布 > Enable workflow，再 Run workflow，limit=2、ocr=true、issue 留空、refresh=false。需要預先取得授權才可發布 OCR。
- 此紀錄屬真實同步活動，能降低長期無活動的風險，但 GitHub 不保證 bot 提交一定避免停用；排程失敗、權限或停用時仍需人工確認。
