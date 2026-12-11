"""金标抽样命令（task 3.8）。

    manage.py gold [--target 40]

生成待标注清单与空白模板；重跑不覆盖已编辑的模板。
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.claims.gold import select_gold_videos, write_gold_set
from apps.claims.pipeline import load_transcripts


class Command(BaseCommand):
    help = "生成分层抽样的金标待标注清单（高频月 / 低频月 / 长转录 / 访谈型）"

    def add_arguments(self, parser):
        parser.add_argument("--target", type=int, default=40, help="目标视频数")

    def handle(self, *args, **options):
        target = options["target"]
        videos = load_transcripts(settings.TRANSCRIPTS_DIR)
        selected = select_gold_videos(videos, target)
        gold_dir = Path(settings.GOLD_DIR)
        write_gold_set(gold_dir, selected, videos)
        self.stdout.write(f"[gold] 选出 {len(selected)} / {len(videos)} 个视频 → {gold_dir}")
