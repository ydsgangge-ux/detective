from __future__ import annotations

import pytest

from engine import db
from engine.ingest import parser


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    db_path = tmp_path / "detective.db"
    monkeypatch.setattr(db, "_db_path", lambda: db_path)
    monkeypatch.setattr(parser, "ROOT", tmp_path)
    db._CONNECTION = None
    db.init_db()
    yield db
    db.close()
