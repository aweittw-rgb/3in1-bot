# VALORANT Bot V100 All-in-One

V5 是可直接部署的 Discord Lineup 平台版，沿用原本 Railway Token、管理員角色 ID、面板頻道 ID、資料庫路徑和語系設定。

## 保留功能

- 精準下拉查詢、智慧搜尋、玩家投稿、管理員審核
- 收藏、按讚、熱門、最新、作者頁、排行榜
- JSON 匯入匯出、SQLite 備份、自動備份、官方角色與地圖同步
- 原本 Variables：`DISCORD_BOT_TOKEN`、`ADMIN_ROLE_ID`、`PANEL_CHANNEL_ID`、`DATABASE_PATH`、`VALORANT_LOCALE`

## V5 新功能

- 🎬 Replay：把操作步驟拆成上一步／下一步教學
- ⭐ 1–5 星評分與平均分數
- 💬 留言系統
- 🚩 檢舉與管理員處理流程
- 👤 追蹤作者與追蹤動態
- 🕘 最近瀏覽紀錄
- ✨ 根據收藏產生「為你推薦」
- 📎 Discord 圖片／影片附件投稿
- 🧾 管理操作 Audit Log 基礎
- 🌐 `/health` 與唯讀 `/api/v1/lineups?q=...` API
- 舊 SQLite 自動遷移，只新增資料表與欄位

## V5 新指令

`/rate_lineup`、`/comments`、`/follow_author`、`/following_feed`、`/history`、`/for_you`、`/replay`、`/reports`、`/resolve_report`、`/submit_media`

原本 V4 指令全部保留。

## Railway 部署

1. 將 ZIP 解壓後的檔案放在 GitHub Repository 最外層。
2. Railway 保留原本 Variables，不要更換 Token 或 ID。
3. Volume Mount Path 設為 `/data`。
4. 建議 `DATABASE_PATH=/data/lineups.db`。
5. Deploy Latest Commit。

Railway 通常會提供 `PORT`，V5 會自動使用；本機則預設 8080。

## API

- `GET /health`
- `GET /api/v1/lineups?q=Ascent%20Sova`

設定 `PUBLIC_API_KEY` 後，Lineup API 必須帶 `X-API-Key`；健康檢查不需要。

## 重要說明

Discord CDN 附件網址是否永久有效取決於 Discord 的附件政策。重要媒體仍建議使用你能長期控制的儲存空間。V5 不會爬取或搬運第三方網站內容。


## V100 production additions

- `/system_check` checks SQLite integrity and core statistics.
- `/optimize_db` creates a safe backup before optimizing indexes and query planning.
- `/api/v1/stats` exposes read-only health statistics.
- Backups now use SQLite's online backup mechanism instead of copying a live database file.
- Existing Railway Token and ID variables remain unchanged.


## All-in-One community features

The same Discord bot now provides Lineup, team recruitment, temporary voice rooms and VALORANT error-code lookup.

Original Railway variables are retained:

```env
DATABASE_PATH=/data/lineups.db
DISCORD_BOT_TOKEN=
ERROR_PANEL_CHANNEL_ID=
GUILD_ID=
TEAM_PANEL_CHANNEL_ID=
UPLOAD_CHANNEL_ID=
UPLOAD_ROLE_ID=
WATCH_CHANNEL_ID=
```

Additional V100 variables are optional. `PANEL_CHANNEL_ID` may be left at `0` when `WATCH_CHANNEL_ID` is used as the dedicated search channel.
