# VALORANT All-in-One Discord Bot

一隻 Discord Bot 整合：

- Lineup 上傳與查詢面板
- 組隊房間、加入／離開與滿員提醒
- 滿員時自動建立臨時語音頻道，無人時自動刪除
- VALORANT 錯誤代碼分類與直接查詢
- SQLite 儲存 Lineup 與常駐面板訊息 ID
- Docker / Railway 部署

## Railway 部署

1. 將本資料夾內所有檔案放在 GitHub Repository 最外層。
2. Railway 從 GitHub 建立 Service。
3. Variables 至少設定 `DISCORD_BOT_TOKEN`。
4. 建議新增 Railway Volume，Mount Path 設為 `/data`。
5. 其他頻道 ID 可先設為 `0`，Bot 仍會正常啟動。
6. 修改 Variables 後選擇 Deploy Latest Commit。

## Discord OAuth2

Scopes：

- `bot`
- `applications.commands`

主要權限：

- View Channels
- Send Messages
- Embed Links
- Read Message History
- Manage Channels

## Slash Commands

- `/組隊面板`
- `/房間列表`
- `/valorant錯誤`
- `/錯誤代碼`

若設定 `GUILD_ID`，指令通常會快速同步至指定伺服器。
