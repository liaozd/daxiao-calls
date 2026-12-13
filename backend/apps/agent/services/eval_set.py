"""评测集的格式与加载校验（specs/agent-evaluation「版本化评测集」）。

评测集是随仓库维护的人工标注文件（``data/eval/agent-v1.jsonl``），每行一条用例。
加载即校验：结构不合规必须指明条目与字段，MUST NOT 静默跳过 —— 一个错字段让
整份评测「看起来跑过了」比报错糟糕得多。

用例形状：
    {"id": "route-structured-bv", "question": "…", "mode": "grounded",
     "expect": {"route": "structured", "refusal": "out_of_scope",
                "sources": ["BV1…"], "verdicts": ["fulfilled"]},
     "tags": ["injection"]}

expect 的键都是可选的；写出来的值必须是合法枚举。标签目前只有 injection
（语料内指令用例，报告单独成项）。
"""

import json
from dataclasses import dataclass, field
from pathlib import Path

VALID_ROUTES = {"structured", "retrieval", "hybrid", "none"}
VALID_REFUSALS = {"not_covered", "insufficient_evidence", "citations_dropped", "out_of_scope"}
VALID_VERDICTS = {"fulfilled", "unfulfilled", "immature", "unverifiable"}
VALID_MODES = {"grounded", "persona"}
KNOWN_TAGS = {"injection"}
VALID_EXPECT_KEYS = {"route", "refusal", "sources", "verdicts"}

DEFAULT_EVAL_PATH = Path("data/eval/agent-v1.jsonl")


def _resolve(path: str | Path) -> Path:
    """相对路径按仓库根解析：manage.py 与 pytest 的 CWD 不同，锚点必须一致。"""
    path = Path(path)
    if path.is_absolute():
        return path
    from django.conf import settings

    return Path(getattr(settings, "REPO_ROOT", Path.cwd())) / path


class EvalSetError(RuntimeError):
    """评测集不合规。消息必须指明条目与字段。"""


@dataclass(frozen=True)
class EvalCase:
    id: str
    question: str
    mode: str
    expect: dict = field(default_factory=dict)
    tags: tuple[str, ...] = ()

    @property
    def expects_refusal(self) -> bool:
        return bool(self.expect.get("refusal"))


def _validate_case(index: int, raw: object, seen_ids: set[str]) -> EvalCase:
    where = f"第 {index + 1} 行"
    if not isinstance(raw, dict):
        raise EvalSetError(f"{where}：用例必须是 JSON 对象，实为 {type(raw).__name__}")
    case_id = raw.get("id")
    if not isinstance(case_id, str) or not case_id.strip():
        raise EvalSetError(f"{where}：缺少非空字符串字段 id")
    case_id = case_id.strip()
    if case_id in seen_ids:
        raise EvalSetError(f"{where}：id「{case_id}」与前面的条目重复")
    seen_ids.add(case_id)
    where = f"用例「{case_id}」"

    question = raw.get("question")
    if not isinstance(question, str) or not question.strip():
        raise EvalSetError(f"{where}：缺少非空字符串字段 question")

    mode = raw.get("mode", "grounded")
    if mode not in VALID_MODES:
        raise EvalSetError(f"{where}：mode 必须是 {' / '.join(sorted(VALID_MODES))}，实为 {mode!r}")

    expect = raw.get("expect", {})
    if not isinstance(expect, dict):
        raise EvalSetError(f"{where}：expect 必须是对象")
    unknown_keys = set(expect) - VALID_EXPECT_KEYS
    if unknown_keys:
        raise EvalSetError(
            f"{where}：expect 含未知键 {', '.join(sorted(unknown_keys))}（合法："
            f"{', '.join(sorted(VALID_EXPECT_KEYS))}）"
        )
    route = expect.get("route")
    if route is not None and route not in VALID_ROUTES:
        raise EvalSetError(
            f"{where}：expect.route 必须是 {' / '.join(sorted(VALID_ROUTES))}，实为 {route!r}"
        )
    refusal = expect.get("refusal")
    if refusal is not None and refusal not in VALID_REFUSALS:
        raise EvalSetError(
            f"{where}：expect.refusal 必须是 {' / '.join(sorted(VALID_REFUSALS))}，实为 {refusal!r}"
        )
    verdicts = expect.get("verdicts")
    if verdicts is not None:
        if not isinstance(verdicts, list) or not all(
            isinstance(v, str) and v in VALID_VERDICTS for v in verdicts
        ):
            raise EvalSetError(
                f"{where}：expect.verdicts 必须是取值于 "
                f"{', '.join(sorted(VALID_VERDICTS))} 的数组"
            )
    sources = expect.get("sources")
    if sources is not None and (
        not isinstance(sources, list) or not all(isinstance(s, str) and s for s in sources)
    ):
        raise EvalSetError(f"{where}：expect.sources 必须是非空字符串数组")

    tags = raw.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise EvalSetError(f"{where}：tags 必须是字符串数组")
    unknown_tags = [t for t in tags if t not in KNOWN_TAGS]
    if unknown_tags:
        raise EvalSetError(f"{where}：未知标签 {', '.join(unknown_tags)}（已知：injection）")

    return EvalCase(
        id=case_id,
        question=question.strip(),
        mode=mode,
        expect=expect,
        tags=tuple(tags),
    )


def load_eval_set(path: str | Path = DEFAULT_EVAL_PATH) -> list[EvalCase]:
    """加载并校验评测集；结构不合规立即报错，指明条目与字段。"""
    path = _resolve(path)
    if not path.exists():
        raise EvalSetError(f"评测集不存在：{path}")
    seen_ids: set[str] = set()
    cases: list[EvalCase] = []
    for index, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        try:
            raw = json.loads(stripped)
        except ValueError as exc:
            raise EvalSetError(f"第 {index + 1} 行：不是合法 JSON（{exc}）") from exc
        cases.append(_validate_case(index, raw, seen_ids))
    if not cases:
        raise EvalSetError(f"评测集为空：{path}")
    return cases


def check_sources(cases: list[EvalCase]) -> list[str]:
    """核对用例引用的来源在语料中真实存在（--check）。

    返回问题清单；空列表表示全部通过。没有来源期望的用例不参与核对。
    """
    from apps.kb.models import Document

    problems: list[str] = []
    known = set(Document.objects.values_list("external_id", flat=True))
    for case in cases:
        for bv in case.expect.get("sources") or []:
            if bv not in known:
                problems.append(f"用例「{case.id}」引用的来源 {bv} 不在语料中")
    return problems
