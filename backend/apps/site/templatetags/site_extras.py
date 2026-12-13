"""站点模板标签（unify-django-app task 5.1）。

只放与「页面是哪种路径」有关的判断和数字格式化；页面要说什么的事实
一律来自投影，不在这里编。
"""

from django import template

register = template.Library()


@register.filter
def startswith(value: str, prefix: str) -> bool:
    """路径前缀判断：导航高亮用（/report/ 前缀覆盖 /report/2024/）。"""
    return str(value).startswith(prefix)


@register.filter
def zh_int(value) -> str:
    """zh-CN 千分位整数（TS toLocaleString('zh-CN') 的等价形态）。"""
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value)


@register.filter
def get_item(dictionary, key):
    """字典按键取值（模板里做 yearStats[year] 查找用）。"""
    return dictionary.get(key)


@register.filter
def pct(value) -> str:
    """带符号的百分比展示（红涨绿跌的着色由模板 class 处理）。"""
    if value is None or value == "":
        return "尚未到期"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    sign = "+" if number > 0 else ""
    return f"{sign}{number}%"


@register.filter
def json_attr(value) -> str:
    """结构化数据序列化成 HTML data 属性安全的字符串（回放时间表用）。

    引号转义成实体后必须 mark_safe：否则 Django 再转义一层，浏览器解码一次
    拿到的仍是 &quot;，JSON.parse 直接失败。
    """
    import json

    from django.utils.safestring import mark_safe

    try:
        return mark_safe(json.dumps(value, ensure_ascii=False).replace('"', "&quot;"))
    except (TypeError, ValueError):
        return mark_safe("[]")


@register.filter
def div1000000(value) -> str:
    """micros 成本换算成元，保留 4 位；None 与 0 是两种事实，由模板分支处理。"""
    try:
        return f"{int(value) / 1_000_000:.4f}"
    except (TypeError, ValueError):
        return str(value)


@register.filter
def json_debug(value) -> str:
    """调试用的结构化数据展示：缩进 JSON，序列化失败就回退 str。"""
    import json

    try:
        return json.dumps(value, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return str(value)
