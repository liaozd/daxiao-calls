"""解析契约：每种来源都要产出这个统一结构，入库器只认它。

契约存在的原因是「加一种语料」不该改动检索与准入：来源差异全部收敛在
parser 里，出 parser 之后只有统一的文本、行序与定位坐标。
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Any


@dataclass(frozen=True)
class ParsedVideo:
    """一篇文档的解析结果。

    text 是后续所有定位符的坐标系原点：引用校验、分块偏移、行号都相对它计算，
    因此它一旦确定就不得再被改写（包括「顺手」修正 ASR 误写）。
    """

    external_id: str
    title: str
    published_at: date | None
    text: str
    lines: tuple[str, ...]
    url: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ParseIssue:
    external_id: str
    source_path: str
    reason: str


@dataclass
class ParseResult:
    """单批解析的产出。失败文档被隔离而非中断整批。"""

    videos: list[ParsedVideo] = field(default_factory=list)
    issues: list[ParseIssue] = field(default_factory=list)
