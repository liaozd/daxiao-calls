"""答案页的呈现投影（task 5.7）。

页面上每一件声明都必须是**运行自己产生的事实**，而不是模板里现编的句子：

- 「AI 抽取可能有误」不是套话：抽取、逐字校验、语义标注全部由模型参与，闸门只保证
  引用能在源文本里找到，不保证模型对整段口播的理解正确。这句话与检索时间、来源
  一起出现，读者才知道自己看的是什么时间的哪一份语料。
- 引用必须能点回逐字上下文与原始出处：一条不能核对的引用，与模型自由文本没有区别。

定位符的回读复用编排层同一个 ``lookup_source``：闸门判定看的那份原文与给读者看的
那份必须是同一份，否则绿勾和正文可能对着不同的文本。
"""

from apps.agent.models import ModelCallRecord, Run, RunEvent
from apps.agent.services import framing, grounding, market_evidence
from apps.agent.services.graph import lookup_source
from apps.agent.services.semantic_label import SemanticLabel
from apps.agent.services.trace import trace_view
from apps.kb.models import Chunk, IngestRun

# 上下文窗口：够看清一句话的前后语义，又不会把整块转录倒进页面
CONTEXT_CHARS = 90

DISCLAIMER_EXTRACTION = (
    "结论由 AI 从公开口播转录中抽取，可能有误；下面的引用是逐字原文，可点开核对上下文。"
)
DISCLAIMER_NOT_ADVICE = "本平台只做溯源与核对，不构成投资建议，也不构成对任何买卖时点的判断。"
# 分身模式追加的第三条：真人分身属高敏呈现，与模式标识一样是模板强制项，
# 不依赖模型在答案里自觉声明
DISCLAIMER_PERSONA = "本页回答由 AI 分身以李大霄的口吻生成，非李大霄本人；观点均来自可溯源的引用。"

DISCLAIMERS = (DISCLAIMER_EXTRACTION, DISCLAIMER_NOT_ADVICE)

# 润色被复核网关降级时的回退说明（specs/persona-answer「声明与模式标识强制呈现」）
PERSONA_FALLBACK_NOTE = "分身润色未通过复核，已回退中性答案。"

def _label_name(raw: str) -> str:
    """标注的中文名取自语义层自己的映射：呈现层不另存一份标签字典，
    否则语义层加一类宣目，页面上就会出现一个没人认识的英文串。"""
    try:
        return SemanticLabel(raw).display
    except ValueError:
        return raw or ""


def _locator_of(payload: dict) -> tuple[str, str]:
    locator = payload.get("locator") or {}
    return str(locator.get("ref") or ""), str(locator.get("bv") or "")


def _source_of(run_id: int, ref: str, bv: str) -> dict:
    """引用背后的文档事实：BV 号、标题、发布日期、原始出处，以及可点开的块坐标。"""
    source = {
        "ref": ref,
        "bv": bv,
        "title": "",
        "date": None,
        "url": "",
        "chunk_pk": None,
        "ordinal": None,
        "corpus": "",
        "unresolved": False,
    }
    kind, _, ident = ref.partition(":")
    if kind == "chunk" and ident.isdigit():
        row = (
            Chunk.objects.select_related("document__corpus")
            .filter(pk=int(ident))
            .values(
                "pk",
                "ordinal",
                "document__external_id",
                "document__title",
                "document__published_at",
                "document__meta",
                "document__corpus__display_name",
            )
            .first()
        )
        if row is None:
            # 语料后来被重建：引用仍然照原样呈现，但明确说它已无法回读，
            # 而不是悄悄留一个点开就 404 的链接
            source["unresolved"] = True
            return source
        meta = row["document__meta"] or {}
        source |= {
            "chunk_pk": row["pk"],
            "ordinal": row["ordinal"],
            "bv": row["document__external_id"],
            "title": row["document__title"],
            "date": row["document__published_at"],
            "url": str(meta.get("url") or ""),
            "corpus": row["document__corpus__display_name"],
        }
        return source
    if kind == "spill":
        source["title"] = "本次运行的工具输出"
        return source
    if bv:
        source["bv"] = bv
    return source


def citation_blocks(run: Run) -> list[dict]:
    """闸门通过的引用，按日志顺序，带上语义标注与可点开的出处。

    只取闸门的判定事件：校验阶段那条同 locator 的事件带的是标注结果，把它并进来
    而不是另起一块，读者看到的才是「一条引用 + 我们怎么归类它」。标注事件在判定
    事件之后落库，所以先整体收一遍标注，再按顺序出块 —— 一边扫一边取会漏掉标注。
    """
    rows = list(
        RunEvent.objects.filter(run=run, kind=RunEvent.Kind.CITATION).order_by("seq")
    )
    labels: dict[str, dict] = {}
    for event in rows:
        payload = event.payload or {}
        if payload.get("kind") == "label":
            ref, bv = _locator_of(payload)
            labels[ref or bv] = payload

    blocks: list[dict] = []
    for event in rows:
        payload = event.payload or {}
        if payload.get("kind") == "label":
            continue
        ref, bv = _locator_of(payload)
        verdict = str(payload.get("verdict") or "")
        if not verdict or not grounding.CitationVerdict(verdict).accepted:
            continue
        label = labels.get(ref or bv) or {}
        blocks.append(
            {
                "seq": event.seq,
                "citation": {
                    "verbatim": payload.get("verbatim", ""),
                    "corrected": payload.get("corrected", ""),
                    "corrected_label": grounding.CORRECTED_LABEL,
                    "verdict": verdict,
                    "locator": payload.get("locator") or {},
                    "char_offset": payload.get("char_offset"),
                    "reason": payload.get("reason", ""),
                },
                "source": _source_of(run.pk, ref, bv),
                "label": _label_name(str(label.get("label") or "")),
                "label_counted": bool(label.get("counted")),
                "label_overridden": bool(label.get("overridden")),
                "label_reason": str(label.get("reason") or ""),
            }
        )
    return blocks


def provenance(run: Run, blocks: list[dict]) -> dict:
    """数据来源与检索时间：读者判断「这份结论新不新、覆盖到哪」的唯一线索。"""
    corpora = sorted({b["source"]["corpus"] for b in blocks if b["source"]["corpus"]})
    latest = IngestRun.objects.order_by("-started_at").first()
    return {
        "corpora": corpora,
        "corpus_line": "、".join(corpora) if corpora else "尚未取回可核对的语料块",
        "ingest_at": latest.finished_at or latest.started_at if latest else None,
        "ingest_chunks": latest.chunks_written if latest else None,
        "started_at": run.started_at,
        "finished_at": run.finished_at or run.created_at,
        "embedding_model": (latest.embedding_model if latest else "") or "",
    }


def persona_view(run: Run) -> dict:
    """分身层的呈现事实：一切来自运行自己的事件，不是模板现编。

    applied 与 degraded 都以 persona_gate 事件的裁定为准 —— 事件日志是单一事实
    来源，模板不自己猜「这次润色成没成」。
    """
    enabled = run.mode == Run.Mode.PERSONA
    if not enabled:
        return {"enabled": False, "applied": False, "fallback": False, "fallback_note": ""}
    gate = (
        RunEvent.objects.filter(run=run, kind=RunEvent.Kind.PERSONA_GATE)
        .order_by("-seq")
        .first()
    )
    outcome = str((gate.payload or {}).get("outcome") or "") if gate else ""
    applied = outcome == "applied"
    # 只要有一次裁定不是「应用润色稿」，页面就必须说明回退：宁可多说，不可让
    # 读者把中性答案当成润色稿
    fallback = bool(outcome) and not applied
    return {
        "enabled": True,
        "applied": applied,
        "fallback": fallback,
        "fallback_note": PERSONA_FALLBACK_NOTE if fallback else "",
        "degraded_reason": (
            str((gate.payload or {}).get("reason") or "") if fallback else ""
        ),
    }


# 核对种类与裁定极性的展示词：取自服务自己的映射，呈现层不另存一份字典
CHECK_KIND_DISPLAY = {"level": "点位核对", "direction": "方向核对", "none": "核对"}
DIRECTION_DISPLAY = {"up": "看涨", "down": "看跌"}
WINDOW_STATUS_DISPLAY = {"fulfilled": "已兑现", "unfulfilled": "未兑现", "immature": "尚未到期"}


def verdict_cards(run: Run) -> list[dict]:
    """核对结论卡（specs/evidence-judgment「依据链呈现」）。

    裁定文字只取计算结果（check 事件的 payload），MUST NOT 取自答案正文 ——
    正文与计算相左时，卡片照常亮出计算的结论。链上每个环节带出处与口径。
    """
    cards: list[dict] = []
    for event in RunEvent.objects.filter(
        run=run, kind=RunEvent.Kind.CHECK
    ).order_by("seq"):
        payload = event.payload or {}
        verdict = str(payload.get("verdict") or "")
        ref = str(payload.get("ref") or "")
        bv = str(payload.get("bv") or "")
        cards.append(
            {
                "seq": event.seq,
                "claim": str(payload.get("claim") or ""),
                "kind_display": CHECK_KIND_DISPLAY.get(
                    str(payload.get("kind") or ""), "核对"
                ),
                "level": payload.get("level"),
                "direction_display": DIRECTION_DISPLAY.get(
                    str(payload.get("direction") or ""), ""
                ),
                "claim_date": payload.get("claim_date"),
                "date_source_display": framing.DATE_SOURCE_DISPLAY.get(
                    str(payload.get("date_source") or ""),
                    str(payload.get("date_source") or "未知"),
                ),
                "date_note": str(payload.get("date_note") or ""),
                "verdict": verdict,
                "verdict_display": market_evidence.VERDICT_DISPLAY.get(
                    verdict, verdict or "未知"
                ),
                "windows": [
                    window
                    for window in (payload.get("windows") or [])
                    if isinstance(window, dict)
                ],
                "window_status_display": WINDOW_STATUS_DISPLAY,
                "reason": str(payload.get("reason") or ""),
                "caliber": str(payload.get("caliber") or ""),
                "source": _source_of(run.pk, ref, bv),
            }
        )
    return cards


def revision_view(run: Run) -> dict:
    """修订层的呈现事实（specs/answer-grounding「修订留痕」）。

    触发原因来自 revision 事件；各轮草稿来自该轮作答的模型调用记录 ——
    两稿对照的素材全部是运行自己产生的事实。
    """
    events = list(
        RunEvent.objects.filter(run=run, kind=RunEvent.Kind.REVISION).order_by("seq")
    )
    if not events:
        return {"count": 0, "events": [], "drafts": []}
    starts = list(
        RunEvent.objects.filter(run=run, stage="answerer", kind=RunEvent.Kind.STAGE_START)
        .order_by("seq")
        .values_list("seq", flat=True)
    )
    drafts = []
    for record in ModelCallRecord.objects.filter(run=run, stage="answerer").order_by("seq"):
        attempt = sum(1 for start in starts if start < record.seq) or 1
        drafts.append(
            {"seq": record.seq, "attempt": attempt, "answer": record.output_text}
        )
    return {
        "count": len(events),
        "events": [
            {
                "seq": event.seq,
                "attempt": (event.payload or {}).get("attempt"),
                "triggers": list((event.payload or {}).get("triggers") or []),
            }
            for event in events
        ],
        "drafts": drafts,
    }


def eval_score_view(run: Run) -> dict:
    """评测写回（specs/agent-evaluation「评分写回运行」）：页面显示用例与逐项得分。"""
    score = getattr(run, "eval_score", None)
    if score is None:
        return {"exists": False}
    aspects = [
        {"key": key, "label": label, "value": score.scores.get(key)}
        for key, label in (
            ("route_correct", "路由"),
            ("refusal_correct", "拒答"),
            ("verdicts_correct", "裁定"),
            ("sources_correct", "来源"),
        )
    ]
    return {"exists": True, "case_id": score.case_id, "aspects": aspects}


def feedback_view(run: Run) -> dict:
    """用户反馈呈现：以最新一条为准，历史保留可查（后台可见全部）。"""
    latest = run.feedback.order_by("-created_at").first()
    if latest is None:
        return {"exists": False}
    return {
        "exists": True,
        "verdict": latest.verdict,
        "verdict_display": latest.get_verdict_display(),
        "note": latest.note,
        "created_at": latest.created_at,
        "total": run.feedback.count(),
    }


def run_view(run: Run) -> dict:
    blocks = citation_blocks(run)
    refused = bool(run.refusal_kind) or run.status == Run.Status.REFUSED
    persona = persona_view(run)
    disclaimers = DISCLAIMERS + ((DISCLAIMER_PERSONA,) if persona["enabled"] else ())
    return {
        "run": run,
        "question": run.question,
        "status": run.get_status_display(),
        "answer": run.answer,
        "refused": refused,
        "refusal": {
            "kind": run.get_refusal_kind_display(),
            "reason": run.refusal_reason,
        },
        "verdicts": verdict_cards(run),
        "revisions": revision_view(run),
        "trace": trace_view(run),
        "eval_score": eval_score_view(run),
        "feedback": feedback_view(run),
        "citations": blocks,
        "provenance": provenance(run, blocks),
        "disclaimers": disclaimers,
        "route": run.route,
        "cost_note": _cost_note(run),
        "mode": run.mode,
        "persona": persona,
    }


def _cost_note(run: Run) -> str:
    if run.cost_micros is None:
        return "本次运行的调用成本无法计价"
    return f"本次运行的调用成本约 {run.cost_micros / 1_000_000:.4f} 元"


def source_view(run: Run, seq: int) -> dict | None:
    """点开引用看到的逐字上下文：命中片段标出来，前后各给一段。"""
    event = RunEvent.objects.filter(
        run=run, seq=seq, kind=RunEvent.Kind.CITATION
    ).first()
    if event is None:
        return None
    payload = event.payload or {}
    ref, bv = _locator_of(payload)
    verbatim = str(payload.get("verbatim") or "")
    text = lookup_source(run.pk, ref, bv) or ""
    offset = payload.get("char_offset")
    located = isinstance(offset, int) and bool(verbatim) and text.startswith(verbatim, offset)
    if located:
        before, after = text[:offset], text[offset + len(verbatim) :]
    else:
        # 位置对不上（例如源文本后来被重建）：宁可只呈现引用本身并说明情况，
        # 也不猜一段「看起来像」的上下文
        before, after = "", ""
    return {
        "run": run,
        "question": run.question,
        "seq": seq,
        "verbatim": verbatim,
        "corrected": str(payload.get("corrected") or ""),
        "corrected_label": grounding.CORRECTED_LABEL,
        "before": before[-CONTEXT_CHARS:],
        "after": after[:CONTEXT_CHARS],
        "truncated_before": len(before) > CONTEXT_CHARS,
        "truncated_after": len(after) > CONTEXT_CHARS,
        "located": located,
        "offset": offset if located else None,
        "source": _source_of(run.pk, ref, bv),
        "disclaimers": DISCLAIMERS,
    }
