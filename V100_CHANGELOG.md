# V100 World Ultimate Changelog

V100 is the production-stability edition built on top of every V5 feature.

## New in V100

- SQLite online backup API to produce transaction-consistent backups
- Database integrity checks with `PRAGMA integrity_check`
- Database optimization with `PRAGMA optimize` and `ANALYZE`
- `/system_check` command
- `/optimize_db` administrator command
- `/api/v1/stats` monitoring endpoint
- Configurable API result limit
- Configurable logging level
- Graceful API server shutdown
- Version upgraded to `100.0.0-world-ultimate`
- All V5 commands, database migrations, tokens and ID variable names remain compatible

## Compatibility

The following existing Railway variables are preserved:

- `DISCORD_BOT_TOKEN`
- `ADMIN_ROLE_ID`
- `PANEL_CHANNEL_ID`
- `DATABASE_PATH`
- `VALORANT_LOCALE`
- `GUILD_ID`
- `BACKUP_PATH`
- `AUTO_BACKUP_HOURS`
- `PUBLIC_API_KEY`

Optional V100 variables:

- `LOG_LEVEL=INFO`
- `MAX_API_RESULTS=50`
