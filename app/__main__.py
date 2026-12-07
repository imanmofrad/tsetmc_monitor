"""
اجرا:
  python -m app init-db              ساخت پایگاه داده و جدول‌ها
  python -m app collector [--force]  جمع‌آوری داده در ساعات بازار
  python -m app bot [--dry-run] [--once] [--force]     ربات اعلان صف خرید
  python -m app report [--dry-run] [--once] [--force]  گزارش صف‌ها (تصویر + پیام)
  python -m app check-bale           بررسی توکن و کانال و ارسال پیام آزمایشی
  python -m app stats                تعداد ردیف‌ها و حجم هر جدول
"""

import argparse
import logging
import sys

from . import config


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    p = argparse.ArgumentParser(prog="python -m app")
    p.add_argument("command", choices=["init-db", "collector", "bot", "report",
                                       "check-bale", "stats"])
    p.add_argument("--dry-run", action="store_true", help="پیام‌ها فقط چاپ می‌شوند")
    p.add_argument("--once", action="store_true", help="یک بار اجرا و خروج")
    p.add_argument("--force", action="store_true", help="نادیده گرفتن ساعت بازار")
    args = p.parse_args()

    if args.command == "check-bale":
        from . import bale
        sys.exit(0 if bale.check() else 1)

    from . import db
    if args.command == "init-db":
        db.init_schema(db.connect())
    elif args.command == "stats":
        client = db.connect()
        df = db.query_df(client, """
            SELECT table, sum(rows) AS rows,
                   formatReadableSize(sum(data_compressed_bytes)) AS size
            FROM system.parts WHERE active AND database = {db:String}
            GROUP BY table ORDER BY table""", db=config.CH_DATABASE)
        print(df.to_string(index=False))
    elif args.command == "collector":
        from .collector import Collector
        Collector().run(force=args.force)
    elif args.command == "bot":
        from . import bot
        bot.run(dry_run=args.dry_run, once=args.once, force=args.force)
    elif args.command == "report":
        from . import report
        report.run(dry_run=args.dry_run, once=args.once, force=args.force)


if __name__ == "__main__":
    main()
