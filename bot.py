from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import unicodedata
import zipfile
from datetime import datetime, timezone
from difflib import SequenceMatcher
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import aiohttp
from aiohttp import web
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv
from community_features import register_features, publish_feature_panels, handle_voice_cleanup, can_upload, UPLOAD_ROLE_ID

load_dotenv()

TOKEN = os.getenv("DISCORD_BOT_TOKEN", "").strip()
ADMIN_ROLE_ID = int(os.getenv("ADMIN_ROLE_ID", "0") or 0)
PANEL_CHANNEL_ID = int(os.getenv("PANEL_CHANNEL_ID", "0") or 0)
DATABASE_PATH = os.getenv("DATABASE_PATH", "data/lineups.db")
VALORANT_LOCALE = os.getenv("VALORANT_LOCALE", "zh-TW")
BACKUP_PATH = os.getenv("BACKUP_PATH", "/data/backups")
AUTO_BACKUP_HOURS = max(1, int(os.getenv("AUTO_BACKUP_HOURS", "24") or 24))
GUILD_ID = int(os.getenv("GUILD_ID", "0") or 0)
WEB_PORT = int(os.getenv("PORT", os.getenv("WEB_PORT", "8080")) or 8080)
PUBLIC_API_KEY = os.getenv("PUBLIC_API_KEY", "").strip()
BOT_VERSION = "100.1.0-all-in-one"
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper().strip()
MAX_API_RESULTS = max(1, min(200, int(os.getenv("MAX_API_RESULTS", "50") or 50)))

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("valorant-lineup-bot")

SIDE_LABELS = {
    "attack": "進攻方",
    "defense": "防守方",
    "both": "攻守皆可",
}
DIFFICULTY_LABELS = {
    "easy": "簡單",
    "medium": "中等",
    "hard": "困難",
}

SEARCH_ALIASES = {
    "亞森特": "ascent", "升天": "ascent", "綁定": "bind",
    "霓虹町": "split", "裂變峽谷": "fracture", "森寒冬港": "icebox",
    "遺落境地": "haven", "蓮華古城": "lotus", "日落之城": "sunset",
    "珍珠之地": "pearl", "深海遺珠": "pearl", "微風島嶼": "breeze",
    "幽邃地窟": "abyss", "索瓦": "sova", "蘇法": "sova",
    "探測箭": "recon bolt", "偵查箭": "recon bolt", "a箭": "a recon bolt",
    "雷擊箭": "shock bolt", "震撼箭": "shock bolt", "煙霧": "smoke",
    "蛇咬": "snake bite", "燃燒彈": "molly", "進攻": "attack",
    "攻方": "attack", "防守": "defense", "守方": "defense",
    "通用": "both", "中路": "mid", "小門": "short", "大門": "long",
}

def normalize_search(text: Optional[str]) -> str:
    value = unicodedata.normalize("NFKC", text or "").lower().strip()
    for source, target in SEARCH_ALIASES.items():
        value = value.replace(source.lower(), target.lower())
    value = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", value)
    return " ".join(value.split())

def fuzzy_score(query: str, target: str) -> float:
    q = normalize_search(query)
    t = normalize_search(target)
    if not q:
        return 1.0
    if q in t:
        return 120.0 + len(q)
    q_tokens = q.split()
    t_tokens = set(t.split())
    total = SequenceMatcher(None, q, t).ratio() * 20
    for token in q_tokens:
        if token in t_tokens:
            total += 30
        elif any(token in item or item in token for item in t_tokens):
            total += 16
        else:
            total += max((SequenceMatcher(None, token, item).ratio() for item in t_tokens), default=0) * 10
    return total


@dataclass(slots=True)
class SearchState:
    map_name: Optional[str] = None
    agent_name: Optional[str] = None
    side: Optional[str] = None
    ability: Optional[str] = None


def truncate(text: Optional[str], length: int = 100) -> str:
    value = (text or "未填寫").strip()
    return value if len(value) <= length else value[: length - 1] + "…"


def is_http_url(value: Optional[str]) -> bool:
    if not value:
        return True
    return value.startswith(("https://", "http://"))


class Database:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)

    async def connect(self) -> aiosqlite.Connection:
        db = await aiosqlite.connect(self.path)
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA foreign_keys = ON")
        await db.execute("PRAGMA journal_mode = WAL")
        return db

    async def initialize(self) -> None:
        async with await self.connect() as db:
            await db.executescript(
                """
                CREATE TABLE IF NOT EXISTS agents (
                    uuid TEXT PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    icon_url TEXT,
                    role_name TEXT,
                    is_playable INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS maps (
                    uuid TEXT PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    splash_url TEXT,
                    minimap_url TEXT,
                    is_playable INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS abilities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    agent_name TEXT NOT NULL,
                    slot TEXT NOT NULL,
                    name TEXT NOT NULL,
                    icon_url TEXT,
                    UNIQUE(agent_name, slot, name)
                );

                CREATE TABLE IF NOT EXISTS lineups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    map_name TEXT NOT NULL,
                    agent_name TEXT NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('attack','defense','both')),
                    ability TEXT NOT NULL,
                    title TEXT NOT NULL,
                    start_position TEXT NOT NULL,
                    target_position TEXT NOT NULL,
                    aim_description TEXT,
                    steps TEXT,
                    difficulty TEXT NOT NULL DEFAULT 'medium'
                        CHECK(difficulty IN ('easy','medium','hard')),
                    image_url TEXT,
                    video_url TEXT,
                    source_url TEXT,
                    submitter_id INTEGER,
                    submitter_name TEXT,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK(status IN ('pending','approved','rejected')),
                    reviewer_id INTEGER,
                    review_note TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    reviewed_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_lineups_search
                ON lineups(status, map_name, agent_name, side, ability);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );

                CREATE TABLE IF NOT EXISTS lineup_likes (
                    lineup_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(lineup_id, user_id),
                    FOREIGN KEY(lineup_id) REFERENCES lineups(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS lineup_favorites (
                    lineup_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(lineup_id, user_id),
                    FOREIGN KEY(lineup_id) REFERENCES lineups(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS lineup_views (
                    lineup_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    viewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(lineup_id, user_id),
                    FOREIGN KEY(lineup_id) REFERENCES lineups(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS search_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    query TEXT NOT NULL,
                    result_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_lineup_views_time
                ON lineup_views(viewed_at DESC);

                CREATE INDEX IF NOT EXISTS idx_search_history_user
                ON search_history(user_id, created_at DESC);


                CREATE TABLE IF NOT EXISTS lineup_ratings (
                    lineup_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(lineup_id, user_id),
                    FOREIGN KEY(lineup_id) REFERENCES lineups(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS lineup_comments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lineup_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL,
                    body TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'visible' CHECK(status IN ('visible','hidden')),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(lineup_id) REFERENCES lineups(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS lineup_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lineup_id INTEGER NOT NULL,
                    reporter_id INTEGER NOT NULL,
                    reporter_name TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','resolved','dismissed')),
                    resolver_id INTEGER,
                    resolution_note TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    resolved_at TEXT,
                    UNIQUE(lineup_id, reporter_id, status),
                    FOREIGN KEY(lineup_id) REFERENCES lineups(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS author_follows (
                    follower_id INTEGER NOT NULL,
                    author_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(follower_id, author_id)
                );

                CREATE TABLE IF NOT EXISTS user_history (
                    user_id INTEGER NOT NULL,
                    lineup_id INTEGER NOT NULL,
                    viewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(user_id, lineup_id),
                    FOREIGN KEY(lineup_id) REFERENCES lineups(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor_id INTEGER,
                    action TEXT NOT NULL,
                    target_type TEXT,
                    target_id TEXT,
                    details TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_ratings_lineup ON lineup_ratings(lineup_id);
                CREATE INDEX IF NOT EXISTS idx_comments_lineup ON lineup_comments(lineup_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_reports_status ON lineup_reports(status, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_history_user ON user_history(user_id, viewed_at DESC);
                """
            )
            # V5 向下相容欄位：舊資料庫只新增，不刪除既有資料。
            columns = {row[1] for row in await (await db.execute("PRAGMA table_info(lineups)")).fetchall()}
            if "visibility" not in columns:
                await db.execute("ALTER TABLE lineups ADD COLUMN visibility TEXT NOT NULL DEFAULT 'guild'")
            if "guild_id" not in columns:
                await db.execute("ALTER TABLE lineups ADD COLUMN guild_id INTEGER NOT NULL DEFAULT 0")
            await db.commit()

    async def sync_catalog(self, agents: list[dict[str, Any]], maps: list[dict[str, Any]]) -> None:
        async with await self.connect() as db:
            for order, agent in enumerate(sorted(agents, key=lambda x: x["displayName"])):
                role = (agent.get("role") or {}).get("displayName")
                await db.execute(
                    """
                    INSERT INTO agents(uuid, name, icon_url, role_name, is_playable, sort_order)
                    VALUES(?,?,?,?,1,?)
                    ON CONFLICT(uuid) DO UPDATE SET
                      name=excluded.name,
                      icon_url=excluded.icon_url,
                      role_name=excluded.role_name,
                      is_playable=1,
                      sort_order=excluded.sort_order
                    """,
                    (
                        agent["uuid"],
                        agent["displayName"],
                        agent.get("displayIcon"),
                        role,
                        order,
                    ),
                )
                for ability in agent.get("abilities", []):
                    name = ability.get("displayName")
                    slot = ability.get("slot")
                    if not name or not slot or name.lower() == "null":
                        continue
                    await db.execute(
                        """
                        INSERT INTO abilities(agent_name, slot, name, icon_url)
                        VALUES(?,?,?,?)
                        ON CONFLICT(agent_name, slot, name) DO UPDATE SET
                          icon_url=excluded.icon_url
                        """,
                        (agent["displayName"], slot, name, ability.get("displayIcon")),
                    )

            for order, game_map in enumerate(sorted(maps, key=lambda x: x["displayName"])):
                await db.execute(
                    """
                    INSERT INTO maps(uuid, name, splash_url, minimap_url, is_playable, sort_order)
                    VALUES(?,?,?,?,1,?)
                    ON CONFLICT(uuid) DO UPDATE SET
                      name=excluded.name,
                      splash_url=excluded.splash_url,
                      minimap_url=excluded.minimap_url,
                      is_playable=1,
                      sort_order=excluded.sort_order
                    """,
                    (
                        game_map["uuid"],
                        game_map["displayName"],
                        game_map.get("splash"),
                        game_map.get("displayIcon"),
                        order,
                    ),
                )
            await db.commit()

    async def names(self, table: str) -> list[str]:
        if table not in {"agents", "maps"}:
            raise ValueError("invalid table")
        async with await self.connect() as db:
            rows = await (
                await db.execute(
                    f"SELECT name FROM {table} WHERE is_playable=1 ORDER BY sort_order, name"
                )
            ).fetchall()
        return [row["name"] for row in rows]

    async def abilities_for_agent(self, agent_name: str) -> list[str]:
        async with await self.connect() as db:
            rows = await (
                await db.execute(
                    "SELECT DISTINCT name FROM abilities WHERE agent_name=? ORDER BY id",
                    (agent_name,),
                )
            ).fetchall()
        return [row["name"] for row in rows]

    async def search_values(self, column: str, state: SearchState) -> list[str]:
        allowed = {"map_name", "agent_name", "ability"}
        if column not in allowed:
            raise ValueError("invalid search column")

        clauses = ["status='approved'"]
        params: list[Any] = []
        for key in ("map_name", "agent_name", "side", "ability"):
            value = getattr(state, key)
            if value and key != column:
                if key == "side":
                    clauses.append("(side=? OR side='both')")
                else:
                    clauses.append(f"{key}=?")
                params.append(value)

        query = (
            f"SELECT DISTINCT {column} AS value FROM lineups "
            f"WHERE {' AND '.join(clauses)} ORDER BY value"
        )
        async with await self.connect() as db:
            rows = await (await db.execute(query, params)).fetchall()
        return [row["value"] for row in rows]

    async def search_lineups(self, state: SearchState) -> list[aiosqlite.Row]:
        clauses = ["status='approved'"]
        params: list[Any] = []
        for key in ("map_name", "agent_name", "ability"):
            value = getattr(state, key)
            if value:
                clauses.append(f"{key}=?")
                params.append(value)
        if state.side:
            clauses.append("(side=? OR side='both')")
            params.append(state.side)

        async with await self.connect() as db:
            return await (
                await db.execute(
                    f"""
                    SELECT * FROM lineups
                    WHERE {' AND '.join(clauses)}
                    ORDER BY difficulty, id DESC
                    LIMIT 100
                    """,
                    params,
                )
            ).fetchall()

    async def smart_search(self, query: str, limit: int = 100) -> list[aiosqlite.Row]:
        async with await self.connect() as db:
            rows = await (
                await db.execute(
                    """
                    SELECT l.*,
                           (SELECT COUNT(*) FROM lineup_likes x WHERE x.lineup_id=l.id) AS like_count
                    FROM lineups l
                    WHERE l.status='approved'
                    ORDER BY like_count DESC, l.id DESC
                    LIMIT 500
                    """
                )
            ).fetchall()
        ranked = []
        for row in rows:
            searchable = " ".join(str(row[key] or "") for key in (
                "map_name", "agent_name", "side", "ability", "title",
                "start_position", "target_position", "aim_description", "steps"
            ))
            value = fuzzy_score(query, searchable)
            if value >= 10:
                ranked.append((value, row))
        ranked.sort(key=lambda item: (item[0], item[1]["like_count"], item[1]["id"]), reverse=True)
        return [row for _, row in ranked[:limit]]

    async def popular(self, limit: int = 100) -> list[aiosqlite.Row]:
        async with await self.connect() as db:
            return await (await db.execute(
                """
                SELECT l.*, COUNT(x.user_id) AS like_count
                FROM lineups l
                LEFT JOIN lineup_likes x ON x.lineup_id=l.id
                WHERE l.status='approved'
                GROUP BY l.id
                ORDER BY like_count DESC, l.id DESC
                LIMIT ?
                """, (limit,)
            )).fetchall()

    async def favorites(self, user_id: int, limit: int = 100) -> list[aiosqlite.Row]:
        async with await self.connect() as db:
            return await (await db.execute(
                """
                SELECT l.*, (SELECT COUNT(*) FROM lineup_likes x WHERE x.lineup_id=l.id) AS like_count
                FROM lineups l
                JOIN lineup_favorites f ON f.lineup_id=l.id
                WHERE l.status='approved' AND f.user_id=?
                ORDER BY f.created_at DESC
                LIMIT ?
                """, (user_id, limit)
            )).fetchall()

    async def toggle_like(self, lineup_id: int, user_id: int) -> tuple[bool, int]:
        async with await self.connect() as db:
            exists = await (await db.execute(
                "SELECT 1 FROM lineup_likes WHERE lineup_id=? AND user_id=?",
                (lineup_id, user_id)
            )).fetchone()
            if exists:
                await db.execute("DELETE FROM lineup_likes WHERE lineup_id=? AND user_id=?", (lineup_id, user_id))
                added = False
            else:
                await db.execute("INSERT INTO lineup_likes(lineup_id,user_id) VALUES(?,?)", (lineup_id, user_id))
                added = True
            count = int((await (await db.execute(
                "SELECT COUNT(*) FROM lineup_likes WHERE lineup_id=?", (lineup_id,)
            )).fetchone())[0])
            await db.commit()
            return added, count

    async def toggle_favorite(self, lineup_id: int, user_id: int) -> bool:
        async with await self.connect() as db:
            exists = await (await db.execute(
                "SELECT 1 FROM lineup_favorites WHERE lineup_id=? AND user_id=?",
                (lineup_id, user_id)
            )).fetchone()
            if exists:
                await db.execute("DELETE FROM lineup_favorites WHERE lineup_id=? AND user_id=?", (lineup_id, user_id))
                added = False
            else:
                await db.execute("INSERT INTO lineup_favorites(lineup_id,user_id) VALUES(?,?)", (lineup_id, user_id))
                added = True
            await db.commit()
            return added

    async def like_count(self, lineup_id: int) -> int:
        async with await self.connect() as db:
            return int((await (await db.execute(
                "SELECT COUNT(*) FROM lineup_likes WHERE lineup_id=?", (lineup_id,)
            )).fetchone())[0])

    async def insert_submission(self, data: dict[str, Any]) -> int:
        fields = [
            "map_name", "agent_name", "side", "ability", "title",
            "start_position", "target_position", "aim_description", "steps",
            "difficulty", "image_url", "video_url", "source_url",
            "submitter_id", "submitter_name", "status",
        ]
        values = [data.get(field) for field in fields]
        async with await self.connect() as db:
            cursor = await db.execute(
                f"""
                INSERT INTO lineups({','.join(fields)})
                VALUES({','.join('?' for _ in fields)})
                """,
                values,
            )
            await db.commit()
            return int(cursor.lastrowid)

    async def get_lineup(self, lineup_id: int) -> Optional[aiosqlite.Row]:
        async with await self.connect() as db:
            return await (
                await db.execute("SELECT * FROM lineups WHERE id=?", (lineup_id,))
            ).fetchone()

    async def review(self, lineup_id: int, status: str, reviewer_id: int, note: str = "") -> bool:
        async with await self.connect() as db:
            cursor = await db.execute(
                """
                UPDATE lineups
                SET status=?, reviewer_id=?, review_note=?, reviewed_at=CURRENT_TIMESTAMP
                WHERE id=? AND status='pending'
                """,
                (status, reviewer_id, note, lineup_id),
            )
            await db.commit()
            return cursor.rowcount > 0

    async def delete_lineup(self, lineup_id: int) -> bool:
        async with await self.connect() as db:
            cursor = await db.execute("DELETE FROM lineups WHERE id=?", (lineup_id,))
            await db.commit()
            return cursor.rowcount > 0

    async def pending(self, limit: int = 20) -> list[aiosqlite.Row]:
        async with await self.connect() as db:
            return await (
                await db.execute(
                    """
                    SELECT * FROM lineups WHERE status='pending'
                    ORDER BY id ASC LIMIT ?
                    """,
                    (limit,),
                )
            ).fetchall()

    async def stats(self) -> dict[str, int]:
        async with await self.connect() as db:
            result = {}
            for key, query in {
                "agents": "SELECT COUNT(*) FROM agents WHERE is_playable=1",
                "maps": "SELECT COUNT(*) FROM maps WHERE is_playable=1",
                "approved": "SELECT COUNT(*) FROM lineups WHERE status='approved'",
                "pending": "SELECT COUNT(*) FROM lineups WHERE status='pending'",
                "rejected": "SELECT COUNT(*) FROM lineups WHERE status='rejected'",
                "likes": "SELECT COUNT(*) FROM lineup_likes",
                "favorites": "SELECT COUNT(*) FROM lineup_favorites",
                "views": "SELECT COUNT(*) FROM lineup_views",
                "searches": "SELECT COUNT(*) FROM search_history",
            }.items():
                result[key] = int((await (await db.execute(query)).fetchone())[0])
            return result

    async def record_search(self, user_id: int, query: str, result_count: int) -> None:
        async with await self.connect() as db:
            await db.execute(
                "INSERT INTO search_history(user_id,query,result_count) VALUES(?,?,?)",
                (user_id, query[:200], result_count),
            )
            await db.execute(
                "DELETE FROM search_history WHERE id NOT IN "
                "(SELECT id FROM search_history ORDER BY id DESC LIMIT 5000)"
            )
            await db.commit()

    async def record_view(self, lineup_id: int, user_id: int) -> None:
        async with await self.connect() as db:
            await db.execute(
                "INSERT INTO lineup_views(lineup_id,user_id,viewed_at) VALUES(?,?,CURRENT_TIMESTAMP) "
                "ON CONFLICT(lineup_id,user_id) DO UPDATE SET viewed_at=CURRENT_TIMESTAMP",
                (lineup_id, user_id),
            )
            await db.commit()

    async def recent(self, limit: int = 100) -> list[aiosqlite.Row]:
        async with await self.connect() as db:
            return await (await db.execute(
                """
                SELECT l.*,
                       (SELECT COUNT(*) FROM lineup_likes x WHERE x.lineup_id=l.id) AS like_count
                FROM lineups l
                WHERE l.status='approved'
                ORDER BY l.id DESC LIMIT ?
                """, (limit,)
            )).fetchall()

    async def my_lineups(self, user_id: int, limit: int = 100) -> list[aiosqlite.Row]:
        async with await self.connect() as db:
            return await (await db.execute(
                """
                SELECT l.*,
                       (SELECT COUNT(*) FROM lineup_likes x WHERE x.lineup_id=l.id) AS like_count
                FROM lineups l
                WHERE l.submitter_id=?
                ORDER BY l.id DESC LIMIT ?
                """, (user_id, limit)
            )).fetchall()

    async def author_profile(self, user_id: int) -> dict[str, int]:
        async with await self.connect() as db:
            queries = {
                "approved": "SELECT COUNT(*) FROM lineups WHERE submitter_id=? AND status='approved'",
                "pending": "SELECT COUNT(*) FROM lineups WHERE submitter_id=? AND status='pending'",
                "rejected": "SELECT COUNT(*) FROM lineups WHERE submitter_id=? AND status='rejected'",
                "likes": "SELECT COUNT(*) FROM lineup_likes x JOIN lineups l ON l.id=x.lineup_id WHERE l.submitter_id=?",
                "favorites": "SELECT COUNT(*) FROM lineup_favorites x JOIN lineups l ON l.id=x.lineup_id WHERE l.submitter_id=?",
                "views": "SELECT COUNT(*) FROM lineup_views x JOIN lineups l ON l.id=x.lineup_id WHERE l.submitter_id=?",
            }
            result = {}
            for key, query in queries.items():
                result[key] = int((await (await db.execute(query, (user_id,))).fetchone())[0])
            return result

    async def leaderboard(self, limit: int = 10) -> list[aiosqlite.Row]:
        async with await self.connect() as db:
            return await (await db.execute(
                """
                SELECT l.submitter_id, COALESCE(MAX(l.submitter_name), '管理員') AS submitter_name,
                       COUNT(DISTINCT l.id) AS lineup_count,
                       COUNT(DISTINCT likes.user_id || ':' || likes.lineup_id) AS like_count,
                       COUNT(DISTINCT fav.user_id || ':' || fav.lineup_id) AS favorite_count
                FROM lineups l
                LEFT JOIN lineup_likes likes ON likes.lineup_id=l.id
                LEFT JOIN lineup_favorites fav ON fav.lineup_id=l.id
                WHERE l.status='approved' AND l.submitter_id IS NOT NULL
                GROUP BY l.submitter_id
                ORDER BY like_count DESC, favorite_count DESC, lineup_count DESC
                LIMIT ?
                """, (limit,)
            )).fetchall()

    async def export_lineups(self) -> list[dict[str, Any]]:
        async with await self.connect() as db:
            rows = await (await db.execute(
                "SELECT * FROM lineups ORDER BY id"
            )).fetchall()
        return [dict(row) for row in rows]


    async def rate_lineup(self, lineup_id: int, user_id: int, rating: int) -> tuple[float, int]:
        if rating < 1 or rating > 5:
            raise ValueError("rating must be between 1 and 5")
        async with await self.connect() as db:
            exists = await (await db.execute("SELECT 1 FROM lineups WHERE id=? AND status='approved'", (lineup_id,))).fetchone()
            if not exists:
                raise ValueError("lineup not found")
            await db.execute(
                """INSERT INTO lineup_ratings(lineup_id,user_id,rating) VALUES(?,?,?)
                ON CONFLICT(lineup_id,user_id) DO UPDATE SET rating=excluded.rating, updated_at=CURRENT_TIMESTAMP""",
                (lineup_id, user_id, rating),
            )
            row = await (await db.execute("SELECT AVG(rating) AS avg_rating, COUNT(*) AS count FROM lineup_ratings WHERE lineup_id=?", (lineup_id,))).fetchone()
            await db.commit()
            return round(float(row["avg_rating"] or 0), 2), int(row["count"])

    async def rating_summary(self, lineup_id: int) -> tuple[float, int]:
        async with await self.connect() as db:
            row = await (await db.execute("SELECT AVG(rating) AS avg_rating, COUNT(*) AS count FROM lineup_ratings WHERE lineup_id=?", (lineup_id,))).fetchone()
        return round(float(row["avg_rating"] or 0), 2), int(row["count"])

    async def add_comment(self, lineup_id: int, user_id: int, user_name: str, body: str) -> int:
        body = body.strip()
        if not body or len(body) > 500:
            raise ValueError("留言需為 1 到 500 字")
        async with await self.connect() as db:
            cursor = await db.execute("INSERT INTO lineup_comments(lineup_id,user_id,user_name,body) VALUES(?,?,?,?)", (lineup_id,user_id,user_name,body))
            await db.commit()
            return int(cursor.lastrowid)

    async def comments(self, lineup_id: int, limit: int = 15):
        async with await self.connect() as db:
            return await (await db.execute("SELECT * FROM lineup_comments WHERE lineup_id=? AND status='visible' ORDER BY id DESC LIMIT ?", (lineup_id,limit))).fetchall()

    async def report_lineup(self, lineup_id: int, reporter_id: int, reporter_name: str, reason: str) -> int:
        reason = reason.strip()
        if not reason or len(reason) > 500:
            raise ValueError("檢舉原因需為 1 到 500 字")
        async with await self.connect() as db:
            try:
                cursor = await db.execute("INSERT INTO lineup_reports(lineup_id,reporter_id,reporter_name,reason) VALUES(?,?,?,?)", (lineup_id,reporter_id,reporter_name,reason))
            except aiosqlite.IntegrityError as exc:
                raise ValueError("你已經檢舉過這筆 Lineup") from exc
            await db.commit()
            return int(cursor.lastrowid)

    async def open_reports(self, limit: int = 25):
        async with await self.connect() as db:
            return await (await db.execute("SELECT r.*, l.title FROM lineup_reports r JOIN lineups l ON l.id=r.lineup_id WHERE r.status='open' ORDER BY r.id DESC LIMIT ?", (limit,))).fetchall()

    async def resolve_report(self, report_id: int, resolver_id: int, status: str, note: str) -> bool:
        if status not in {'resolved','dismissed'}:
            raise ValueError('invalid report status')
        async with await self.connect() as db:
            cursor = await db.execute("UPDATE lineup_reports SET status=?, resolver_id=?, resolution_note=?, resolved_at=CURRENT_TIMESTAMP WHERE id=? AND status='open'", (status,resolver_id,note,report_id))
            await db.commit()
            return cursor.rowcount > 0

    async def toggle_follow(self, follower_id: int, author_id: int) -> bool:
        if follower_id == author_id:
            raise ValueError("不能追蹤自己")
        async with await self.connect() as db:
            exists = await (await db.execute("SELECT 1 FROM author_follows WHERE follower_id=? AND author_id=?", (follower_id,author_id))).fetchone()
            if exists:
                await db.execute("DELETE FROM author_follows WHERE follower_id=? AND author_id=?", (follower_id,author_id)); added=False
            else:
                await db.execute("INSERT INTO author_follows(follower_id,author_id) VALUES(?,?)", (follower_id,author_id)); added=True
            await db.commit(); return added

    async def following_feed(self, user_id: int, limit: int = 50):
        async with await self.connect() as db:
            return await (await db.execute("""
                SELECT l.*, COUNT(DISTINCT lk.user_id) AS like_count
                FROM lineups l JOIN author_follows f ON f.author_id=l.submitter_id
                LEFT JOIN lineup_likes lk ON lk.lineup_id=l.id
                WHERE f.follower_id=? AND l.status='approved'
                GROUP BY l.id ORDER BY l.reviewed_at DESC, l.id DESC LIMIT ?
            """, (user_id,limit))).fetchall()

    async def record_history(self, user_id: int, lineup_id: int) -> None:
        async with await self.connect() as db:
            await db.execute("""INSERT INTO user_history(user_id,lineup_id) VALUES(?,?)
                ON CONFLICT(user_id,lineup_id) DO UPDATE SET viewed_at=CURRENT_TIMESTAMP""", (user_id,lineup_id))
            await db.commit()

    async def history(self, user_id: int, limit: int = 30):
        async with await self.connect() as db:
            return await (await db.execute("""
                SELECT l.*, COUNT(DISTINCT lk.user_id) AS like_count
                FROM user_history h JOIN lineups l ON l.id=h.lineup_id
                LEFT JOIN lineup_likes lk ON lk.lineup_id=l.id
                WHERE h.user_id=? AND l.status='approved'
                GROUP BY l.id ORDER BY h.viewed_at DESC LIMIT ?
            """, (user_id,limit))).fetchall()

    async def recommendation(self, user_id: int, limit: int = 25):
        async with await self.connect() as db:
            prefs = await (await db.execute("""
                SELECT l.map_name, l.agent_name, COUNT(*) AS weight
                FROM lineup_favorites f JOIN lineups l ON l.id=f.lineup_id
                WHERE f.user_id=? GROUP BY l.map_name,l.agent_name ORDER BY weight DESC LIMIT 5
            """, (user_id,))).fetchall()
            if not prefs:
                return await (await db.execute("""
                    SELECT l.*, COUNT(DISTINCT lk.user_id) AS like_count FROM lineups l
                    LEFT JOIN lineup_likes lk ON lk.lineup_id=l.id WHERE l.status='approved'
                    GROUP BY l.id ORDER BY like_count DESC,l.id DESC LIMIT ?
                """, (limit,))).fetchall()
            clauses=[]; params=[]
            for pref in prefs:
                clauses.append('(l.map_name=? AND l.agent_name=?)'); params.extend([pref['map_name'],pref['agent_name']])
            params.extend([user_id, limit])
            return await (await db.execute(f"""
                SELECT l.*, COUNT(DISTINCT lk.user_id) AS like_count FROM lineups l
                LEFT JOIN lineup_likes lk ON lk.lineup_id=l.id
                WHERE l.status='approved' AND ({' OR '.join(clauses)})
                AND l.id NOT IN (SELECT lineup_id FROM lineup_favorites WHERE user_id=?)
                GROUP BY l.id ORDER BY like_count DESC,l.id DESC LIMIT ?
            """, params)).fetchall()

    async def add_audit(self, actor_id: int, action: str, target_type: str = '', target_id: str = '', details: str = '') -> None:
        async with await self.connect() as db:
            await db.execute("INSERT INTO audit_log(actor_id,action,target_type,target_id,details) VALUES(?,?,?,?,?)", (actor_id,action,target_type,target_id,details[:1000]))
            await db.commit()


class ValorantCatalog:
    BASE = "https://valorant-api.com/v1"

    def __init__(self, session: aiohttp.ClientSession):
        self.session = session

    async def _get(self, path: str) -> list[dict[str, Any]]:
        async with self.session.get(
            f"{self.BASE}/{path}",
            params={"language": VALORANT_LOCALE},
            timeout=aiohttp.ClientTimeout(total=20),
        ) as response:
            response.raise_for_status()
            payload = await response.json()
            return payload["data"]

    async def fetch(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        agents_task = self._get("agents?isPlayableCharacter=true")
        maps_task = self._get("maps")
        agents, maps = await asyncio.gather(agents_task, maps_task)
        maps = [
            item for item in maps
            if item.get("displayName")
            and item.get("coordinates")
            and item.get("displayIcon")
        ]
        return agents, maps


def admin_check(interaction: discord.Interaction) -> bool:
    if interaction.user.guild_permissions.manage_guild:
        return True
    if ADMIN_ROLE_ID and isinstance(interaction.user, discord.Member):
        return any(role.id == ADMIN_ROLE_ID for role in interaction.user.roles)
    return False


def lineup_embed(row: aiosqlite.Row, index: int = 1, total: int = 1) -> discord.Embed:
    embed = discord.Embed(
        title=f"🎯 {row['title']}",
        description=truncate(row["aim_description"], 1000),
        color=discord.Color.from_rgb(255, 70, 85),
    )
    embed.add_field(name="地圖", value=row["map_name"], inline=True)
    embed.add_field(name="角色", value=row["agent_name"], inline=True)
    embed.add_field(name="陣營", value=SIDE_LABELS.get(row["side"], row["side"]), inline=True)
    embed.add_field(name="技能", value=row["ability"], inline=True)
    embed.add_field(
        name="難度",
        value=DIFFICULTY_LABELS.get(row["difficulty"], row["difficulty"]),
        inline=True,
    )
    embed.add_field(name="編號", value=f"#{row['id']}", inline=True)
    embed.add_field(name="起點", value=truncate(row["start_position"], 200), inline=True)
    embed.add_field(name="落點", value=truncate(row["target_position"], 200), inline=True)
    embed.add_field(name="操作步驟", value=truncate(row["steps"], 1000), inline=False)

    links = []
    if row["video_url"]:
        links.append(f"[🎬 教學影片]({row['video_url']})")
    if row["source_url"]:
        links.append(f"[🔗 原始來源]({row['source_url']})")
    if links:
        embed.add_field(name="連結", value="　".join(links), inline=False)
    if row["image_url"]:
        embed.set_image(url=row["image_url"])
    like_count = row["like_count"] if "like_count" in row.keys() else 0
    embed.add_field(name="❤️ 喜歡", value=str(like_count), inline=True)
    if "avg_rating" in row.keys():
        embed.add_field(name="⭐ 評分", value=f"{float(row['avg_rating'] or 0):.1f}/5（{int(row['rating_count'] or 0)} 人）", inline=True)
    embed.set_footer(text=f"第 {index}/{total} 筆・投稿者：{row['submitter_name'] or '管理員'}")
    return embed


class CommentModal(discord.ui.Modal, title="新增 Lineup 留言"):
    body = discord.ui.TextInput(label="留言內容", style=discord.TextStyle.paragraph, max_length=500)
    def __init__(self, bot: "LineupBot", lineup_id: int):
        super().__init__(); self.bot=bot; self.lineup_id=lineup_id
    async def on_submit(self, interaction: discord.Interaction) -> None:
        cid = await self.bot.db.add_comment(self.lineup_id, interaction.user.id, str(interaction.user), str(self.body))
        await interaction.response.send_message(f"✅ 留言已發布（#{cid}）。", ephemeral=True)

class ReportModal(discord.ui.Modal, title="檢舉 Lineup"):
    reason = discord.ui.TextInput(label="原因", style=discord.TextStyle.paragraph, max_length=500, placeholder="例如：連結失效、內容錯誤、侵權或不當內容")
    def __init__(self, bot: "LineupBot", lineup_id: int):
        super().__init__(); self.bot=bot; self.lineup_id=lineup_id
    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            rid = await self.bot.db.report_lineup(self.lineup_id, interaction.user.id, str(interaction.user), str(self.reason))
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True); return
        await interaction.response.send_message(f"✅ 已送出檢舉（#{rid}），管理員會進行確認。", ephemeral=True)

class ReplayView(discord.ui.View):
    def __init__(self, row, owner_id: int):
        super().__init__(timeout=300); self.row=row; self.owner_id=owner_id; self.index=0
        raw = (row['steps'] or '').strip()
        self.steps = [x.strip(' -•\t') for x in re.split(r'\n+|(?=\d+[\.、\)])', raw) if x.strip(' -•\t')]
        if not self.steps:
            self.steps = [f"站到：{row['start_position']}", f"瞄準：{row['aim_description'] or row['target_position']}", f"施放 {row['ability']}", f"確認落點：{row['target_position']}"]
        self._sync()
    def _sync(self):
        self.previous.disabled=self.index<=0; self.next.disabled=self.index>=len(self.steps)-1
    def embed(self):
        e=discord.Embed(title=f"🎬 Replay｜{self.row['title']}", description=f"## Step {self.index+1}\n{self.steps[self.index]}", color=discord.Color.dark_red())
        e.add_field(name='進度', value=f"{self.index+1}/{len(self.steps)}")
        if self.row['image_url']: e.set_image(url=self.row['image_url'])
        return e
    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message('請自行開啟 Replay。', ephemeral=True); return False
        return True
    @discord.ui.button(label='上一步',emoji='⬅️',style=discord.ButtonStyle.secondary)
    async def previous(self, interaction, _): self.index=max(0,self.index-1); self._sync(); await interaction.response.edit_message(embed=self.embed(),view=self)
    @discord.ui.button(label='下一步',emoji='➡️',style=discord.ButtonStyle.primary)
    async def next(self, interaction, _): self.index=min(len(self.steps)-1,self.index+1); self._sync(); await interaction.response.edit_message(embed=self.embed(),view=self)


class SearchResultView(discord.ui.View):
    def __init__(self, bot: "LineupBot", rows: list[aiosqlite.Row], owner_id: int):
        super().__init__(timeout=300)
        self.bot = bot
        self.rows = rows
        self.owner_id = owner_id
        self.index = 0
        self._refresh()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("請自行開啟一組搜尋結果。", ephemeral=True)
            return False
        return True

    def _refresh(self) -> None:
        self.previous.disabled = self.index <= 0
        self.next.disabled = self.index >= len(self.rows) - 1

    async def redraw(self, interaction: discord.Interaction, content: Optional[str] = None) -> None:
        self._refresh()
        await self.bot.db.record_history(interaction.user.id, self.rows[self.index]["id"])
        await interaction.response.edit_message(
            content=content,
            embed=lineup_embed(self.rows[self.index], self.index + 1, len(self.rows)),
            view=self,
        )

    @discord.ui.button(label="上一個", emoji="⬅️", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.index = max(0, self.index - 1)
        await self.redraw(interaction)

    @discord.ui.button(label="下一個", emoji="➡️", style=discord.ButtonStyle.primary)
    async def next(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        self.index = min(len(self.rows) - 1, self.index + 1)
        await self.redraw(interaction)

    @discord.ui.button(label="喜歡", emoji="❤️", style=discord.ButtonStyle.danger)
    async def like(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        row = self.rows[self.index]
        added, count = await self.bot.db.toggle_like(row["id"], interaction.user.id)
        refreshed = dict(row)
        refreshed["like_count"] = count
        self.rows[self.index] = refreshed
        await self.redraw(interaction, "已按讚。" if added else "已取消按讚。")

    @discord.ui.button(label="收藏", emoji="⭐", style=discord.ButtonStyle.success)
    async def favorite(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        row = self.rows[self.index]
        added = await self.bot.db.toggle_favorite(row["id"], interaction.user.id)
        await interaction.response.send_message("已加入收藏。" if added else "已取消收藏。", ephemeral=True)


    @discord.ui.button(label="Replay", emoji="🎬", style=discord.ButtonStyle.secondary, row=1)
    async def replay(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        row=self.rows[self.index]; view=ReplayView(row, interaction.user.id)
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)

    @discord.ui.button(label="留言", emoji="💬", style=discord.ButtonStyle.secondary, row=1)
    async def comment(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(CommentModal(self.bot, self.rows[self.index]['id']))

    @discord.ui.button(label="檢舉", emoji="🚩", style=discord.ButtonStyle.secondary, row=1)
    async def report(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(ReportModal(self.bot, self.rows[self.index]['id']))


class ChoiceSelect(discord.ui.Select):
    def __init__(self, parent_view: "SearchWizardView", field: str, values: list[str]):
        self.parent_view = parent_view
        self.field = field
        labels = {
            "map_name": "選擇地圖",
            "agent_name": "選擇角色",
            "side": "選擇攻守方",
            "ability": "選擇技能",
        }
        options = [
            discord.SelectOption(label=truncate(v, 100), value=v)
            for v in values[:25]
        ]
        super().__init__(
            placeholder=labels[field],
            min_values=1,
            max_values=1,
            options=options,
            custom_id=f"lineup_search_{field}",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        setattr(self.parent_view.state, self.field, self.values[0])
        await self.parent_view.advance(interaction)


class SearchWizardView(discord.ui.View):
    def __init__(self, bot: "LineupBot", state: Optional[SearchState] = None):
        super().__init__(timeout=180)
        self.bot = bot
        self.state = state or SearchState()

    async def prepare(self) -> "SearchWizardView":
        self.clear_items()
        if not self.state.map_name:
            values = await self.bot.db.search_values("map_name", self.state)
            if not values:
                values = await self.bot.db.names("maps")
            self.add_item(ChoiceSelect(self, "map_name", values))
        elif not self.state.agent_name:
            values = await self.bot.db.search_values("agent_name", self.state)
            if not values:
                values = await self.bot.db.names("agents")
            self.add_item(ChoiceSelect(self, "agent_name", values))
        elif not self.state.side:
            self.add_item(ChoiceSelect(self, "side", ["attack", "defense"]))
        elif not self.state.ability:
            values = await self.bot.db.search_values("ability", self.state)
            if not values:
                values = await self.bot.db.abilities_for_agent(self.state.agent_name)
            if not values:
                values = ["其他技能"]
            self.add_item(ChoiceSelect(self, "ability", values))
        return self

    def progress_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="🔎 Lineup 智慧查詢",
            description="依序選擇條件，我會只顯示符合的結果。",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="地圖", value=self.state.map_name or "尚未選擇", inline=True)
        embed.add_field(name="角色", value=self.state.agent_name or "尚未選擇", inline=True)
        embed.add_field(
            name="陣營",
            value=SIDE_LABELS.get(self.state.side or "", "尚未選擇"),
            inline=True,
        )
        embed.add_field(name="技能", value=self.state.ability or "尚未選擇", inline=True)
        return embed

    async def advance(self, interaction: discord.Interaction) -> None:
        if all(
            (self.state.map_name, self.state.agent_name, self.state.side, self.state.ability)
        ):
            rows = await self.bot.db.search_lineups(self.state)
            if not rows:
                await interaction.response.edit_message(
                    embed=discord.Embed(
                        title="暫時找不到 Lineup",
                        description=(
                            "這個組合目前沒有已審核資料。\n"
                            "你可以返回主面板投稿第一筆，成為開圖先鋒。"
                        ),
                        color=discord.Color.orange(),
                    ),
                    view=None,
                )
                return
            view = SearchResultView(self.bot, rows, interaction.user.id)
            await interaction.response.edit_message(
                embed=lineup_embed(rows[0], 1, len(rows)),
                view=view,
            )
            return

        await self.prepare()
        await interaction.response.edit_message(embed=self.progress_embed(), view=self)


class SubmissionModal(discord.ui.Modal, title="投稿 VALORANT Lineup"):
    basic = discord.ui.TextInput(
        label="地圖｜角色｜攻守｜技能",
        placeholder="例：Ascent｜Sova｜attack｜Recon Bolt",
        max_length=200,
    )
    positions = discord.ui.TextInput(
        label="標題｜起點｜落點｜難度",
        placeholder="例：A 點掃描｜A Lobby｜A Site｜easy",
        max_length=250,
    )
    aim = discord.ui.TextInput(
        label="瞄準方式",
        style=discord.TextStyle.paragraph,
        placeholder="描述準星要對準的位置",
        max_length=1000,
    )
    steps = discord.ui.TextInput(
        label="操作步驟",
        style=discord.TextStyle.paragraph,
        placeholder="例：貼牆角；兩格蓄力；不彈射",
        max_length=1500,
    )
    urls = discord.ui.TextInput(
        label="圖片｜影片｜來源網址（可留空）",
        style=discord.TextStyle.paragraph,
        placeholder="每行一個網址：圖片、影片、來源",
        required=False,
        max_length=1500,
    )

    def __init__(self, bot: "LineupBot"):
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            basic = [x.strip() for x in str(self.basic).replace("丨", "｜").split("｜")]
            positions = [x.strip() for x in str(self.positions).replace("丨", "｜").split("｜")]
            if len(basic) != 4 or len(positions) != 4:
                raise ValueError("欄位格式不正確")

            map_name, agent_name, side, ability = basic
            title, start_position, target_position, difficulty = positions
            side = side.lower()
            difficulty = difficulty.lower()
            if side not in SIDE_LABELS:
                raise ValueError("攻守只能填 attack、defense 或 both")
            if difficulty not in DIFFICULTY_LABELS:
                raise ValueError("難度只能填 easy、medium 或 hard")

            url_lines = [x.strip() for x in str(self.urls).splitlines() if x.strip()]
            while len(url_lines) < 3:
                url_lines.append(None)
            image_url, video_url, source_url = url_lines[:3]
            if not all(is_http_url(x) for x in (image_url, video_url, source_url)):
                raise ValueError("網址必須以 http:// 或 https:// 開頭")

            lineup_id = await self.bot.db.insert_submission(
                {
                    "map_name": map_name,
                    "agent_name": agent_name,
                    "side": side,
                    "ability": ability,
                    "title": title,
                    "start_position": start_position,
                    "target_position": target_position,
                    "aim_description": str(self.aim).strip(),
                    "steps": str(self.steps).strip(),
                    "difficulty": difficulty,
                    "image_url": image_url,
                    "video_url": video_url,
                    "source_url": source_url,
                    "submitter_id": interaction.user.id,
                    "submitter_name": str(interaction.user),
                    "status": "pending",
                }
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ 投稿失敗：{exc}", ephemeral=True)
            return

        await interaction.response.send_message(
            f"✅ 投稿成功！編號為 **#{lineup_id}**，管理員審核後就會出現在查詢結果。",
            ephemeral=True,
        )


class SmartSearchModal(discord.ui.Modal, title="智慧搜尋 Lineup"):
    query = discord.ui.TextInput(
        label="搜尋關鍵字",
        placeholder="例如：Ascent Sova A箭、Bind Viper 防守",
        max_length=150,
    )

    def __init__(self, bot: "LineupBot"):
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        rows = await self.bot.db.smart_search(str(self.query))
        if not rows:
            await interaction.followup.send("找不到符合的 Lineup，請縮短關鍵字或改用精準篩選。", ephemeral=True)
            return
        view = SearchResultView(self.bot, rows, interaction.user.id)
        await interaction.followup.send(embed=lineup_embed(rows[0], 1, len(rows)), view=view, ephemeral=True)


class MainPanel(discord.ui.View):
    def __init__(self, bot: "LineupBot"):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="智慧搜尋",
        emoji="✨",
        style=discord.ButtonStyle.danger,
        custom_id="valorant_lineup:smart_search",
    )
    async def smart_search(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(SmartSearchModal(self.bot))

    @discord.ui.button(
        label="我的收藏",
        emoji="⭐",
        style=discord.ButtonStyle.secondary,
        custom_id="valorant_lineup:favorites",
    )
    async def favorites(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        rows = await self.bot.db.favorites(interaction.user.id)
        if not rows:
            await interaction.response.send_message("你目前沒有收藏。", ephemeral=True)
            return
        view = SearchResultView(self.bot, rows, interaction.user.id)
        await interaction.response.send_message(embed=lineup_embed(rows[0], 1, len(rows)), view=view, ephemeral=True)

    @discord.ui.button(
        label="熱門 Lineup",
        emoji="🔥",
        style=discord.ButtonStyle.secondary,
        custom_id="valorant_lineup:popular",
    )
    async def popular(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        rows = await self.bot.db.popular()
        if not rows:
            await interaction.response.send_message("目前沒有已發布的 Lineup。", ephemeral=True)
            return
        view = SearchResultView(self.bot, rows, interaction.user.id)
        await interaction.response.send_message(embed=lineup_embed(rows[0], 1, len(rows)), view=view, ephemeral=True)

    @discord.ui.button(
        label="查詢 Lineup",
        emoji="🔎",
        style=discord.ButtonStyle.primary,
        custom_id="valorant_lineup:search",
    )
    async def search(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        view = await SearchWizardView(self.bot).prepare()
        await interaction.response.send_message(
            embed=view.progress_embed(),
            view=view,
            ephemeral=True,
        )

    @discord.ui.button(
        label="投稿 Lineup",
        emoji="📤",
        style=discord.ButtonStyle.success,
        custom_id="valorant_lineup:submit",
    )
    async def submit(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(SubmissionModal(self.bot))

    @discord.ui.button(
        label="使用說明",
        emoji="📖",
        style=discord.ButtonStyle.secondary,
        custom_id="valorant_lineup:help",
    )
    async def help_button(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
        embed = discord.Embed(
            title="📖 Lineup Bot 使用說明",
            description=(
                "1. 點擊「查詢 Lineup」\n"
                "2. 選擇地圖、角色、攻守方與技能\n"
                "3. 使用上一個／下一個切換教學\n\n"
                "查不到時可以投稿；投稿內容必須經管理員審核。"
            ),
            color=discord.Color.green(),
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


    async def integrity_check(self) -> str:
        async with await self.connect() as db:
            row = await (await db.execute("PRAGMA integrity_check")).fetchone()
            return str(row[0]) if row else "unknown"

    async def optimize(self) -> None:
        async with await self.connect() as db:
            await db.execute("PRAGMA optimize")
            await db.execute("ANALYZE")
            await db.commit()

    async def database_stats(self) -> dict[str, int]:
        tables = {
            "lineups": "lineups",
            "approved": "lineups WHERE status='approved'",
            "pending": "lineups WHERE status='pending'",
            "favorites": "favorites",
            "ratings": "ratings",
            "comments": "comments",
            "reports_open": "reports WHERE status='open'",
        }
        result: dict[str, int] = {}
        async with await self.connect() as db:
            for key, source in tables.items():
                try:
                    row = await (await db.execute(f"SELECT COUNT(*) FROM {source}")).fetchone()
                    result[key] = int(row[0]) if row else 0
                except Exception:
                    result[key] = 0
        return result


class LineupBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.voice_states = True
        super().__init__(command_prefix=commands.when_mentioned, intents=intents)
        self.db = Database(DATABASE_PATH)
        self.session: Optional[aiohttp.ClientSession] = None
        self.panel_registered = False

    async def api_health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "version": BOT_VERSION, "latency_ms": round(self.latency*1000), "guilds": len(self.guilds)})

    async def api_lineups(self, request: web.Request) -> web.Response:
        if PUBLIC_API_KEY and request.headers.get("X-API-Key") != PUBLIC_API_KEY:
            raise web.HTTPUnauthorized(text="invalid api key")
        query=(request.query.get("q") or "").strip()
        rows=await self.db.smart_search(query) if query else await self.db.recent(MAX_API_RESULTS)
        keys=("id","map_name","agent_name","side","ability","title","start_position","target_position","difficulty","image_url","video_url","source_url")
        return web.json_response([{k: row[k] for k in keys if k in row.keys()} for row in rows[:MAX_API_RESULTS]])


    async def api_stats(self, request: web.Request) -> web.Response:
        if PUBLIC_API_KEY and request.headers.get("X-API-Key") != PUBLIC_API_KEY:
            raise web.HTTPUnauthorized(text="invalid api key")
        stats = await self.db.database_stats()
        integrity = await self.db.integrity_check()
        return web.json_response({
            "ok": integrity.lower() == "ok",
            "version": BOT_VERSION,
            "integrity": integrity,
            "stats": stats,
        })

    async def start_web_server(self) -> None:
        app=web.Application(); app.router.add_get('/health', self.api_health); app.router.add_get('/api/v1/lineups', self.api_lineups); app.router.add_get('/api/v1/stats', self.api_stats)
        self.web_runner=web.AppRunner(app); await self.web_runner.setup()
        self.web_site=web.TCPSite(self.web_runner, '0.0.0.0', WEB_PORT); await self.web_site.start()
        log.info('V100 health/API server listening on port %s', WEB_PORT)

    async def setup_hook(self) -> None:
        await self.db.initialize()
        await self.start_web_server()
        self.session = aiohttp.ClientSession(
            headers={"User-Agent": "VALORANT-Lineup-Discord-Bot/1.0"}
        )
        self.add_view(MainPanel(self))
        register_features(self)
        if GUILD_ID:
            guild = discord.Object(id=GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()
        if not self.automatic_backup.is_running():
            self.automatic_backup.change_interval(hours=AUTO_BACKUP_HOURS)
            self.automatic_backup.start()
        asyncio.create_task(self.initial_catalog_sync())

    async def initial_catalog_sync(self) -> None:
        await self.wait_until_ready()
        try:
            await self.sync_catalog()
        except Exception:
            log.exception("Initial VALORANT catalog sync failed")

    async def sync_catalog(self) -> tuple[int, int]:
        if not self.session:
            raise RuntimeError("HTTP session is not ready")
        agents, maps = await ValorantCatalog(self.session).fetch()
        await self.db.sync_catalog(agents, maps)
        return len(agents), len(maps)

    def create_backup(self) -> Path:
        backup_dir = Path(BACKUP_PATH)
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        target = backup_dir / f"lineups_{stamp}.db"
        source = Path(DATABASE_PATH)
        if not source.exists():
            raise FileNotFoundError(source)
        with sqlite3.connect(str(source)) as source_db:
            with sqlite3.connect(str(target)) as target_db:
                source_db.backup(target_db)
        backups = sorted(backup_dir.glob("lineups_*.db"), reverse=True)
        for old in backups[14:]:
            old.unlink(missing_ok=True)
        return target

    @tasks.loop(hours=24)
    async def automatic_backup(self) -> None:
        try:
            path = await asyncio.to_thread(self.create_backup)
            log.info("Automatic database backup created: %s", path)
        except Exception:
            log.exception("Automatic database backup failed")

    @automatic_backup.before_loop
    async def before_automatic_backup(self) -> None:
        await self.wait_until_ready()

    async def close(self) -> None:
        if self.automatic_backup.is_running():
            self.automatic_backup.cancel()
        if self.session:
            await self.session.close()
        web_runner = getattr(self, "web_runner", None)
        if web_runner:
            await web_runner.cleanup()
        await super().close()

    async def on_ready(self) -> None:
        log.info("Logged in as %s (%s)", self.user, self.user.id if self.user else "?")
        if not getattr(self, "community_panels_ready", False):
            try:
                await publish_feature_panels(self)
                self.community_panels_ready = True
            except Exception:
                log.exception("建立組隊／錯誤／投稿／查詢面板失敗")
        if PANEL_CHANNEL_ID and not self.panel_registered:
            channel = self.get_channel(PANEL_CHANNEL_ID)
            if isinstance(channel, discord.TextChannel):
                async for message in channel.history(limit=30):
                    if message.author == self.user and message.embeds:
                        if message.embeds[0].title == "VALORANT LINEUP DATABASE":
                            self.panel_registered = True
                            return
                await channel.send(embed=panel_embed(), view=MainPanel(self))
                self.panel_registered = True


    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        await handle_voice_cleanup(before)


bot = LineupBot()


def panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title="VALORANT LINEUP DATABASE",
        description=(
            "快速尋找角色技能站位、瞄準點與落點。\n\n"
            "可用智慧關鍵字或精準篩選；所有查詢只會顯示給你，不會洗頻。"
        ),
        color=discord.Color.from_rgb(255, 70, 85),
    )
    embed.add_field(name="✨ 智慧搜尋", value="支援中文、英文與模糊關鍵字", inline=True)
    embed.add_field(name="🔎 精準篩選", value="地圖 → 角色 → 攻守 → 技能", inline=True)
    embed.add_field(name="⭐ 收藏與排行", value="收藏、按讚、熱門與作者排行", inline=True)
    embed.add_field(name="👤 作者中心", value="投稿紀錄、作者檔案與成就", inline=True)
    embed.add_field(name="🛡️ 資料安全", value="JSON 匯出與自動 SQLite 備份", inline=True)
    embed.add_field(name="📤 玩家投稿", value="審核通過後加入資料庫", inline=True)
    embed.set_footer(text="非 Riot Games 官方產品")
    return embed


@bot.tree.command(name="panel", description="建立 VALORANT Lineup 主面板")
@app_commands.guild_only()
async def panel(interaction: discord.Interaction) -> None:
    if not admin_check(interaction):
        await interaction.response.send_message("❌ 你沒有管理權限。", ephemeral=True)
        return
    await interaction.response.send_message(embed=panel_embed(), view=MainPanel(bot))


@bot.tree.command(name="sync_valorant", description="同步最新 VALORANT 角色與地圖")
@app_commands.guild_only()
async def sync_valorant(interaction: discord.Interaction) -> None:
    if not admin_check(interaction):
        await interaction.response.send_message("❌ 你沒有管理權限。", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    try:
        agent_count, map_count = await bot.sync_catalog()
    except Exception as exc:
        log.exception("Manual catalog sync failed")
        await interaction.followup.send(f"❌ 同步失敗：{type(exc).__name__}", ephemeral=True)
        return
    await interaction.followup.send(
        f"✅ 同步完成：{agent_count} 位角色、{map_count} 張地圖。",
        ephemeral=True,
    )


@bot.tree.command(name="lineup_search", description="用中文或英文智慧搜尋 Lineup")
@app_commands.describe(query="例如：Ascent Sova A箭")
@app_commands.guild_only()
async def lineup_search(interaction: discord.Interaction, query: str) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    rows = await bot.db.smart_search(query)
    await bot.db.record_search(interaction.user.id, query, len(rows))
    if rows:
        await bot.db.record_view(rows[0]["id"], interaction.user.id)
    if not rows:
        await interaction.followup.send("找不到符合的 Lineup，請縮短關鍵字或改用主面板精準篩選。", ephemeral=True)
        return
    view = SearchResultView(bot, rows, interaction.user.id)
    await interaction.followup.send(embed=lineup_embed(rows[0], 1, len(rows)), view=view, ephemeral=True)


@bot.tree.command(name="favorites", description="查看自己的 Lineup 收藏")
@app_commands.guild_only()
async def favorites_command(interaction: discord.Interaction) -> None:
    rows = await bot.db.favorites(interaction.user.id)
    if not rows:
        await interaction.response.send_message("你目前沒有收藏。", ephemeral=True)
        return
    view = SearchResultView(bot, rows, interaction.user.id)
    await interaction.response.send_message(embed=lineup_embed(rows[0], 1, len(rows)), view=view, ephemeral=True)


@bot.tree.command(name="popular_lineups", description="查看熱門 Lineup")
@app_commands.guild_only()
async def popular_lineups(interaction: discord.Interaction) -> None:
    rows = await bot.db.popular()
    if not rows:
        await interaction.response.send_message("目前沒有已發布的 Lineup。", ephemeral=True)
        return
    view = SearchResultView(bot, rows, interaction.user.id)
    await interaction.response.send_message(embed=lineup_embed(rows[0], 1, len(rows)), view=view, ephemeral=True)


@bot.tree.command(name="pending", description="查看待審核 Lineup 投稿")
@app_commands.guild_only()
async def pending(interaction: discord.Interaction) -> None:
    if not admin_check(interaction):
        await interaction.response.send_message("❌ 你沒有管理權限。", ephemeral=True)
        return
    rows = await bot.db.pending()
    if not rows:
        await interaction.response.send_message("✅ 目前沒有待審核投稿。", ephemeral=True)
        return
    embeds = [lineup_embed(row, i + 1, len(rows)) for i, row in enumerate(rows[:10])]
    await interaction.response.send_message(embeds=embeds, ephemeral=True)


@bot.tree.command(name="approve", description="通過 Lineup 投稿")
@app_commands.describe(lineup_id="投稿編號")
@app_commands.guild_only()
async def approve(interaction: discord.Interaction, lineup_id: int) -> None:
    if not admin_check(interaction):
        await interaction.response.send_message("❌ 你沒有管理權限。", ephemeral=True)
        return
    ok = await bot.db.review(lineup_id, "approved", interaction.user.id)
    message = f"✅ 已通過投稿 #{lineup_id}。" if ok else "❌ 找不到待審核投稿。"
    await interaction.response.send_message(message, ephemeral=True)


@bot.tree.command(name="reject", description="拒絕 Lineup 投稿")
@app_commands.describe(lineup_id="投稿編號", reason="拒絕原因")
@app_commands.guild_only()
async def reject(interaction: discord.Interaction, lineup_id: int, reason: str) -> None:
    if not admin_check(interaction):
        await interaction.response.send_message("❌ 你沒有管理權限。", ephemeral=True)
        return
    ok = await bot.db.review(lineup_id, "rejected", interaction.user.id, reason)
    message = f"✅ 已拒絕投稿 #{lineup_id}。" if ok else "❌ 找不到待審核投稿。"
    await interaction.response.send_message(message, ephemeral=True)


@bot.tree.command(name="delete_lineup", description="刪除 Lineup")
@app_commands.describe(lineup_id="Lineup 編號")
@app_commands.guild_only()
async def delete_lineup(interaction: discord.Interaction, lineup_id: int) -> None:
    if not admin_check(interaction):
        await interaction.response.send_message("❌ 你沒有管理權限。", ephemeral=True)
        return
    ok = await bot.db.delete_lineup(lineup_id)
    await interaction.response.send_message(
        f"✅ 已刪除 #{lineup_id}。" if ok else "❌ 找不到此 Lineup。",
        ephemeral=True,
    )


@bot.tree.command(name="stats", description="查看 Lineup 資料庫統計")
@app_commands.guild_only()
async def stats(interaction: discord.Interaction) -> None:
    values = await bot.db.stats()
    embed = discord.Embed(title="📊 Lineup 資料庫統計", color=discord.Color.gold())
    embed.add_field(name="角色", value=str(values["agents"]))
    embed.add_field(name="地圖", value=str(values["maps"]))
    embed.add_field(name="已發布", value=str(values["approved"]))
    embed.add_field(name="待審核", value=str(values["pending"]))
    embed.add_field(name="已拒絕", value=str(values["rejected"]))
    embed.add_field(name="總按讚", value=str(values["likes"]))
    embed.add_field(name="總收藏", value=str(values["favorites"]))
    embed.add_field(name="瀏覽紀錄", value=str(values["views"]))
    embed.add_field(name="搜尋次數", value=str(values["searches"]))
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="recent_lineups", description="查看最新發布的 Lineup")
@app_commands.guild_only()
async def recent_lineups(interaction: discord.Interaction) -> None:
    rows = await bot.db.recent()
    if not rows:
        await interaction.response.send_message("目前沒有已發布的 Lineup。", ephemeral=True)
        return
    await bot.db.record_view(rows[0]["id"], interaction.user.id)
    view = SearchResultView(bot, rows, interaction.user.id)
    await interaction.response.send_message(embed=lineup_embed(rows[0], 1, len(rows)), view=view, ephemeral=True)


@bot.tree.command(name="my_lineups", description="查看自己的投稿與審核狀態")
@app_commands.guild_only()
async def my_lineups(interaction: discord.Interaction) -> None:
    rows = await bot.db.my_lineups(interaction.user.id)
    if not rows:
        await interaction.response.send_message("你目前沒有投稿紀錄。", ephemeral=True)
        return
    lines = []
    labels = {"approved": "✅ 已發布", "pending": "⏳ 待審", "rejected": "❌ 已拒絕"}
    for row in rows[:20]:
        lines.append(f"`#{row['id']}` {labels.get(row['status'], row['status'])}｜{row['map_name']}・{row['agent_name']}｜{truncate(row['title'], 45)}")
    embed = discord.Embed(title="🗂️ 我的 Lineup 投稿", description="\n".join(lines), color=discord.Color.blurple())
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="profile", description="查看 Lineup 作者成就資料")
@app_commands.describe(member="不填則查看自己")
@app_commands.guild_only()
async def profile(interaction: discord.Interaction, member: Optional[discord.Member] = None) -> None:
    target = member or interaction.user
    values = await bot.db.author_profile(target.id)
    embed = discord.Embed(title=f"👤 {target.display_name} 的 Lineup 檔案", color=discord.Color.purple())
    embed.set_thumbnail(url=target.display_avatar.url)
    embed.add_field(name="✅ 已發布", value=str(values["approved"]))
    embed.add_field(name="⏳ 待審核", value=str(values["pending"]))
    embed.add_field(name="❌ 已拒絕", value=str(values["rejected"]))
    embed.add_field(name="❤️ 累計喜歡", value=str(values["likes"]))
    embed.add_field(name="⭐ 累計收藏", value=str(values["favorites"]))
    embed.add_field(name="👁️ 瀏覽玩家", value=str(values["views"]))
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="leaderboard", description="查看最受歡迎的 Lineup 作者排行榜")
@app_commands.guild_only()
async def leaderboard(interaction: discord.Interaction) -> None:
    rows = await bot.db.leaderboard(10)
    if not rows:
        await interaction.response.send_message("排行榜目前沒有資料。", ephemeral=True)
        return
    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for index, row in enumerate(rows):
        prefix = medals[index] if index < 3 else f"`{index + 1}.`"
        lines.append(f"{prefix} **{row['submitter_name']}**｜{row['lineup_count']} 篇｜❤️ {row['like_count']}｜⭐ {row['favorite_count']}")
    embed = discord.Embed(title="🏆 Lineup 作者排行榜", description="\n".join(lines), color=discord.Color.gold())
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="export_json", description="管理員匯出完整 Lineup JSON")
@app_commands.guild_only()
async def export_json(interaction: discord.Interaction) -> None:
    if not admin_check(interaction):
        await interaction.response.send_message("❌ 你沒有管理權限。", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    payload = await bot.db.export_lineups()
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    await interaction.followup.send(
        content=f"✅ 已匯出 {len(payload)} 筆資料。",
        file=discord.File(io.BytesIO(raw), filename="valorant_lineups_export.json"),
        ephemeral=True,
    )


@bot.tree.command(name="backup_db", description="管理員立即備份 SQLite 資料庫")
@app_commands.guild_only()
async def backup_db(interaction: discord.Interaction) -> None:
    if not admin_check(interaction):
        await interaction.response.send_message("❌ 你沒有管理權限。", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        path = await asyncio.to_thread(bot.create_backup)
    except Exception as exc:
        await interaction.followup.send(f"❌ 備份失敗：{type(exc).__name__}", ephemeral=True)
        return
    await interaction.followup.send(
        content=f"✅ 備份完成：`{path.name}`",
        file=discord.File(path, filename=path.name),
        ephemeral=True,
    )


@bot.tree.command(name="bot_health", description="查看 Bot 與資料庫狀態")
@app_commands.guild_only()
async def bot_health(interaction: discord.Interaction) -> None:
    latency_ms = round(bot.latency * 1000)
    db_path = Path(DATABASE_PATH)
    size_kb = round(db_path.stat().st_size / 1024, 1) if db_path.exists() else 0
    embed = discord.Embed(title="🩺 VALORANT Lineup Bot V100 World Ultimate", color=discord.Color.green())
    embed.add_field(name="Discord 延遲", value=f"{latency_ms} ms")
    embed.add_field(name="資料庫大小", value=f"{size_kb} KB")
    embed.add_field(name="伺服器數", value=str(len(bot.guilds)))
    embed.add_field(name="自動備份", value=f"每 {AUTO_BACKUP_HOURS} 小時")
    embed.add_field(name="版本", value=BOT_VERSION)
    embed.add_field(name="Health API", value=f"`/health`、`/api/v1/stats`（Port {WEB_PORT}）")
    embed.add_field(name="資料位置", value=f"`{DATABASE_PATH}`", inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="import_json", description="管理員批次匯入 Lineup JSON")
@app_commands.describe(file="JSON 檔案")
@app_commands.guild_only()
async def import_json(interaction: discord.Interaction, file: discord.Attachment) -> None:
    if not admin_check(interaction):
        await interaction.response.send_message("❌ 你沒有管理權限。", ephemeral=True)
        return
    if not file.filename.lower().endswith(".json"):
        await interaction.response.send_message("❌ 請上傳 .json 檔案。", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    try:
        raw = await file.read()
        payload = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(payload, list):
            raise ValueError("JSON 最外層必須是陣列")

        count = 0
        for item in payload:
            required = {
                "map_name", "agent_name", "side", "ability", "title",
                "start_position", "target_position",
            }
            if not isinstance(item, dict) or not required.issubset(item):
                continue
            side = item.get("side", "both")
            difficulty = item.get("difficulty", "medium")
            if side not in SIDE_LABELS or difficulty not in DIFFICULTY_LABELS:
                continue
            item = dict(item)
            item.update(
                {
                    "submitter_id": interaction.user.id,
                    "submitter_name": str(interaction.user),
                    "status": "approved",
                }
            )
            await bot.db.insert_submission(item)
            count += 1
    except Exception as exc:
        await interaction.followup.send(f"❌ 匯入失敗：{exc}", ephemeral=True)
        return

    await interaction.followup.send(f"✅ 成功匯入 {count} 筆 Lineup。", ephemeral=True)


@bot.tree.command(name="rate_lineup", description="替 Lineup 評分 1 到 5 星")
@app_commands.describe(lineup_id="Lineup 編號", stars="1 到 5 星")
@app_commands.guild_only()
async def rate_lineup(interaction: discord.Interaction, lineup_id: int, stars: app_commands.Range[int,1,5]) -> None:
    try: avg,count=await bot.db.rate_lineup(lineup_id,interaction.user.id,int(stars))
    except ValueError as exc: await interaction.response.send_message(f"❌ {exc}",ephemeral=True); return
    await interaction.response.send_message(f"⭐ 已評分 {stars} 星，目前平均 **{avg}/5**（{count} 人）。",ephemeral=True)

@bot.tree.command(name="comments", description="查看 Lineup 留言")
@app_commands.guild_only()
async def comments(interaction: discord.Interaction, lineup_id: int) -> None:
    rows=await bot.db.comments(lineup_id)
    if not rows: await interaction.response.send_message('目前沒有留言。',ephemeral=True); return
    lines=[f"**{r['user_name']}**｜{truncate(r['body'],180)}" for r in reversed(rows)]
    await interaction.response.send_message(embed=discord.Embed(title=f"💬 Lineup #{lineup_id} 留言",description='\n\n'.join(lines),color=discord.Color.blurple()),ephemeral=True)

@bot.tree.command(name="follow_author", description="追蹤或取消追蹤 Lineup 作者")
@app_commands.guild_only()
async def follow_author(interaction: discord.Interaction, member: discord.Member) -> None:
    try: added=await bot.db.toggle_follow(interaction.user.id,member.id)
    except ValueError as exc: await interaction.response.send_message(f"❌ {exc}",ephemeral=True); return
    await interaction.response.send_message(f"{'✅ 已追蹤' if added else '已取消追蹤'} {member.mention}。",ephemeral=True)

@bot.tree.command(name="following_feed", description="查看你追蹤作者的最新 Lineup")
@app_commands.guild_only()
async def following_feed(interaction: discord.Interaction) -> None:
    rows=await bot.db.following_feed(interaction.user.id)
    if not rows: await interaction.response.send_message('追蹤動態目前沒有內容。',ephemeral=True); return
    view=SearchResultView(bot,rows,interaction.user.id); await interaction.response.send_message(embed=lineup_embed(rows[0],1,len(rows)),view=view,ephemeral=True)

@bot.tree.command(name="history", description="查看最近瀏覽過的 Lineup")
@app_commands.guild_only()
async def history(interaction: discord.Interaction) -> None:
    rows=await bot.db.history(interaction.user.id)
    if not rows: await interaction.response.send_message('目前沒有瀏覽紀錄。',ephemeral=True); return
    view=SearchResultView(bot,rows,interaction.user.id); await interaction.response.send_message(embed=lineup_embed(rows[0],1,len(rows)),view=view,ephemeral=True)

@bot.tree.command(name="for_you", description="根據收藏推薦 Lineup")
@app_commands.guild_only()
async def for_you(interaction: discord.Interaction) -> None:
    rows=await bot.db.recommendation(interaction.user.id)
    if not rows: await interaction.response.send_message('目前沒有足夠資料可推薦。',ephemeral=True); return
    view=SearchResultView(bot,rows,interaction.user.id); await interaction.response.send_message(embed=lineup_embed(rows[0],1,len(rows)),view=view,ephemeral=True)

@bot.tree.command(name="replay", description="以逐步模式播放一筆 Lineup")
@app_commands.guild_only()
async def replay_command(interaction: discord.Interaction, lineup_id: int) -> None:
    rows=await bot.db.smart_search(str(lineup_id))
    row=next((x for x in rows if x['id']==lineup_id),None)
    if row is None:
        async with await bot.db.connect() as db: row=await (await db.execute("SELECT l.*,0 AS like_count FROM lineups l WHERE id=? AND status='approved'",(lineup_id,))).fetchone()
    if not row: await interaction.response.send_message('找不到此 Lineup。',ephemeral=True); return
    view=ReplayView(row,interaction.user.id); await interaction.response.send_message(embed=view.embed(),view=view,ephemeral=True)

@bot.tree.command(name="reports", description="管理員查看待處理檢舉")
@app_commands.guild_only()
async def reports(interaction: discord.Interaction) -> None:
    if not admin_check(interaction): await interaction.response.send_message('❌ 你沒有管理權限。',ephemeral=True); return
    rows=await bot.db.open_reports()
    if not rows: await interaction.response.send_message('✅ 沒有待處理檢舉。',ephemeral=True); return
    lines=[f"`#{r['id']}` Lineup `#{r['lineup_id']}` **{truncate(r['title'],35)}**｜{r['reporter_name']}：{truncate(r['reason'],90)}" for r in rows]
    await interaction.response.send_message(embed=discord.Embed(title='🚩 待處理檢舉',description='\n'.join(lines),color=discord.Color.orange()),ephemeral=True)

@bot.tree.command(name="resolve_report", description="管理員處理檢舉")
@app_commands.describe(report_id="檢舉編號", action="resolved 或 dismissed", note="處理說明")
@app_commands.guild_only()
async def resolve_report(interaction: discord.Interaction, report_id: int, action: str, note: str='') -> None:
    if not admin_check(interaction): await interaction.response.send_message('❌ 你沒有管理權限。',ephemeral=True); return
    try: ok=await bot.db.resolve_report(report_id,interaction.user.id,action.lower(),note)
    except ValueError: await interaction.response.send_message('action 只能是 resolved 或 dismissed。',ephemeral=True); return
    if ok: await bot.db.add_audit(interaction.user.id,'resolve_report','report',str(report_id),f'{action}: {note}')
    await interaction.response.send_message('✅ 已處理。' if ok else '❌ 找不到未處理的檢舉。',ephemeral=True)

@bot.tree.command(name="submit_media", description="直接使用 Discord 附件投稿 Lineup")
@app_commands.describe(map_name="地圖",agent_name="角色",side="attack/defense/both",ability="技能",title="標題",start_position="起點",target_position="落點",media="圖片或影片附件",steps="操作步驟")
@app_commands.guild_only()
async def submit_media(interaction: discord.Interaction, map_name: str, agent_name: str, side: str, ability: str, title: str, start_position: str, target_position: str, media: discord.Attachment, steps: str='') -> None:
    if isinstance(interaction.user, discord.Member) and not can_upload(interaction.user):
        await interaction.response.send_message(f"❌ 你需要 <@&{UPLOAD_ROLE_ID}> 身分組才能投稿。", ephemeral=True)
        return
    side=side.lower().strip()
    if side not in SIDE_LABELS: await interaction.response.send_message('side 只能是 attack、defense 或 both。',ephemeral=True); return
    is_image=(media.content_type or '').startswith('image/')
    is_video=(media.content_type or '').startswith('video/')
    if not (is_image or is_video): await interaction.response.send_message('附件必須是圖片或影片。',ephemeral=True); return
    lineup_id=await bot.db.insert_submission({'map_name':map_name,'agent_name':agent_name,'side':side,'ability':ability,'title':title,'start_position':start_position,'target_position':target_position,'aim_description':'','steps':steps,'difficulty':'medium','image_url':media.url if is_image else None,'video_url':media.url if is_video else None,'source_url':media.url,'submitter_id':interaction.user.id,'submitter_name':str(interaction.user),'status':'pending'})
    await interaction.response.send_message(f'✅ 附件投稿成功，編號 **#{lineup_id}**，等待管理員審核。',ephemeral=True)


@bot.tree.command(name="system_check", description="檢查 V100 系統與資料庫完整性")
@app_commands.guild_only()
async def system_check(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    integrity = await bot.db.integrity_check()
    stats = await bot.db.database_stats()
    db_path = Path(DATABASE_PATH)
    size_mb = round(db_path.stat().st_size / 1024 / 1024, 2) if db_path.exists() else 0
    healthy = integrity.lower() == "ok"
    embed = discord.Embed(
        title="🛡️ V100 系統完整性檢查",
        color=discord.Color.green() if healthy else discord.Color.red(),
    )
    embed.add_field(name="資料庫完整性", value=f"`{integrity}`", inline=False)
    embed.add_field(name="已發布 Lineup", value=str(stats.get("approved", 0)))
    embed.add_field(name="待審核", value=str(stats.get("pending", 0)))
    embed.add_field(name="收藏數", value=str(stats.get("favorites", 0)))
    embed.add_field(name="評分數", value=str(stats.get("ratings", 0)))
    embed.add_field(name="未處理檢舉", value=str(stats.get("reports_open", 0)))
    embed.add_field(name="資料庫大小", value=f"{size_mb} MB")
    embed.add_field(name="版本", value=BOT_VERSION, inline=False)
    await interaction.followup.send(embed=embed, ephemeral=True)


@bot.tree.command(name="optimize_db", description="管理員最佳化 Lineup 資料庫")
@app_commands.guild_only()
async def optimize_db(interaction: discord.Interaction) -> None:
    if not admin_check(interaction):
        await interaction.response.send_message("❌ 你沒有管理權限。", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        backup = await asyncio.to_thread(bot.create_backup)
        await bot.db.optimize()
        integrity = await bot.db.integrity_check()
        await bot.db.add_audit(
            interaction.user.id, "optimize_db", "database", DATABASE_PATH,
            f"backup={backup.name}; integrity={integrity}"
        )
    except Exception as exc:
        log.exception("Database optimization failed")
        await interaction.followup.send(f"❌ 最佳化失敗：{type(exc).__name__}", ephemeral=True)
        return
    await interaction.followup.send(
        f"✅ 資料庫已安全備份並完成最佳化。\n完整性：`{integrity}`\n備份：`{backup.name}`",
        ephemeral=True,
    )


@bot.tree.error
async def on_app_command_error(
    interaction: discord.Interaction, error: app_commands.AppCommandError
) -> None:
    log.exception("App command error", exc_info=error)
    message = "❌ 執行時發生錯誤，請稍後再試。"
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)


if __name__ == "__main__":
    if not TOKEN:
        raise RuntimeError("找不到 DISCORD_BOT_TOKEN，請先設定 .env")
    bot.run(TOKEN, log_handler=None)
