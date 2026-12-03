"""The migrations must build exactly the schema the models describe (like `alembic check` in CI)."""

from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

from alembic import command
from app.database import Base

EXPECTED_TABLES = {"users", "categories", "tags", "posts", "post_tags", "comments", "subscribers"}


def alembic_config(connection) -> Config:
    config = Config("alembic.ini")
    config.attributes["connection"] = connection
    return config


def test_upgrade_matches_models_and_downgrade_is_clean(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'migrate.db'}")
    with engine.begin() as connection:
        config = alembic_config(connection)
        command.upgrade(config, "head")
        assert set(inspect(connection).get_table_names()) >= EXPECTED_TABLES
        differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)
        assert differences == [], f"models and migrations differ: {differences}"
        command.downgrade(config, "base")
        assert set(inspect(connection).get_table_names()) <= {"alembic_version"}
        command.upgrade(config, "head")  # and up again


def test_single_migration_head():
    heads = ScriptDirectory.from_config(Config("alembic.ini")).get_heads()
    assert len(heads) == 1, f"more than one migration head: {heads}"
