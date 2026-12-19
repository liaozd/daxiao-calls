"""匿名提问的来源记录（specs/anonymous-asking「来源记录」）。

访客地址只在位于反向代理之后时取 ``X-Real-IP``：站点入口用它把真实对端地址覆盖
进去，所以在入口之后是可信的；``X-Forwarded-For`` 的第一段由客户端控制，不采信。
"""

import ipaddress

from django.conf import settings

from apps.agent.services import geo

USER_AGENT_MAX = 300


def _parse(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        address = ipaddress.ip_address(raw.strip())
    except ValueError:
        return None
    # IPv4 映射的 IPv6（::ffff:1.2.3.4）归一为 IPv4
    mapped = getattr(address, "ipv4_mapped", None)
    return str(mapped or address)


def client_ip(request) -> str | None:
    """访客的地址；请求头缺失或非法时回退到对端地址，都读不出则为 None。"""
    behind_proxy = getattr(settings, "BEHIND_REVERSE_PROXY", False)
    forwarded = request.headers.get("X-Real-IP") if behind_proxy else None
    return _parse(forwarded) or _parse(request.META.get("REMOTE_ADDR"))


def record(request) -> dict:
    """写入 ``AnonymousAsk`` 的来源字段。"""
    ip = client_ip(request)
    region, isp = geo.resolve(ip)
    return {
        "ip": ip,
        "region": region,
        "isp": isp,
        "user_agent": (request.headers.get("User-Agent") or "")[:USER_AGENT_MAX],
    }
