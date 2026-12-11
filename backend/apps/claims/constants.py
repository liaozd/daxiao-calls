"""观点域共享常量（unify-django-app task 2.1）。

取值与 scripts/types.ts 一一对应；TS 删除后这里是唯一事实源。
"""

from enum import StrEnum

CLAIM_SCHEMA_VERSION = 3
EXTRACTION_PROMPT_VERSION = "2026-12-01.1"
PUBLISH_CONFIDENCE_THRESHOLD = 0.6

# 全文直抽的分块参数（specs/claim-extraction「全文直抽」）
CHUNK_LIMIT = 8000
CHUNK_OVERLAP = 200

# 合理上证点位区间；越界数字不进入点位层（specs/point-claim-tracking）
POINT_LEVEL_MIN = 500
POINT_LEVEL_MAX = 7000

# 引用对齐容许的编辑距离与引用长度上限（specs/claim-extraction「原文引用完整性」）
QUOTE_MAX_DISTANCE = 3
QUOTE_MAX_CHARS = 120

# 名场面词典（specs/site-extras「名场面回顾」）；零命中词条不展示
FAMOUS_TERMS = (
    "钻石底", "婴儿底", "地球顶", "政策底", "市场底", "估值底", "黄金坑", "循环牛",
    "儿童底", "少年底", "青年底", "壮年底", "W底", "尖底", "双重底",
)

# 启发式态度词典（specs/heuristic-attitude）；仅供展示参考，不进入正式统计
BULL_KEYWORDS = (
    "底部", "买入", "抄底", "上涨", "反弹", "看好", "机会", "牛市", "突破", "加仓",
    "回升", "修复", "上涨空间", "低估", "成立底", "红盘",
)
BEAR_KEYWORDS = (
    "顶部", "卖出", "下跌", "风险", "回避", "熊市", "减仓", "告破", "破位", "调整",
    "压力", "套牢", "下跌空间", "高估", "见顶", "绿盘",
)


class Speaker(StrEnum):
    SELF = "李大霄"
    HOST = "主持人"
    GUEST = "嘉宾"
    THIRD = "第三方"
    UNKNOWN = "未知"


class ClaimStatus(StrEnum):
    CONFIRMED = "confirmed"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"


class ClaimSubject(StrEnum):
    SH_INDEX = "上证指数"
    A_SHARE = "A股大盘"
    HK = "港股"
    SECTOR = "板块"
    STOCK = "个股"
    OTHER = "其他"
    UNKNOWN = "未知"


class ClaimHorizon(StrEnum):
    SHORT = "短期"
    MID = "中期"
    LONG = "长期"
    UNDECLARED = "未声明"


class ClaimCertainty(StrEnum):
    HIGH = "高"
    MID = "中"
    LOW = "低"
    UNKNOWN = "未知"


class ClaimType(StrEnum):
    POINT = "点位"
    TOP_BOTTOM = "顶底"
    SLOGAN = "口号"
    SECTOR_VIEW = "板块观点"
    UNCLASSIFIED = "未分类"


class Direction(StrEnum):
    BULL = "看多"
    BEAR = "看空"
    NEUTRAL = "中性"
