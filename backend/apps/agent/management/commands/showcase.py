"""公开示例的发布与撤回（specs/execution-visualization「公开示例」）。

发布逐次显式进行：``manage.py showcase <id> --on`` 只接受终态运行，
``--off`` 撤回后示例页与匿名片段访问立即失效。同一时刻展示最近一次发布的
示例（design D10：先做单个）。
"""

from django.core.management.base import BaseCommand, CommandError

from apps.agent.models import Run


class Command(BaseCommand):
    help = "发布或撤回一次运行的公开示例（仅终态可发布）"

    def add_arguments(self, parser):
        parser.add_argument("run_id", type=int)
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--on", action="store_true", help="发布为公开示例")
        group.add_argument("--off", action="store_true", help="撤回公开示例")

    def handle(self, *args, **options):
        run_id = options["run_id"]
        run = Run.objects.filter(pk=run_id).first()
        if run is None:
            raise CommandError(f"运行 #{run_id} 不存在")

        if options["off"]:
            if not run.is_showcase:
                self.stdout.write(f"运行 #{run_id} 本就不是公开示例")
                return
            Run.objects.filter(pk=run_id).update(is_showcase=False)
            self.stdout.write(self.style.SUCCESS(f"已撤回运行 #{run_id} 的公开示例"))
            return

        terminal = run.status in {
            Run.Status.ANSWERED,
            Run.Status.REFUSED,
            Run.Status.FAILED,
        }
        if not terminal:
            raise CommandError(
                f"运行 #{run_id} 尚未到终态（{run.get_status_display()}），不能发布"
            )
        Run.objects.filter(pk=run_id).update(is_showcase=True)
        self.stdout.write(self.style.SUCCESS(f"已发布运行 #{run_id} 为公开示例：/demo/"))
