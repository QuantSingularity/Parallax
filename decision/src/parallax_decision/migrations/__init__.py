"""Bring the database up to the schema this code expects, at start up."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text

# Any number that nothing else in the database locks on.
LOCK = 7262001


async def migrate(engine, revision: str = "head") -> None:
    async with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            # Several instances may start at once: one migrates, the rest wait.
            await connection.execute(text(f"SELECT pg_advisory_xact_lock({LOCK})"))
        await connection.run_sync(_upgrade, revision)


def _upgrade(connection, revision: str) -> None:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent))
    config.attributes["connection"] = connection
    command.upgrade(config, revision)
