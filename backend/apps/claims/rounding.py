"""JS ``Number.prototype.toFixed`` 语义的舍入（task 2.6）。

TS 管线所有对外数字（30/90 日涨跌幅、命中率、平均收益）都经过
``Number(x.toFixed(f))``。toFixed 的取整规则与 Python 不同：

- 取整对象是双精度浮点的**精确十进制展开**（0.25 就是精确的 0.25，
  而 0.1 实际是 0.1000000000000000055511...）；
- 恰好落在中点时取**较大的那个候选**（0.25 → 0.3），Python 的 ``round``
  是银行家舍入（0.25 → 0.2）。

差额会直接出现在已发布数字上（如 4000 → 4010 的 30 交易日涨幅），
所以这里用 Decimal 在精确展开上量化：正数 HALF_UP、负数 HALF_DOWN，
等价于「平局向 +∞ 取整」。这是 unify-django-app D4 的红线之一。
"""

from decimal import ROUND_HALF_DOWN, ROUND_HALF_UP, Decimal

__all__ = [
    "js_number_str",
    "js_to_fixed",
    "js_to_fixed_str",
]


def js_number_str(value: float) -> str:
    """JS ``String(number)`` 语义：整值浮点不带小数（0.0 → "0"，100.0 → "100"）。

    TS 模板串里内插数字走这条路，与 f-string 直接渲染 float 的结果不同；
    年度摘要里的命中率文案由此产生差异，必须对齐。
    """
    number = float(value)
    if number.is_integer() and abs(number) < 1e21:
        return str(int(number))
    return repr(number)


def js_to_fixed(value: float, digits: int = 0) -> float:
    """按 toFixed 语义舍入并转回浮点（对应 TS 的 ``Number(x.toFixed(f))``）。"""
    return float(js_to_fixed_str(value, digits))


def js_to_fixed_str(value: float, digits: int = 0) -> str:
    """按 toFixed 语义舍入并保留字符串形态（对应 TS 的 ``x.toFixed(f)``）。"""
    exact = Decimal(float(value))
    quantum = Decimal(1).scaleb(-digits)
    # 平局取较大候选：正数向上（HALF_UP），负数向零（HALF_DOWN）
    rounding = ROUND_HALF_UP if exact >= 0 else ROUND_HALF_DOWN
    return str(exact.quantize(quantum, rounding=rounding))
