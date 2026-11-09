import tempfile
from pathlib import Path

from isikitabot import db


def use_temp_db(test_case) -> Path:
    """テスト用の一時 DB に切り替え, 終了時に元へ戻す."""
    directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    original = db.db_path()
    path = Path(directory.name) / 'test.db'
    db.configure(path)
    test_case.addCleanup(directory.cleanup)
    test_case.addCleanup(setattr, db, '_db_path', original)
    return path
