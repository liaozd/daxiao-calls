"""`data/index.json` → IndexBar 行的纯解析。

这个文件的唯一职责是把已抓好的日线 JSON 变成可入库、且点位判定可信的行。
「点位是否被触及」直接读 high/low，所以 OHLC 自洽性不是洁癖：一行不自洽的数据
会让 first_touch 给出错误的「未触及」，进而错误地判定一个预测失败。
"""

import itertools
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

# 模型字段是 DecimalField(decimal_places=2)，入库前就对齐到同一精度，
# 避免 float → Decimal 直接构造带进二进制误差（Decimal(96.05) == 96.0499999999999971...）
PLACES = Decimal("0.01")


@dataclass(frozen=True)
class BarRow:
    date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


@dataclass(frozen=True)
class BarIssue:
    """一行数据的问题。kind 决定调用方该不该把它当致命错误。"""

    index: int
    kind: str
    reason: str
    raw: Any = None


@dataclass(frozen=True)
class BarsResult:
    rows: tuple[BarRow, ...]
    issues: tuple[BarIssue, ...]
    duplicates: tuple[date, ...]
    largest_gap_days: int

    @property
    def repaired(self) -> int:
        return sum(1 for i in self.issues if i.kind == "ohlc_repaired")

    @property
    def rejected(self) -> int:
        return sum(1 for i in self.issues if i.kind in ("unparsable", "non_positive"))

    @property
    def first_date(self) -> date | None:
        return self.rows[0].date if self.rows else None

    @property
    def last_date(self) -> date | None:
        return self.rows[-1].date if self.rows else None


def _to_decimal(value: Any) -> Decimal | None:
    """数字与数字字符串都接受，其余返回 None。

    经 str() 再构造 Decimal：float 直接构造会把二进制表示误差带进十进制。
    """
    if isinstance(value, bool) or value is None:
        return None
    try:
        return Decimal(str(value)).quantize(PLACES, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return None


def _parse_date(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def parse_bars(payload: Any) -> BarsResult:
    """解析整个 index.json 载荷。

    降级规则（与项目一致：解析永不崩溃，只降级，且降级必须留痕）：

    * 日期不可解析、价格非数字、价格非正 → **整行剔除**。这类行无法定位，
      留着只会污染点位判定。
    * OHLC 不自洽（high 低于 open/close，或 low 高于 open/close）→ **保留并修正**
      到包住四价的包络，记 ``ohlc_repaired``。理由：这种不一致几乎总是 high/low
      字段错了，而 close 是全项目其他环节都在用的字段；剔除整天会让 first_touch
      漏掉一次真实触及，把「说中了」误判成「没说中」，代价高于把区间放宽。
    * 重复日期 → 保留首条，后续丢弃并记 ``duplicate``。
    * 日期非升序 → 排序后记 ``out_of_order``，不剔除。
    """
    if not isinstance(payload, list):
        raise TypeError(f"index.json 顶层应为数组，实得 {type(payload).__name__}")

    rows: list[BarRow] = []
    issues: list[BarIssue] = []

    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            issues.append(BarIssue(index, "unparsable", f"第 {index} 项不是对象", item))
            continue

        day = _parse_date(item.get("date"))
        if day is None:
            issues.append(BarIssue(index, "unparsable", "date 无法解析", item.get("date")))
            continue

        prices = {k: _to_decimal(item.get(k)) for k in ("open", "high", "low", "close")}
        bad = [k for k, v in prices.items() if v is None]
        if bad:
            issues.append(BarIssue(index, "unparsable", f"价格字段非数字：{', '.join(bad)}", item))
            continue
        non_positive = [k for k, v in prices.items() if v <= 0]
        if non_positive:
            issues.append(
                BarIssue(index, "non_positive", f"价格非正：{', '.join(non_positive)}", item)
            )
            continue

        opened, high, low, closed = prices["open"], prices["high"], prices["low"], prices["close"]
        envelope_high = max(high, opened, closed)
        envelope_low = min(low, opened, closed)
        if envelope_high != high or envelope_low != low:
            issues.append(
                BarIssue(
                    index,
                    "ohlc_repaired",
                    f"{day} high/low 未包住 open/close："
                    f"high {high}→{envelope_high}，low {low}→{envelope_low}",
                    item,
                )
            )
            high, low = envelope_high, envelope_low

        rows.append(BarRow(date=day, open=opened, high=high, low=low, close=closed))

    duplicates: list[date] = []
    seen: set[date] = set()
    unique: list[BarRow] = []
    for row in rows:
        if row.date in seen:
            duplicates.append(row.date)
            issues.append(BarIssue(-1, "duplicate", f"{row.date} 重复，保留首条"))
            continue
        seen.add(row.date)
        unique.append(row)

    ordered = sorted(unique, key=lambda r: r.date)
    if [r.date for r in ordered] != [r.date for r in unique]:
        issues.append(BarIssue(-1, "out_of_order", "日期非升序，已排序"))

    return BarsResult(
        rows=tuple(ordered),
        issues=tuple(issues),
        duplicates=tuple(duplicates),
        largest_gap_days=_largest_gap(ordered),
    )


def _largest_gap(rows: list[BarRow]) -> int:
    """相邻两行之间最大的自然日间隔。

    周末与节假日让 3~9 天都属正常，所以这个值只作信号用：
    显著偏大通常意味着抓取中断，而不是市场休市。
    """
    if len(rows) < 2:
        return 0
    return max((later.date - earlier.date).days for earlier, later in itertools.pairwise(rows))


def load_index_file(path: str | Any) -> BarsResult:
    import json
    from pathlib import Path

    return parse_bars(json.loads(Path(path).read_text(encoding="utf-8")))
