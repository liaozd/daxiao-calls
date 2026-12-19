import os

ENV = os.environ.get("DJANGO_ENV", "dev").strip().lower()

match ENV:
    case "prod":
        from .prod import *
    case "test":
        from .test import *
    case "dev":
        from .dev import *
    case _:
        raise RuntimeError(f"未知 DJANGO_ENV：{ENV!r}（可选 dev / test / prod）")
