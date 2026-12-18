"""The migrations form one line: two revisions with the same parent make `alembic upgrade head` fail."""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

ROOT = Path(__file__).resolve().parent.parent


def test_alembic_has_one_head():
    script = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini")))
    heads = script.get_heads()
    assert len(heads) == 1, f"several Alembic heads {heads}: point the newer migration's down_revision at the other"
