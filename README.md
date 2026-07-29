# VALORANT 三功能合一 Bot（Railway）

一隻 Discord Bot、同一組 Token、同一個 Railway Service，包含：

- Lineup 上傳與查詢常駐面板
- VALORANT 組隊房間與臨時語音頻道
- VALORANT 錯誤代碼選單與查詢指令

## Railway 部署順序

1. 將本資料夾上傳到 GitHub。
2. Railway 建立 Project → Deploy from GitHub repo。
3. 在 Variables 加入 `.env.example` 內的全部變數。
4. 加入 Railway Volume，Mount Path 設為 `/data`。
5. Railway 會自動執行 `python bot.py`。

## Token 放哪裡

Railway → 專案 Service → Variables：

`DISCORD_BOT_TOKEN` = 唯一一隻整合 Bot 的 Token。

不要把 Token 寫進 bot.py，也不要上傳 `.env`。

## Discord 權限

需要 View Channels、Send Messages、Embed Links、Read Message History、Manage Channels（建立臨時語音頻道）。OAuth2 Scopes 勾選 `bot` 與 `applications.commands`。

## 指令

- `/組隊面板`
- `/房間列表`
- `/valorant錯誤`
- `/錯誤代碼`

Lineup 上傳與查詢則使用指定頻道中的常駐面板。
