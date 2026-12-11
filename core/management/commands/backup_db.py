"""備份 SQLite 資料庫：uv run manage.py backup_db [--keep 14]

使用 SQLite 的 backup API，網站執行中（WAL 模式）也能取得一致的快照。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandParser
from django.utils import timezone


class Command(BaseCommand):
    help = "備份 SQLite 資料庫到 backups/，只保留最近幾份"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--keep", type=int, default=14, help="保留最近幾份（預設 14）")
        parser.add_argument("--dir", type=Path, default=settings.BASE_DIR / "backups", help="備份資料夾")

    def handle(self, *args: Any, **options: Any) -> None:
        db_path = Path(settings.DATABASES["default"]["NAME"])
        if not db_path.exists():
            self.stdout.write("資料庫還不存在，略過備份")
            return
        out_dir: Path = options["dir"]
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f"db-{timezone.localtime():%Y%m%d-%H%M%S}.sqlite3"
        with sqlite3.connect(db_path) as src, sqlite3.connect(target) as dst:
            src.backup(dst)
        target.chmod(0o600)  # 內含使用者個資
        old = sorted(out_dir.glob("db-*.sqlite3"))[: -options["keep"]] if options["keep"] > 0 else []
        for f in old:
            f.unlink()
        self.stdout.write(self.style.SUCCESS(f"已備份到 {target.relative_to(settings.BASE_DIR) if target.is_relative_to(settings.BASE_DIR) else target}（刪除 {len(old)} 份舊備份）"))
