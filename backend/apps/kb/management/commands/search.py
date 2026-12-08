"""检索命令：把三路召回的结果连同样板元数据一起吐出来。

这个命令是引用链路的可执行证明：一条命中如果拿不出可用的定位符与逐字原文，
后面的逐字闸门就无法校验，答案也就不该发布。所以这里输出的形态与闸门
期望的输入形态严格一致，`--json` 直接喂给上层。
"""

import json

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.kb.services.retrieval import search


class Command(BaseCommand):
    help = "在语料中检索并输出命中片段、定位符与文档溯源元数据"

    def add_arguments(self, parser):
        parser.add_argument("query", help="查询文本，支持点位 / 日期 / BV 号")
        parser.add_argument("--corpus", action="append", dest="corpus_keys", default=None)
        parser.add_argument(
            "--from", dest="date_from", default=None, help="发布日期下界 YYYY-MM-DD"
        )
        parser.add_argument("--to", dest="date_to", default=None, help="发布日期上界 YYYY-MM-DD")
        parser.add_argument("--top", type=int, default=None, help="返回条数")
        parser.add_argument("--json", action="store_true", help="输出 JSON，供上层直接构造引用")

    def handle(self, *args, **options):
        cfg = settings.RETRIEVAL
        result = search(
            options["query"],
            k_keyword=cfg["keyword_top_k"],
            k_pinyin=cfg["keyword_top_k"],
            k_fused=options["top"] or cfg["fused_top_k"],
            rrf_k=cfg["rrf_k"],
            low_relevance_threshold=cfg["low_relevance_threshold"],
            corpus_keys=options["corpus_keys"],
            date_from=options["date_from"],
            date_to=options["date_to"],
        )

        rows = []
        for hit, fused in result.ranked():
            rows.append(
                {
                    "rank": len(rows) + 1,
                    "score": round(fused.score, 6),
                    "channels": list(fused.channels),
                    "chunk_id": hit.chunk_id,
                    "text": hit.text,
                    "locator": hit.locator,
                    "document": {
                        "external_id": hit.external_id,
                        "title": hit.title,
                        "published_at": hit.published_at.isoformat() if hit.published_at else None,
                    },
                }
            )

        payload = {
            "query": options["query"],
            "scopes": {k: v for k, v in result.scopes.items() if v},
            "vector_channel": {"available": result.vector[0], "detail": result.vector[1]},
            "effective": rows,
            "low_relevance": len(result.outcome.low_relevance),
            "top_k": result.outcome.top_k,
        }

        if options["json"]:
            self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
            return

        available, detail = result.vector
        self.stdout.write(
            f"查询：{options['query']}   作用域：{payload['scopes'] or '全语料'}   "
            f"语义通道：{'可用' if available else '不可用'}（{detail}）"
        )
        if not rows:
            # 空结果与「通道不可用」必须说清楚是哪一种，否则会被读成「语料里没有」
            self.stdout.write(self.style.WARNING("无有效命中"))
            return
        for row in rows:
            doc = row["document"]
            self.stdout.write(
                f"\n#{row['rank']} [{'+'.join(row['channels'])}] score={row['score']}"
                f"  {doc['published_at']} {doc['external_id']}"
                f"  {doc['title'][:40]}"
            )
            locator = row["locator"]
            shown = {k: v for k, v in sorted(locator.items()) if k != "quote_hint"}
            self.stdout.write(
                "    定位符：" + " ".join(f"{k}={v}" for k, v in shown.items())
            )
            snippet = row["text"].replace("\n", "⏎")
            self.stdout.write(f"    原文：{snippet[:150]}{'…' if len(snippet) > 150 else ''}")
