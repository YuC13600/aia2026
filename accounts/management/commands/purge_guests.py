"""刪除過期的訪客帳號與其所有紀錄。用法：uv run manage.py purge_guests --days 7"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from core import services


class Command(BaseCommand):
    help = "刪除超過指定天數未登入的訪客帳號"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--days", type=int, default=services.GUEST_RETENTION_DAYS, help="超過幾天沒有使用就刪除（預設 7）")
        parser.add_argument("--dry-run", action="store_true", help="只列出數量，不實際刪除")

    def handle(self, *args: Any, **options: Any) -> None:
        if options["dry_run"]:
            count = services.stale_guests(options["days"]).count()
            self.stdout.write(f"將刪除 {count} 個訪客帳號（dry run，未刪除）")
            return
        count = services.purge_stale_guests(options["days"])
        self.stdout.write(self.style.SUCCESS(f"已刪除 {count} 個訪客帳號"))
