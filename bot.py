# -*- coding: utf-8 -*-
"""
VALORANT Lineup Discord Bot
- 完全以常駐訊息、按鈕、下拉選單與 Modal 操作
- SQLite 儲存資料
- discord.py 2.x
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.parse import urlparse

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()


# ============================================================
# 基本設定
# ============================================================

BOT_TOKEN: Final[str] = os.getenv("DISCORD_BOT_TOKEN", "").strip()
UPLOAD_CHANNEL_ID: Final[int] = int(os.getenv("UPLOAD_CHANNEL_ID", "0"))
WATCH_CHANNEL_ID: Final[int] = int(os.getenv("WATCH_CHANNEL_ID", "0"))
DATABASE_PATH: Final[Path] = Path(os.getenv("DATABASE_PATH", "/data/valorant_bot.db"))

# 可選：限制只有指定身分組能上傳。未設定或設為 0 時，所有人皆可上傳。
UPLOAD_ROLE_ID: Final[int] = int(os.getenv("UPLOAD_ROLE_ID", "0"))
TEAM_PANEL_CHANNEL_ID: Final[int] = int(os.getenv("TEAM_PANEL_CHANNEL_ID", "0"))
ERROR_PANEL_CHANNEL_ID: Final[int] = int(os.getenv("ERROR_PANEL_CHANNEL_ID", "0"))
GUILD_ID: Final[int] = int(os.getenv("GUILD_ID", "0"))

EMBED_COLOR: Final[int] = 0xFF4655
RESULTS_PER_PAGE: Final[int] = 8

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("valorant-lineup-bot")


# ============================================================
# 官方中英文對照清單
#
# 注意：Discord 的 String Select 單一選單最多只能放 25 個 options，
# 但目前特務共 26 位，因此必須先選定位，再選特務。
# 這仍然是純下拉選單操作，不需要輸入任何指令。
# ============================================================

AGENTS_BY_ROLE: Final[dict[str, tuple[str, ...]]] = {
    "決鬥者 (Duelist)": (
        "婕提 (Jett)",
        "蕾娜 (Reyna)",
        "芮茲 (Raze)",
        "菲尼克斯 (Phoenix)",
        "夜戮 (Yoru)",
        "妮虹 (Neon)",
        "離索 (Iso)",
    ),
    "先鋒 (Initiator)": (
        "蘇法 (Sova)",
        "叛奇 (Breach)",
        "絲凱 (Skye)",
        "KAY/O (KAY/O)",
        "菲德 (Fade)",
        "蓋克 (Gekko)",
        "戴侯 (Tejo)",
    ),
    "控場者 (Controller)": (
        "布史東 (Brimstone)",
        "薇蝮 (Viper)",
        "歐門 (Omen)",
        "亞星卓 (Astra)",
        "哈泊 (Harbor)",
        "珂樂芙 (Clove)",
    ),
    "守衛 (Sentinel)": (
        "聖祈 (Sage)",
        "瑟符 (Cypher)",
        "愷宙 (Killjoy)",
        "錢博爾 (Chamber)",
        "蒂羅 (Deadlock)",
        "薇絲 (Vyse)",
    ),
}

MAPS: Final[tuple[str, ...]] = (
    "頂峰亭閣 (District)",
    "晶蝕之地 (Glitch)",
    "深窟幽境 (Abyss)",
    "日落之城 (Sunset)",
    "蓮華古城 (Lotus)",
    "深海遺珠 (Pearl)",
    "天漠之峽 (Fracture)",
    "熱帶樂園 (Breeze)",
    "極地寒港 (Icebox)",
    "義境空島 (Ascent)",
    "雙塔迷城 (Split)",
    "遺落境地 (Haven)",
    "劫境之地 (Bind)",
)

ALL_AGENTS: Final[tuple[str, ...]] = tuple(
    agent for agents in AGENTS_BY_ROLE.values() for agent in agents
)


# ============================================================
# 資料模型
# ============================================================

@dataclass(slots=True, frozen=True)
class Lineup:
    id: int
    map_name: str
    agent_name: str
    title: str
    video_url: str
    uploader_id: int
    uploader_name: str
    created_at: str


# ============================================================
# SQLite 資料庫
# ============================================================

class Database:
    """使用 asyncio.to_thread 包裝 sqlite3，避免阻塞 Discord event loop。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        # SQLite 不會自動建立上層資料夾；Railway Volume 預設掛載在 /data。
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            str(self.path),
            timeout=15,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize_sync)

    def _initialize_sync(self) -> None:
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS lineups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    map_name TEXT NOT NULL,
                    agent_name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    video_url TEXT NOT NULL,
                    uploader_id INTEGER NOT NULL,
                    uploader_name TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_lineups_map_agent
                ON lineups(map_name, agent_name);

                CREATE TABLE IF NOT EXISTS bot_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL
                );
                """
            )

    async def add_lineup(
        self,
        *,
        map_name: str,
        agent_name: str,
        title: str,
        video_url: str,
        uploader_id: int,
        uploader_name: str,
    ) -> int:
        return await asyncio.to_thread(
            self._add_lineup_sync,
            map_name,
            agent_name,
            title,
            video_url,
            uploader_id,
            uploader_name,
        )

    def _add_lineup_sync(
        self,
        map_name: str,
        agent_name: str,
        title: str,
        video_url: str,
        uploader_id: int,
        uploader_name: str,
    ) -> int:
        with self._connect() as db:
            cursor = db.execute(
                """
                INSERT INTO lineups (
                    map_name, agent_name, title, video_url,
                    uploader_id, uploader_name
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    map_name,
                    agent_name,
                    title,
                    video_url,
                    uploader_id,
                    uploader_name,
                ),
            )
            return int(cursor.lastrowid)

    async def get_lineups(self, map_name: str, agent_name: str) -> list[Lineup]:
        return await asyncio.to_thread(
            self._get_lineups_sync, map_name, agent_name
        )

    def _get_lineups_sync(
        self, map_name: str, agent_name: str
    ) -> list[Lineup]:
        with self._connect() as db:
            rows = db.execute(
                """
                SELECT id, map_name, agent_name, title, video_url,
                       uploader_id, uploader_name, created_at
                FROM lineups
                WHERE map_name = ? AND agent_name = ?
                ORDER BY id DESC
                """,
                (map_name, agent_name),
            ).fetchall()

        return [Lineup(**dict(row)) for row in rows]

    async def get_setting(self, key: str) -> str | None:
        return await asyncio.to_thread(self._get_setting_sync, key)

    def _get_setting_sync(self, key: str) -> str | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT setting_value FROM bot_settings WHERE setting_key = ?",
                (key,),
            ).fetchone()
        return str(row["setting_value"]) if row else None

    async def set_setting(self, key: str, value: str) -> None:
        await asyncio.to_thread(self._set_setting_sync, key, value)

    def _set_setting_sync(self, key: str, value: str) -> None:
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO bot_settings(setting_key, setting_value)
                VALUES (?, ?)
                ON CONFLICT(setting_key)
                DO UPDATE SET setting_value = excluded.setting_value
                """,
                (key, value),
            )


database = Database(DATABASE_PATH)


# ============================================================
# 共用工具
# ============================================================

def make_options(items: tuple[str, ...]) -> list[discord.SelectOption]:
    return [
        discord.SelectOption(label=item, value=item)
        for item in items
    ]


def is_valid_video_url(value: str) -> bool:
    """
    接受一般 http / https 網址。
    不只綁定 YouTube，亦可支援 Instagram、Streamable 等平台。
    """
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return False

    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.netloc)
        and "." in parsed.netloc
        and " " not in value
    )


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def user_can_upload(user: discord.abc.User) -> bool:
    if UPLOAD_ROLE_ID == 0:
        return True

    if not isinstance(user, discord.Member):
        return False

    return any(role.id == UPLOAD_ROLE_ID for role in user.roles)


async def safe_ephemeral_error(
    interaction: discord.Interaction,
    message: str,
) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)


# ============================================================
# 上傳流程
# 1. 常駐面板按鈕
# 2. 私人下拉選擇地圖、定位、特務
# 3. 按下一步後開啟 Modal
# ============================================================

class UploadMapSelect(discord.ui.Select):
    def __init__(self) -> None:
        super().__init__(
            placeholder="① 選擇地圖",
            min_values=1,
            max_values=1,
            options=make_options(MAPS),
            custom_id="lineup:upload:map",
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        assert isinstance(view, UploadSelectionView)
        view.selected_map = self.values[0]
        view.refresh()
        await interaction.response.edit_message(
            embed=view.build_embed(),
            view=view,
        )


class UploadRoleSelect(discord.ui.Select):
    def __init__(self) -> None:
        super().__init__(
            placeholder="② 選擇特務定位",
            min_values=1,
            max_values=1,
            options=make_options(tuple(AGENTS_BY_ROLE.keys())),
            custom_id="lineup:upload:role",
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        assert isinstance(view, UploadSelectionView)
        view.selected_role = self.values[0]
        view.selected_agent = None
        view.refresh()
        await interaction.response.edit_message(
            embed=view.build_embed(),
            view=view,
        )


class UploadAgentSelect(discord.ui.Select):
    def __init__(self, role_name: str | None) -> None:
        if role_name:
            options = make_options(AGENTS_BY_ROLE[role_name])
            disabled = False
            placeholder = "③ 選擇特務"
        else:
            options = [
                discord.SelectOption(
                    label="請先選擇定位",
                    value="__disabled__",
                )
            ]
            disabled = True
            placeholder = "③ 請先選擇特務定位"

        super().__init__(
            placeholder=placeholder,
            min_values=1,
            max_values=1,
            options=options,
            disabled=disabled,
            custom_id="lineup:upload:agent",
            row=2,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        assert isinstance(view, UploadSelectionView)
        view.selected_agent = self.values[0]
        view.refresh()
        await interaction.response.edit_message(
            embed=view.build_embed(),
            view=view,
        )


class UploadSelectionView(discord.ui.View):
    def __init__(self, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self.selected_map: str | None = None
        self.selected_role: str | None = None
        self.selected_agent: str | None = None
        self.refresh()

    async def interaction_check(
        self,
        interaction: discord.Interaction,
    ) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "這是其他使用者的私人上傳面板。",
                ephemeral=True,
            )
            return False
        return True

    def refresh(self) -> None:
        self.clear_items()
        self.add_item(UploadMapSelect())
        self.add_item(UploadRoleSelect())
        self.add_item(UploadAgentSelect(self.selected_role))

        next_button = discord.ui.Button(
            label="下一步：填寫影片資料",
            emoji="📝",
            style=discord.ButtonStyle.primary,
            custom_id="lineup:upload:open_modal",
            disabled=not (self.selected_map and self.selected_agent),
            row=3,
        )
        next_button.callback = self.open_modal
        self.add_item(next_button)

        cancel_button = discord.ui.Button(
            label="取消",
            style=discord.ButtonStyle.secondary,
            custom_id="lineup:upload:cancel",
            row=3,
        )
        cancel_button.callback = self.cancel
        self.add_item(cancel_button)

    def build_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="📤 上傳 VALORANT Lineup",
            description=(
                "請依序選擇地圖、特務定位與特務，"
                "完成後按下「下一步」。"
            ),
            color=EMBED_COLOR,
        )
        embed.add_field(
            name="地圖",
            value=self.selected_map or "尚未選擇",
            inline=False,
        )
        embed.add_field(
            name="特務",
            value=self.selected_agent or "尚未選擇",
            inline=False,
        )
        embed.set_footer(text="此操作介面只有你看得到，5 分鐘後失效。")
        return embed

    async def open_modal(self, interaction: discord.Interaction) -> None:
        if not self.selected_map or not self.selected_agent:
            await interaction.response.send_message(
                "請先選完地圖與特務。",
                ephemeral=True,
            )
            return

        await interaction.response.send_modal(
            LineupUploadModal(
                map_name=self.selected_map,
                agent_name=self.selected_agent,
            )
        )

    async def cancel(self, interaction: discord.Interaction) -> None:
        self.stop()
        await interaction.response.edit_message(
            content="已取消上傳。",
            embed=None,
            view=None,
        )

    async def on_timeout(self) -> None:
        self.stop()


class LineupUploadModal(
    discord.ui.Modal,
    title="填寫 Lineup 資料",
):
    video_url = discord.ui.TextInput(
        label="影片連結",
        placeholder="https://youtube.com/...、https://instagram.com/...",
        style=discord.TextStyle.short,
        min_length=8,
        max_length=500,
        required=True,
    )

    lineup_title = discord.ui.TextInput(
        label="標題／說明",
        placeholder="例如：A 點防守偵查箭",
        style=discord.TextStyle.paragraph,
        min_length=2,
        max_length=300,
        required=True,
    )

    def __init__(self, *, map_name: str, agent_name: str) -> None:
        super().__init__(timeout=300, custom_id="lineup:upload:modal")
        self.map_name = map_name
        self.agent_name = agent_name

    async def on_submit(self, interaction: discord.Interaction) -> None:
        url = str(self.video_url).strip()
        title = str(self.lineup_title).strip()

        if not user_can_upload(interaction.user):
            await interaction.response.send_message(
                "你沒有上傳 Lineup 的權限。",
                ephemeral=True,
            )
            return

        if self.map_name not in MAPS or self.agent_name not in ALL_AGENTS:
            await interaction.response.send_message(
                "地圖或特務資料無效，請重新操作。",
                ephemeral=True,
            )
            return

        if not is_valid_video_url(url):
            await interaction.response.send_message(
                "影片連結格式不正確，請輸入完整的 http:// 或 https:// 網址。",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        lineup_id = await database.add_lineup(
            map_name=self.map_name,
            agent_name=self.agent_name,
            title=title,
            video_url=url,
            uploader_id=interaction.user.id,
            uploader_name=str(interaction.user),
        )

        embed = discord.Embed(
            title="✅ Lineup 上傳成功",
            color=0x57F287,
        )
        embed.add_field(name="編號", value=f"`#{lineup_id}`", inline=True)
        embed.add_field(name="地圖", value=self.map_name, inline=False)
        embed.add_field(name="特務", value=self.agent_name, inline=False)
        embed.add_field(name="標題", value=title, inline=False)
        embed.add_field(
            name="影片",
            value=f"[點此開啟影片]({url})",
            inline=False,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
    ) -> None:
        logger.exception("Lineup Modal 發生錯誤", exc_info=error)
        await safe_ephemeral_error(
            interaction,
            "上傳時發生錯誤，請稍後再試。",
        )


class PersistentUploadPanel(discord.ui.View):
    """timeout=None + 固定 custom_id，讓機器人重啟後按鈕仍可使用。"""

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="上傳 Lineup",
        emoji="📤",
        style=discord.ButtonStyle.primary,
        custom_id="lineup:persistent:upload",
    )
    async def upload_button(
        self,
        interaction: discord.Interaction,
        _: discord.ui.Button,
    ) -> None:
        if not user_can_upload(interaction.user):
            await interaction.response.send_message(
                "你沒有上傳 Lineup 的權限。",
                ephemeral=True,
            )
            return

        view = UploadSelectionView(owner_id=interaction.user.id)
        await interaction.response.send_message(
            embed=view.build_embed(),
            view=view,
            ephemeral=True,
        )


# ============================================================
# 查詢流程
#
# 常駐查詢面板提供地圖與定位下拉選單。
# 選擇任一項後，機器人會開啟該使用者專屬的私人查詢面板，
# 避免多人同時操作同一則常駐訊息時互相覆蓋選項。
# ============================================================

class PublicMapSelect(discord.ui.Select):
    def __init__(self) -> None:
        super().__init__(
            placeholder="選擇地圖，開啟私人查詢面板",
            min_values=1,
            max_values=1,
            options=make_options(MAPS),
            custom_id="lineup:query:public_map",
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = QuerySessionView(
            owner_id=interaction.user.id,
            selected_map=self.values[0],
        )
        await interaction.response.send_message(
            embed=view.build_embed(),
            view=view,
            ephemeral=True,
        )


class PublicRoleSelect(discord.ui.Select):
    def __init__(self) -> None:
        super().__init__(
            placeholder="選擇特務定位，開啟私人查詢面板",
            min_values=1,
            max_values=1,
            options=make_options(tuple(AGENTS_BY_ROLE.keys())),
            custom_id="lineup:query:public_role",
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = QuerySessionView(
            owner_id=interaction.user.id,
            selected_role=self.values[0],
        )
        await interaction.response.send_message(
            embed=view.build_embed(),
            view=view,
            ephemeral=True,
        )


class PersistentQueryPanel(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(PublicMapSelect())
        self.add_item(PublicRoleSelect())


class QueryMapSelect(discord.ui.Select):
    def __init__(self, selected_map: str | None) -> None:
        options = []
        for map_name in MAPS:
            options.append(
                discord.SelectOption(
                    label=map_name,
                    value=map_name,
                    default=(map_name == selected_map),
                )
            )

        super().__init__(
            placeholder="① 選擇地圖",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="lineup:query:session_map",
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        assert isinstance(view, QuerySessionView)
        view.selected_map = self.values[0]
        view.page = 0
        view.refresh()
        await view.update_results(interaction)


class QueryRoleSelect(discord.ui.Select):
    def __init__(self, selected_role: str | None) -> None:
        options = []
        for role_name in AGENTS_BY_ROLE:
            options.append(
                discord.SelectOption(
                    label=role_name,
                    value=role_name,
                    default=(role_name == selected_role),
                )
            )

        super().__init__(
            placeholder="② 選擇特務定位",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="lineup:query:session_role",
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        assert isinstance(view, QuerySessionView)
        view.selected_role = self.values[0]
        view.selected_agent = None
        view.results = []
        view.page = 0
        view.refresh()
        await interaction.response.edit_message(
            embed=view.build_embed(),
            view=view,
        )


class QueryAgentSelect(discord.ui.Select):
    def __init__(
        self,
        selected_role: str | None,
        selected_agent: str | None,
    ) -> None:
        if selected_role:
            options = [
                discord.SelectOption(
                    label=agent,
                    value=agent,
                    default=(agent == selected_agent),
                )
                for agent in AGENTS_BY_ROLE[selected_role]
            ]
            disabled = False
            placeholder = "③ 選擇特務並立即查詢"
        else:
            options = [
                discord.SelectOption(
                    label="請先選擇定位",
                    value="__disabled__",
                )
            ]
            disabled = True
            placeholder = "③ 請先選擇特務定位"

        super().__init__(
            placeholder=placeholder,
            min_values=1,
            max_values=1,
            options=options,
            disabled=disabled,
            custom_id="lineup:query:session_agent",
            row=2,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        assert isinstance(view, QuerySessionView)
        view.selected_agent = self.values[0]
        view.page = 0
        view.refresh()
        await view.update_results(interaction)


class QuerySessionView(discord.ui.View):
    def __init__(
        self,
        *,
        owner_id: int,
        selected_map: str | None = None,
        selected_role: str | None = None,
    ) -> None:
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self.selected_map = selected_map
        self.selected_role = selected_role
        self.selected_agent: str | None = None
        self.results: list[Lineup] = []
        self.page = 0
        self.refresh()

    async def interaction_check(
        self,
        interaction: discord.Interaction,
    ) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "這是其他使用者的私人查詢面板。",
                ephemeral=True,
            )
            return False
        return True

    def refresh(self) -> None:
        self.clear_items()
        self.add_item(QueryMapSelect(self.selected_map))
        self.add_item(QueryRoleSelect(self.selected_role))
        self.add_item(
            QueryAgentSelect(self.selected_role, self.selected_agent)
        )

        total_pages = max(
            1,
            (len(self.results) + RESULTS_PER_PAGE - 1)
            // RESULTS_PER_PAGE,
        )

        previous_button = discord.ui.Button(
            label="上一頁",
            emoji="⬅️",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page <= 0 or not self.results),
            custom_id="lineup:query:previous",
            row=3,
        )
        previous_button.callback = self.previous_page
        self.add_item(previous_button)

        next_button = discord.ui.Button(
            label="下一頁",
            emoji="➡️",
            style=discord.ButtonStyle.secondary,
            disabled=(
                not self.results
                or self.page >= total_pages - 1
            ),
            custom_id="lineup:query:next",
            row=3,
        )
        next_button.callback = self.next_page
        self.add_item(next_button)

        close_button = discord.ui.Button(
            label="關閉",
            style=discord.ButtonStyle.danger,
            custom_id="lineup:query:close",
            row=3,
        )
        close_button.callback = self.close
        self.add_item(close_button)

    async def update_results(
        self,
        interaction: discord.Interaction,
    ) -> None:
        if self.selected_map and self.selected_agent:
            await interaction.response.defer()
            self.results = await database.get_lineups(
                self.selected_map,
                self.selected_agent,
            )
            self.page = 0
            self.refresh()
            await interaction.edit_original_response(
                embed=self.build_embed(),
                view=self,
            )
        else:
            await interaction.response.edit_message(
                embed=self.build_embed(),
                view=self,
            )

    def build_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="🎯 VALORANT Lineup 查詢",
            color=EMBED_COLOR,
        )
        embed.add_field(
            name="地圖",
            value=self.selected_map or "尚未選擇",
            inline=True,
        )
        embed.add_field(
            name="特務",
            value=self.selected_agent or "尚未選擇",
            inline=True,
        )

        if not self.selected_map or not self.selected_agent:
            embed.description = (
                "請依序選擇地圖、特務定位與特務。"
                "選好特務後會自動搜尋，不需要再按查詢按鈕。"
            )
            embed.set_footer(text="私人面板將於 5 分鐘後失效。")
            return embed

        if not self.results:
            embed.description = (
                "目前沒有找到符合條件的 Lineup。\n"
                "可以到上傳面板新增第一支影片！"
            )
            embed.set_footer(text="搜尋結果：0 筆")
            return embed

        start = self.page * RESULTS_PER_PAGE
        end = start + RESULTS_PER_PAGE
        page_items = self.results[start:end]

        lines = []
        for lineup in page_items:
            safe_title = truncate(
                lineup.title.replace("[", "［").replace("]", "］"),
                180,
            )
            lines.append(
                f"**`#{lineup.id}` {safe_title}**\n"
                f"🔗 [點此開啟影片]({lineup.video_url})\n"
                f"👤 上傳者：{discord.utils.escape_markdown(lineup.uploader_name)}"
            )

        embed.description = "\n\n".join(lines)

        total_pages = (
            len(self.results) + RESULTS_PER_PAGE - 1
        ) // RESULTS_PER_PAGE
        embed.set_footer(
            text=(
                f"共 {len(self.results)} 筆｜"
                f"第 {self.page + 1}/{total_pages} 頁"
            )
        )
        return embed

    async def previous_page(
        self,
        interaction: discord.Interaction,
    ) -> None:
        if self.page > 0:
            self.page -= 1
        self.refresh()
        await interaction.response.edit_message(
            embed=self.build_embed(),
            view=self,
        )

    async def next_page(
        self,
        interaction: discord.Interaction,
    ) -> None:
        total_pages = max(
            1,
            (len(self.results) + RESULTS_PER_PAGE - 1)
            // RESULTS_PER_PAGE,
        )
        if self.page < total_pages - 1:
            self.page += 1
        self.refresh()
        await interaction.response.edit_message(
            embed=self.build_embed(),
            view=self,
        )

    async def close(self, interaction: discord.Interaction) -> None:
        self.stop()
        await interaction.response.edit_message(
            content="查詢面板已關閉。",
            embed=None,
            view=None,
        )

    async def on_timeout(self) -> None:
        self.stop()

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
        item: discord.ui.Item[discord.ui.View],
    ) -> None:
        logger.exception(
            "查詢 View 發生錯誤，元件=%r",
            item,
            exc_info=error,
        )
        await safe_ephemeral_error(
            interaction,
            "查詢時發生錯誤，請稍後再試。",
        )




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


# ============================================================
# Bot 本體與常駐面板初始化
# ============================================================

class LineupBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.voice_states = True
        # 本機器人不讀取聊天訊息，因此不需要 Message Content Intent。
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
        )
        self.panels_ready = False

    async def setup_hook(self) -> None:
        await database.initialize()

        # 註冊 Persistent Views，讓舊面板在重啟後仍可回應。
        self.add_view(PersistentUploadPanel())
        self.add_view(PersistentQueryPanel())
        self.add_view(TeamPanelView())
        self.add_view(ErrorMainView())
        self.tree.add_command(team_panel_command)
        self.tree.add_command(team_rooms_command)
        self.tree.add_command(error_menu_command)
        self.tree.add_command(error_code_command)
        if GUILD_ID > 0:
            guild = discord.Object(id=GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()

    async def on_ready(self) -> None:
        logger.info(
            "已登入：%s（ID: %s）",
            self.user,
            self.user.id if self.user else "unknown",
        )

        if self.panels_ready:
            return

        try:
            if UPLOAD_CHANNEL_ID > 0:
                await ensure_panel(
                    bot=self,
                    channel_id=UPLOAD_CHANNEL_ID,
                setting_key="upload_panel_message_id",
                embed=build_upload_panel_embed(),
                    view=PersistentUploadPanel(),
                )
            if WATCH_CHANNEL_ID > 0:
                await ensure_panel(
                    bot=self,
                    channel_id=WATCH_CHANNEL_ID,
                setting_key="query_panel_message_id",
                embed=build_query_panel_embed(),
                    view=PersistentQueryPanel(),
                )
            if TEAM_PANEL_CHANNEL_ID > 0:
                await ensure_panel(bot=self, channel_id=TEAM_PANEL_CHANNEL_ID, setting_key="team_panel_message_id", embed=build_team_panel_embed(), view=TeamPanelView())
            if ERROR_PANEL_CHANNEL_ID > 0:
                await ensure_panel(bot=self, channel_id=ERROR_PANEL_CHANNEL_ID, setting_key="error_panel_message_id", embed=build_error_main_embed(), view=ErrorMainView())
            self.panels_ready = True
        except Exception:
            logger.exception("建立或更新常駐面板失敗")

    async def on_voice_state_update(self, member, before, after) -> None:
        if before.channel and before.channel.id in AUTO_VOICE_CHANNELS and len(before.channel.members) == 0:
            AUTO_VOICE_CHANNELS.discard(before.channel.id)
            try:
                await before.channel.delete(reason="組隊語音頻道已空，自動清理")
            except discord.HTTPException:
                pass


def build_upload_panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title="📤 VALORANT Lineup 上傳中心",
        description=(
            "點擊下方按鈕後，依序選擇地圖與特務，"
            "再填寫影片連結及標題。\n\n"
            "**不需要輸入任何指令。**"
        ),
        color=EMBED_COLOR,
    )
    embed.set_footer(text="支援 YouTube、Instagram、Streamable 等網址")
    return embed


def build_query_panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title="🎯 VALORANT Lineup 資料庫",
        description=(
            "從下方選單選擇地圖或特務定位，"
            "機器人會開啟你的私人查詢面板。\n"
            "選好特務後會自動顯示符合的影片。\n\n"
            "**全程不需要輸入任何指令。**"
        ),
        color=EMBED_COLOR,
    )
    embed.set_footer(
        text="為避免多人互相干擾，查詢結果只會顯示給操作者。"
    )
    return embed


async def ensure_panel(
    *,
    bot: commands.Bot,
    channel_id: int,
    setting_key: str,
    embed: discord.Embed,
    view: discord.ui.View,
) -> None:
    if channel_id <= 0:
        raise RuntimeError(
            f"{setting_key} 對應的頻道 ID 尚未設定。"
        )

    channel = bot.get_channel(channel_id)
    if channel is None:
        channel = await bot.fetch_channel(channel_id)

    if not isinstance(channel, discord.TextChannel):
        raise TypeError(
            f"頻道 {channel_id} 不是一般文字頻道。"
        )

    saved_message_id = await database.get_setting(setting_key)
    message: discord.Message | None = None

    if saved_message_id:
        try:
            message = await channel.fetch_message(int(saved_message_id))
        except (discord.NotFound, discord.Forbidden, ValueError):
            message = None

    if message:
        await message.edit(embed=embed, view=view)
        logger.info("已更新常駐面板：%s", setting_key)
        return

    message = await channel.send(embed=embed, view=view)
    await database.set_setting(setting_key, str(message.id))
    logger.info(
        "已建立常駐面板：%s，訊息 ID=%s",
        setting_key,
        message.id,
    )



async def team_panel_callback(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(embed=build_team_panel_embed(), view=TeamPanelView())
team_panel_command = app_commands.Command(name="組隊面板", description="發布 VALORANT 組隊面板", callback=team_panel_callback)

async def team_rooms_callback(interaction: discord.Interaction) -> None:
    rooms = [r for r in TEAM_ROOMS.values() if r.guild_id == interaction.guild_id and not r.closed]
    if not rooms:
        await interaction.response.send_message("目前沒有開放中的房間。", ephemeral=True); return
    embed = discord.Embed(title="📋 開放中的房間", color=discord.Color.gold())
    for room in rooms: embed.add_field(name=f"房間 #{room.code}", value=f"房主：<@{room.host_id}>\n人數：{len(room.members)}/{room.team_size}")
    await interaction.response.send_message(embed=embed, ephemeral=True)
team_rooms_command = app_commands.Command(name="房間列表", description="查看目前開放中的組隊房間", callback=team_rooms_callback)

async def error_menu_callback(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(embed=build_error_main_embed(), view=ErrorMainView(), ephemeral=True)
error_menu_command = app_commands.Command(name="valorant錯誤", description="開啟 VALORANT 錯誤代碼查詢選單", callback=error_menu_callback)

async def error_code_callback(interaction: discord.Interaction, code: str) -> None:
    entry = find_error_code(code.strip())
    if not entry:
        await interaction.response.send_message(f"找不到錯誤代碼 `{code}`。", ephemeral=True); return
    await interaction.response.send_message(embed=build_error_detail_embed(entry), ephemeral=True)
error_code_command = app_commands.Command(name="錯誤代碼", description="直接查詢 VALORANT 錯誤代碼", callback=error_code_callback)


def validate_environment() -> None:
    missing: list[str] = []

    if not BOT_TOKEN:
        missing.append("DISCORD_BOT_TOKEN")

    if missing:
        joined = ", ".join(missing)
        raise RuntimeError(f"缺少必要環境變數：{joined}")


def main() -> None:
    validate_environment()
    bot = LineupBot()
    bot.run(BOT_TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
