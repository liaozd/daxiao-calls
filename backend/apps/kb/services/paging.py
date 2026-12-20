"""读者页面的分页（fan-corpus-pages）：地址上的页码与「第几页、有没有上一页 / 下一页」。

三个读者页面（视频列表、词条页、搜索）共用这一套规则，免得各写一遍后对
「页码越界怎么办」给出不同答案。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Page:
    number: int
    size: int
    total: int

    @property
    def pages(self) -> int:
        return max(1, -(-self.total // self.size))

    @property
    def offset(self) -> int:
        return (self.number - 1) * self.size

    @property
    def has_prev(self) -> bool:
        return self.number > 1

    @property
    def has_next(self) -> bool:
        return self.number < self.pages


def page_number(raw, *, total: int, size: int) -> int:
    """页码从 1 起；不是数字、小于 1 或越过最后一页时回到第 1 页，不报错。"""
    text = str(raw or "").strip()
    if not text.isdigit():
        return 1
    number = int(text)
    last = max(1, -(-total // size))
    return number if 1 <= number <= last else 1
