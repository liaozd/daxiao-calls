"""归属地：由 IP 离线解析出省市与运营商（specs/anonymous-asking「来源记录」）。

读取器是 PyPI 依赖 py-ip2region；IPv4 数据文件不入库，位置由 ``settings.IP2REGION_XDB``
指定（放在哪里见 docs/runbook.md「匿名提问」）。按文件查询，进程内只缓存向量索引
（512 KB），不把整库读进内存——应用容器的内存上限很紧。

归属地只作来源参考：解析不出来、库文件缺失、IPv6 一律记「未知」，绝不阻断提问；
解析在本地完成，不会把访客的 IP 发给任何第三方。
"""

import ipaddress
import threading
from functools import lru_cache

from django.conf import settings

UNKNOWN = "未知"

DATA = settings.IP2REGION_XDB

# 同一个文件句柄被请求线程共用：seek 与 read 必须成对，不能交错
_lock = threading.Lock()


@lru_cache(maxsize=1)
def _open():
    """打开数据文件并载入向量索引；文件缺失或损坏时抛错，由 ``resolve`` 兜住。"""
    import ip2region.searcher as searcher
    import ip2region.util as util

    version = util.version_from_header(util.load_header_from_file(str(DATA)))
    vector_index = util.load_vector_index_from_file(str(DATA))
    return searcher.new_with_vector_index(version, str(DATA), vector_index)


def resolve(ip: str | None) -> tuple[str, str]:
    """返回 (归属地, 运营商)；解析不出一律 ``("未知", "")``。"""
    if not ip:
        return (UNKNOWN, "")
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return (UNKNOWN, "")
    # 库里只有 IPv4；内网、回环、文档专用等非公网地址不查
    if address.version != 4 or not address.is_global:
        return (UNKNOWN, "")
    try:
        searcher = _open()
        with _lock:
            raw = searcher.search(ip)
    except Exception:
        # 库文件缺失、损坏或读不出来：归属地只是参考信息，不能让它挡住一次提问
        return (UNKNOWN, "")
    return _format(raw)


def _format(raw: str) -> tuple[str, str]:
    """库里的记录形如「国家|省份|城市|ISP|国家代码」，缺项写作 0 或空。"""
    if not raw:
        return (UNKNOWN, "")
    country, province, city, isp = (raw.split("|") + [""] * 4)[:4]
    parts: list[str] = []
    for part in (country, province, city):
        # 直辖市的省份与城市同名，只留一个
        if part and part != "0" and (not parts or parts[-1] != part):
            parts.append(part)
    return (" ".join(parts) or UNKNOWN, "" if isp in {"", "0"} else isp)
