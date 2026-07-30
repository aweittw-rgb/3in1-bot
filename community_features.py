from __future__ import annotations

import logging
import os
import random
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

log = logging.getLogger("valorant-v100-community")

TEAM_PANEL_CHANNEL_ID = int(os.getenv("TEAM_PANEL_CHANNEL_ID", "0") or 0)
ERROR_PANEL_CHANNEL_ID = int(os.getenv("ERROR_PANEL_CHANNEL_ID", "0") or 0)
UPLOAD_CHANNEL_ID = int(os.getenv("UPLOAD_CHANNEL_ID", "0") or 0)
WATCH_CHANNEL_ID = int(os.getenv("WATCH_CHANNEL_ID", "0") or 0)
UPLOAD_ROLE_ID = int(os.getenv("UPLOAD_ROLE_ID", "0") or 0)

# ============================================================
# 組隊功能
# ============================================================

AUTO_VOICE_CHANNELS: set[int] = set()

class TeamRoom:
    def __init__(self, code: str, host_id: int, team_size: int, guild_id: int, game_code: str | None = None):
        self.code = code
        self.host_id = host_id
        self.team_size = team_size
        self.members: list[int] = [host_id]
        self.guild_id = guild_id
        self.game_code = game_code
        self.closed = False

TEAM_ROOMS: dict[str, TeamRoom] = {}

def generate_team_room_code() -> str:
    while True:
        code = str(random.randint(1000, 9999))
        if code not in TEAM_ROOMS:
            return code

def build_team_room_embed(room: TeamRoom) -> discord.Embed:
    members = "\n".join(f"{i+1}. <@{uid}>" for i, uid in enumerate(room.members)) or "尚無成員"
    game_code = f"`{room.game_code}`" if room.game_code else "房主尚未提供"
    embed = discord.Embed(
        title=f"🎮 房間 #{room.code}",
        description=f"房主：<@{room.host_id}>\n🎯 遊戲房號：{game_code}\n人數：{len(room.members)}/{room.team_size}\n\n成員：\n{members}",
        color=discord.Color.blue(),
    )
    embed.set_footer(text="點下方按鈕加入或離開房間")
    return embed

async def create_team_voice_channel(guild: discord.Guild, text_channel, room: TeamRoom):
    try:
        channel = await guild.create_voice_channel(
            name=f"🎮 房間-{room.code}",
            category=getattr(text_channel, "category", None),
            reason="組隊人數已滿，自動建立語音頻道",
        )
        AUTO_VOICE_CHANNELS.add(channel.id)
        return channel
    except (discord.Forbidden, discord.HTTPException):
        return None

class TeamCreateRoomModal(discord.ui.Modal, title="建立組隊房間"):
    team_size_input = discord.ui.TextInput(label="需要幾個人？（2-10）", placeholder="例如：5", max_length=2)
    game_code_input = discord.ui.TextInput(label="遊戲房號（選填）", placeholder="例如：ABC123", required=False, max_length=30)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = self.team_size_input.value.strip()
        if not raw.isdigit() or not 2 <= int(raw) <= 10:
            await interaction.response.send_message("人數請輸入 2 到 10。", ephemeral=True)
            return
        code = generate_team_room_code()
        room = TeamRoom(code, interaction.user.id, int(raw), interaction.guild_id or 0, self.game_code_input.value.strip() or None)
        TEAM_ROOMS[code] = room
        await interaction.response.send_message(embed=build_team_room_embed(room), view=TeamRoomView(code))

class TeamPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="🆕 創建房間", style=discord.ButtonStyle.success, custom_id="team_panel_create_room")
    async def create_room(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(TeamCreateRoomModal())

    @discord.ui.button(label="📋 房間列表", style=discord.ButtonStyle.primary, custom_id="team_panel_list_rooms")
    async def list_rooms(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        rooms = [r for r in TEAM_ROOMS.values() if r.guild_id == interaction.guild_id and not r.closed]
        if not rooms:
            await interaction.response.send_message("目前沒有開放中的房間。", ephemeral=True)
            return
        embed = discord.Embed(title="📋 開放中的房間", color=discord.Color.gold())
        for room in rooms:
            embed.add_field(name=f"房間 #{room.code}", value=f"房主：<@{room.host_id}>\n人數：{len(room.members)}/{room.team_size}", inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=True)

class TeamRoomView(discord.ui.View):
    def __init__(self, room_code: str):
        super().__init__(timeout=None)
        self.room_code = room_code
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.custom_id = f"{child.custom_id}:{room_code}"

    @discord.ui.button(label="加入房間", style=discord.ButtonStyle.success, custom_id="team_room_join")
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        room = TEAM_ROOMS.get(self.room_code)
        if not room or room.closed:
            await interaction.response.send_message("房間已關閉。", ephemeral=True); return
        if interaction.user.id in room.members:
            await interaction.response.send_message("你已在房間內。", ephemeral=True); return
        if len(room.members) >= room.team_size:
            await interaction.response.send_message("房間已滿。", ephemeral=True); return
        room.members.append(interaction.user.id)
        if len(room.members) >= room.team_size:
            room.closed = True
            voice = await create_team_voice_channel(interaction.guild, interaction.channel, room)
            text = " ".join(f"<@{uid}>" for uid in room.members) + "\n\n人到齊了，準備開局！"
            if voice: text += f"\n🔊 語音頻道：{voice.mention}"
            for child in self.children: child.disabled = True
            await interaction.response.edit_message(embed=discord.Embed(title=f"✅ 房間 #{room.code} 已滿", description=text, color=discord.Color.red()), view=self)
            TEAM_ROOMS.pop(room.code, None)
        else:
            await interaction.response.edit_message(embed=build_team_room_embed(room), view=self)

    @discord.ui.button(label="離開房間", style=discord.ButtonStyle.danger, custom_id="team_room_leave")
    async def leave(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        room = TEAM_ROOMS.get(self.room_code)
        if not room or room.closed:
            await interaction.response.send_message("房間已關閉。", ephemeral=True); return
        if interaction.user.id not in room.members:
            await interaction.response.send_message("你不在房間內。", ephemeral=True); return
        if interaction.user.id == room.host_id:
            room.closed = True; TEAM_ROOMS.pop(room.code, None)
            for child in self.children: child.disabled = True
            await interaction.response.edit_message(embed=discord.Embed(title=f"🚪 房間 #{room.code} 已解散", color=discord.Color.greyple()), view=self)
            return
        room.members.remove(interaction.user.id)
        await interaction.response.edit_message(embed=build_team_room_embed(room), view=self)

def build_team_panel_embed() -> discord.Embed:
    return discord.Embed(title="🎮 VALORANT 組隊中心", description="點按鈕建立房間或查看目前房間，全程不需要輸入指令。", color=discord.Color.dark_red())

# ============================================================
# 錯誤代碼功能
# ============================================================
ERROR_CATEGORIES = {'connection': {'key': 'connection', 'label': '連線與登入問題', 'emoji': '🔌', 'color': 3900150, 'description': '登入卡住、連不上伺服器、找不到節點...這裡幾乎都是網路或伺服器的鍋。'}, 'client': {'key': 'client', 'label': '客戶端與系統問題', 'emoji': '💻', 'color': 16096779, 'description': 'Riot 客戶端、聊天室、隊伍系統、商城讀取失敗，通常重啟就能解。'}, 'vanguard': {'key': 'vanguard', 'label': 'Vanguard 防作弊問題', 'emoji': '🛡️', 'color': 9133302, 'description': '反作弊驅動沒啟動、虛擬機偵測...動到系統核心層的錯誤都在這。'}, 'account': {'key': 'account', 'label': '帳號與處罰問題', 'emoji': '🚫', 'color': 15680580, 'description': '封鎖、停權、硬體封鎖，這類問題通常無法自己排除，需要聯絡官方。'}}
ERROR_CODES = [{'code': '0', 'category': 'connection', 'title': '連線錯誤', 'meaning': 'VALORANT 與伺服器之間的連線發生問題。', 'solution': '請重新啟動**特戰英豪**與 **Riot 客戶端**。若持續發生，檢查網路是否正常、路由器重開機也有機會解決。'}, {'code': '1', 'category': 'connection', 'title': '連線錯誤', 'meaning': '與伺服器連線時發生一般性錯誤。', 'solution': '請重新啟動**特戰英豪**與 **Riot 客戶端**。'}, {'code': '4', 'category': 'connection', 'title': '顯示名稱（Riot ID）無效', 'meaning': '你目前的 Riot ID 有問題（可能包含不允許的字元或格式錯誤）。', 'solution': '前往 [account.riotgames.com/riot-id](https://account.riotgames.com/riot-id) 修改你的 Riot ID。'}, {'code': '5', 'category': 'connection', 'title': '帳號已在其他裝置登入', 'meaning': '偵測到同一組帳號在別的裝置或視窗中處於登入狀態。', 'solution': '請**登出所有裝置**上的帳號，再重新登入一次。'}, {'code': '7', 'category': 'account', 'title': '無法連接工作階段服務', 'meaning': '帳號可能被停權，或平台端發生問題。', 'solution': '請檢查電子信箱是否有停權通知；同時可查看 [VALORANT Discord](https://discord.gg/valorant) 或官網公告，確認是否為平台性問題。'}, {'code': '8–21', 'category': 'client', 'title': 'Riot 客戶端問題', 'meaning': 'Riot 客戶端啟動或執行過程發生一般性錯誤（涵蓋代碼 8 至 21）。', 'solution': '請重新啟動 **Riot 客戶端**即可，這一段代碼多半是暫時性小問題。'}, {'code': '29', 'category': 'connection', 'title': '網路問題', 'meaning': '防火牆可能擋住了特戰英豪的連線。', 'solution': '請確認**防火牆**允許特戰英豪的連線通過。可參考官方防火牆設定教學調整規則。'}, {'code': '31', 'category': 'client', 'title': '無法取得玩家名稱資訊', 'meaning': '客戶端讀取玩家資料時失敗。', 'solution': '請重新啟動 **Riot 客戶端**。'}, {'code': '33', 'category': 'client', 'title': 'Riot 客戶端行程已被關閉', 'meaning': 'Riot 客戶端的背景程序意外被終止。', 'solution': '請重新啟動 **Riot 客戶端**。'}, {'code': '38', 'category': 'connection', 'title': '連線錯誤', 'meaning': 'VALORANT 與伺服器之間的連線發生問題。', 'solution': '請重新啟動**特戰英豪**與 **Riot 客戶端**。'}, {'code': '39', 'category': 'connection', 'title': '伺服器無法使用', 'meaning': '伺服器可能正在進行排定或緊急維護。', 'solution': '請稍後再嘗試登入，通常維護結束後就會恢復正常。'}, {'code': '43', 'category': 'connection', 'title': '系統逾時', 'meaning': '某個系統在等待回應時逾時。', 'solution': '請重新啟動 **Riot 客戶端**。'}, {'code': '44', 'category': 'vanguard', 'title': 'Vanguard 未初始化', 'meaning': 'Riot Vanguard 反作弊驅動未能成功啟動。', 'solution': '請重新啟動 **Riot 客戶端**；若問題持續，請先**解除安裝 Riot Vanguard**，再重新啟動特戰英豪讓它自動重裝。'}, {'code': '45', 'category': 'vanguard', 'title': 'Vanguard 需要重新啟動', 'meaning': 'Vanguard 服務需要重新載入。', 'solution': '請重新啟動 **Riot 客戶端**；若問題持續，請**解除安裝 Riot Vanguard** 後再重新安裝一次。'}, {'code': '46', 'category': 'connection', 'title': '平台停機', 'meaning': '這是官方排定的維護停機時間，工程團隊正在維護系統。', 'solution': '請稍後再嘗試登入即可，無需進行任何排解動作。'}, {'code': '49', 'category': 'client', 'title': '聊天室未初始化', 'meaning': '文字聊天功能啟動失敗。', 'solution': '請重新啟動 **Riot 客戶端**。'}, {'code': '50', 'category': 'client', 'title': '語音未初始化', 'meaning': '語音聊天功能啟動失敗。', 'solution': '請重新啟動 **Riot 客戶端**。'}, {'code': '51', 'category': 'client', 'title': '建立隊伍發生問題', 'meaning': '組隊系統出現異常，無法建立或加入隊伍。', 'solution': '請重新啟動 **Riot 客戶端**。'}, {'code': '52', 'category': 'client', 'title': '無法取得玩家技能資訊', 'meaning': '段位／技能資料讀取失敗。', 'solution': '請重新啟動 **Riot 客戶端**；若持續發生，先查看官網公告是否為已知問題，沒有的話再送出客服單。'}, {'code': '53', 'category': 'client', 'title': 'Riot 客戶端聊天問題', 'meaning': '客戶端聊天系統發生錯誤。', 'solution': '請重新啟動 **Riot 客戶端**；若持續發生，請留意官網公告，或送出客服單回報。'}, {'code': '54', 'category': 'client', 'title': '內容服務失敗', 'meaning': '無法從伺服器取得遊戲內容資料。', 'solution': '請重新啟動 **Riot 客戶端**。'}, {'code': '55', 'category': 'client', 'title': '應用程式修復管理員初始化失敗', 'meaning': '客戶端內部修復機制啟動失敗。', 'solution': '請重新啟動 **Riot 客戶端**；若持續發生請送出客服單。'}, {'code': '56', 'category': 'client', 'title': '法律資訊初始化失敗', 'meaning': '客戶端讀取條款／法律資訊時失敗。', 'solution': '請重新啟動 **Riot 客戶端**；若持續發生請送出客服單。'}, {'code': '57', 'category': 'client', 'title': '玩家關聯性初始化失敗', 'meaning': '玩家帳號關聯資料讀取失敗。', 'solution': '請重新啟動 **Riot 客戶端**；若持續發生請送出客服單。'}, {'code': '58', 'category': 'client', 'title': 'RSO 驗證失敗', 'meaning': 'Riot 帳號登入驗證（RSO）流程失敗。', 'solution': '請重新啟動 **Riot 客戶端**；若持續發生請送出客服單。'}, {'code': '59', 'category': 'connection', 'title': '登入佇列權杖取得失敗', 'meaning': '排隊登入系統發生異常。', 'solution': '請重新啟動 **Riot 客戶端**，並留意官網是否有登入異常的公告。'}, {'code': '60', 'category': 'client', 'title': '更新初始化失敗', 'meaning': '客戶端啟動流程中的更新程序出錯。', 'solution': '請重新啟動 **Riot 客戶端**。'}, {'code': '61', 'category': 'account', 'title': '帳號已遭封鎖', 'meaning': '這組帳號已被 Riot 官方封鎖，無法進行遊戲。', 'solution': '這類問題無法自行排解，請直接**送出客服單**向官方申訴或詢問詳情。'}, {'code': '62', 'category': 'connection', 'title': '找不到可連線的伺服器節點', 'meaning': '客戶端偵測不到可用的遊戲伺服器節點，通常與網路環境有關。', 'solution': '請重新啟動 **Riot 客戶端**；若持續發生，請送出客服單並附上你的網路環境資訊。'}, {'code': '63', 'category': 'client', 'title': '管理員已刪除', 'meaning': '客戶端啟動流程中發生內部管理錯誤。', 'solution': '請重新啟動 **Riot 客戶端**。'}, {'code': '64', 'category': 'client', 'title': '工作階段取得失敗', 'meaning': '客戶端無法建立遊戲工作階段（Session）。', 'solution': '請重新啟動 **Riot 客戶端**。'}, {'code': '65', 'category': 'client', 'title': '更新可用性初始化失敗', 'meaning': '客戶端檢查更新時發生錯誤。', 'solution': '請重新啟動 **Riot 客戶端**。'}, {'code': '66', 'category': 'client', 'title': '內容索引初始化失敗', 'meaning': '遊戲內容索引建立失敗。', 'solution': '請重新啟動 **Riot 客戶端**。'}, {'code': '67', 'category': 'client', 'title': '聊天好友資料初始化失敗', 'meaning': '好友清單與聊天資料讀取失敗。', 'solution': '請重新啟動**特戰英豪**與 **Riot 客戶端**；若持續發生請送出客服單。'}, {'code': '68', 'category': 'client', 'title': '無法取得擁有內容 (CAP Entitlements)', 'meaning': '客戶端無法讀取你已擁有的遊戲內容（造型、探員等）。', 'solution': '請重新啟動 **Riot 客戶端**；若持續發生，請留意官網公告，或送出客服單。'}, {'code': '69', 'category': 'client', 'title': '無法取得錢包資訊 (CAP Wallets)', 'meaning': 'VP／點數等虛擬貨幣資料讀取失敗。', 'solution': '請重新啟動 **Riot 客戶端**；若持續發生，請留意官網公告，或送出客服單。'}, {'code': '70', 'category': 'client', 'title': '無法取得商城資訊', 'meaning': '商城的商品資料讀取失敗。', 'solution': '請重新啟動 **Riot 客戶端**；若持續發生，請留意官網公告，或送出客服單。'}, {'code': '-81', 'category': 'vanguard', 'title': '服務啟動失敗', 'meaning': 'Vanguard 相關的系統服務無法啟動。', 'solution': '請重新啟動**電腦**與 **Riot 客戶端**；若持續發生，請**解除安裝 Vanguard 與特戰英豪**後重新安裝。仍無效請送出客服單。'}, {'code': '128', 'category': 'vanguard', 'title': '連線發生錯誤，請重新啟動客戶端連線', 'meaning': '客戶端與 Vanguard 服務之間的連線異常。', 'solution': '請重新啟動**電腦**與 **Riot 客戶端**；若持續發生，請解除安裝 Vanguard 與特戰英豪後重新安裝，仍無效請送出客服單。'}, {'code': '138', 'category': 'vanguard', 'title': '偵測到虛擬機環境', 'meaning': '系統偵測到你正在虛擬機（VM）中執行特戰英豪或 Vanguard，這是不被允許的。', 'solution': '請改在**實體 Windows 電腦**上安裝並執行遊戲與 Vanguard，虛擬機環境無法通過反作弊檢查。'}, {'code': '152', 'category': 'account', 'title': '硬體封鎖 (HWID Ban)', 'meaning': '你的硬體裝置已被列入封鎖名單，通常因偵測到作弊行為。', 'solution': '這是**硬體封鎖**，效期通常約 **4 個月**。若有疑問或想申訴，請送出客服單聯絡官方。'}]

def find_error_code(code: str):
    return next((item for item in ERROR_CODES if item["code"].lower() == code.lower()), None)

def build_error_main_embed() -> discord.Embed:
    lines = [f'{c["emoji"]} **{c["label"]}**\n> {c["description"]}' for c in ERROR_CATEGORIES.values()]
    return discord.Embed(title="🎯 VALORANT 錯誤代碼小幫手", description="選擇類別，再選擇錯誤代碼。\n\n" + "\n\n".join(lines), color=0xFF4655)

def build_error_detail_embed(entry: dict) -> discord.Embed:
    cat = ERROR_CATEGORIES[entry["category"]]
    return discord.Embed(title=f'🧩 錯誤代碼 {entry["code"]}：{entry["title"]}', color=cat["color"]).add_field(name="❓ 這代表什麼", value=entry["meaning"], inline=False).add_field(name="✅ 解決方式", value=entry["solution"], inline=False)

class ErrorCategorySelect(discord.ui.Select):
    def __init__(self):
        super().__init__(placeholder="📂 請選擇錯誤類別", custom_id="error_category_select", options=[discord.SelectOption(label=c["label"], description=c["description"][:95], value=c["key"], emoji=c["emoji"]) for c in ERROR_CATEGORIES.values()])
    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(embed=discord.Embed(title=ERROR_CATEGORIES[self.values[0]]["label"], description="請選擇錯誤代碼。", color=ERROR_CATEGORIES[self.values[0]]["color"]), view=ErrorCodeView(self.values[0]))

class ErrorMainView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None); self.add_item(ErrorCategorySelect())

class ErrorCodeSelect(discord.ui.Select):
    def __init__(self, category: str):
        self.category = category
        items = [e for e in ERROR_CODES if e["category"] == category]
        super().__init__(placeholder="🔢 請選擇錯誤代碼", options=[discord.SelectOption(label=f'錯誤代碼 {e["code"]}', description=e["title"][:95], value=e["code"]) for e in items])
    async def callback(self, interaction: discord.Interaction) -> None:
        entry = find_error_code(self.values[0])
        await interaction.response.edit_message(embed=build_error_detail_embed(entry), view=ErrorDetailView(self.category))

class ErrorCodeView(discord.ui.View):
    def __init__(self, category: str):
        super().__init__(timeout=180); self.add_item(ErrorCodeSelect(category))
        back = discord.ui.Button(label="返回主選單", style=discord.ButtonStyle.secondary)
        async def cb(interaction): await interaction.response.edit_message(embed=build_error_main_embed(), view=ErrorMainView())
        back.callback = cb; self.add_item(back)

class ErrorDetailView(discord.ui.View):
    def __init__(self, category: str):
        super().__init__(timeout=180)
        back = discord.ui.Button(label="返回代碼列表", style=discord.ButtonStyle.secondary)
        async def cb(interaction): await interaction.response.edit_message(embed=discord.Embed(title=ERROR_CATEGORIES[category]["label"], description="請選擇錯誤代碼。", color=ERROR_CATEGORIES[category]["color"]), view=ErrorCodeView(category))
        back.callback = cb; self.add_item(back)
        self.add_item(discord.ui.Button(label="官方客服", style=discord.ButtonStyle.link, url="https://support-valorant.riotgames.com/hc/zh-tw/requests/new"))




def can_upload(member: discord.Member) -> bool:
    if UPLOAD_ROLE_ID <= 0:
        return True
    return member.guild_permissions.manage_guild or any(role.id == UPLOAD_ROLE_ID for role in member.roles)


def build_upload_bridge_embed() -> discord.Embed:
    embed = discord.Embed(
        title="📤 VALORANT Lineup 投稿中心",
        description=(
            "使用 `/submit_media` 上傳圖片或影片 Lineup。\n"
            "投稿送出後會進入管理員審核流程。"
        ),
        color=discord.Color.from_rgb(255, 70, 85),
    )
    if UPLOAD_ROLE_ID:
        embed.add_field(name="投稿權限", value=f"需要 <@&{UPLOAD_ROLE_ID}> 身分組", inline=False)
    embed.set_footer(text="V100 All-in-One 投稿面板")
    return embed


def build_watch_bridge_embed() -> discord.Embed:
    return discord.Embed(
        title="🔎 VALORANT Lineup 查詢中心",
        description=(
            "使用 `/lineup_search` 進行智慧搜尋，或使用 `/panel` 開啟完整互動面板。\n"
            "也可以查詢收藏、熱門、Replay 與作者排行。"
        ),
        color=discord.Color.from_rgb(255, 70, 85),
    )


async def ensure_feature_panel(
    bot: commands.Bot,
    channel_id: int,
    title: str,
    embed: discord.Embed,
    view: Optional[discord.ui.View] = None,
) -> None:
    if channel_id <= 0:
        return
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            log.exception("無法取得面板頻道：%s", channel_id)
            return
    if not isinstance(channel, discord.TextChannel):
        log.warning("面板頻道不是文字頻道：%s", channel_id)
        return

    async for message in channel.history(limit=50):
        if message.author == bot.user and message.embeds and message.embeds[0].title == title:
            await message.edit(embed=embed, view=view)
            return
    await channel.send(embed=embed, view=view)


async def team_panel_callback(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(embed=build_team_panel_embed(), view=TeamPanelView())


async def team_rooms_callback(interaction: discord.Interaction) -> None:
    rooms = [r for r in TEAM_ROOMS.values() if r.guild_id == interaction.guild_id and not r.closed]
    if not rooms:
        await interaction.response.send_message("目前沒有開放中的房間。", ephemeral=True)
        return
    embed = discord.Embed(title="📋 開放中的房間", color=discord.Color.gold())
    for room in rooms:
        embed.add_field(
            name=f"房間 #{room.code}",
            value=f"房主：<@{room.host_id}>\n人數：{len(room.members)}/{room.team_size}",
        )
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def error_menu_callback(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(embed=build_error_main_embed(), view=ErrorMainView(), ephemeral=True)


async def error_code_callback(interaction: discord.Interaction, code: str) -> None:
    entry = find_error_code(code.strip())
    if not entry:
        await interaction.response.send_message(f"找不到錯誤代碼 `{code}`。", ephemeral=True)
        return
    await interaction.response.send_message(embed=build_error_detail_embed(entry), ephemeral=True)


def register_features(bot: commands.Bot) -> None:
    bot.add_view(TeamPanelView())
    bot.add_view(ErrorMainView())

    commands_to_add = [
        app_commands.Command(name="組隊面板", description="發布 VALORANT 組隊面板", callback=team_panel_callback),
        app_commands.Command(name="房間列表", description="查看目前開放中的組隊房間", callback=team_rooms_callback),
        app_commands.Command(name="valorant錯誤", description="開啟 VALORANT 錯誤代碼查詢選單", callback=error_menu_callback),
        app_commands.Command(name="錯誤代碼", description="直接查詢 VALORANT 錯誤代碼", callback=error_code_callback),
    ]
    existing = {command.name for command in bot.tree.get_commands()}
    for command in commands_to_add:
        if command.name not in existing:
            bot.tree.add_command(command)


async def publish_feature_panels(bot: commands.Bot) -> None:
    await ensure_feature_panel(
        bot, TEAM_PANEL_CHANNEL_ID, "🎮 VALORANT 組隊中心",
        build_team_panel_embed(), TeamPanelView()
    )
    await ensure_feature_panel(
        bot, ERROR_PANEL_CHANNEL_ID, "🎯 VALORANT 錯誤代碼小幫手",
        build_error_main_embed(), ErrorMainView()
    )
    await ensure_feature_panel(
        bot, UPLOAD_CHANNEL_ID, "📤 VALORANT Lineup 投稿中心",
        build_upload_bridge_embed()
    )
    await ensure_feature_panel(
        bot, WATCH_CHANNEL_ID, "🔎 VALORANT Lineup 查詢中心",
        build_watch_bridge_embed()
    )


async def handle_voice_cleanup(before: discord.VoiceState) -> None:
    if before.channel and before.channel.id in AUTO_VOICE_CHANNELS and len(before.channel.members) == 0:
        AUTO_VOICE_CHANNELS.discard(before.channel.id)
        try:
            await before.channel.delete(reason="組隊語音頻道已空，自動清理")
        except (discord.Forbidden, discord.HTTPException):
            pass
