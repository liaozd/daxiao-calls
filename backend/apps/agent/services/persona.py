"""分身风格手册（specs/persona-answer「风格手册可归因」）。

分身口吻的唯一来源是一份**冻结的、可溯源的**人工策展资产：每个风格样本都是
语料里逐字存在的一句话，带 BV 号出处。不存在「模型自己学口吻」的环节 —— 口吻
来源可溯源是分身层的可信前提。

两条铁律：

1. **样本必须有出处**。模块加载时逐条到 `data/transcripts/` 里核对：样本文本
   必须能在对应 BV 的视频小节里逐字找到。找不到就抛错 —— 缺出处的样本被静默
   使用，等于让分身引用一条不存在的话。
2. **版本 + 摘要双轨**。人工版本号（语义同 prompts 的 `PROMPT_VERSION`）靠人
   维护，内容摘要靠代码计算。改了正文忘升版时，摘要仍然变化，新旧运行照常
   可归因 —— 与提示词注册表同一套约定。

验证读的是仓库里的月度转录文件而不是数据库：手册是代码资产，它的加载校验
不能依赖某次入库批次的状态。
"""

import hashlib
import pathlib
import re
from dataclasses import dataclass, field
from functools import lru_cache

from django.conf import settings

# 人工版本标识：语义为「日期.当日序号」。任何影响样本内容或边界的改动都必须递增。
PERSONA_VERSION = "2026-12-10.1"

_BV_LINE_RE = re.compile(r"^\*\*BV\*\*:\s*(BV[0-9A-Za-z]+)", re.MULTILINE)
_SECTION_RE = re.compile(r"^##\s+", re.MULTILINE)


class PersonaHandbookError(RuntimeError):
    """风格手册不合法：加载即失败，不允许带病运行。"""


@dataclass(frozen=True)
class StyleSample:
    """一个风格样本：语料里逐字存在的一句话，示范某种口吻特征。"""

    text: str
    bv: str
    note: str


@dataclass(frozen=True)
class StyleHandbook:
    """分身口吻的策展清单。

    `self_address` 是分身可以用来称呼自己的词 —— 它们**不构成归因**：复核网关
    对散文不做归因豁免，自称词只供润色提示词使用，不进任何白名单。
    `forbidden` 是给润色角色的禁用边界描述（不是可断言规则；可断言的边界
    由 persona_gate 的确定性规则承担）。
    """

    version: str
    catchphrases: tuple[StyleSample, ...] = ()
    sentence_patterns: tuple[StyleSample, ...] = ()
    self_address: tuple[str, ...] = ("我",)
    forbidden: tuple[str, ...] = field(default_factory=tuple)

    @property
    def samples(self) -> tuple[StyleSample, ...]:
        return self.catchphrases + self.sentence_patterns


HANDBOOK = StyleHandbook(
    version=PERSONA_VERSION,
    catchphrases=(
        StyleSample("钻石底到地球底", "BV1Zt4y1H72W", "点位命名风格：底/顶配形容词"),
        StyleSample("所以才提个儿童底啊", "BV1tF8vzNEwp", "口语化的语气词收尾"),
        StyleSample("提出3000点就是地平线的观点", "BV1qg411t7VV", "「提出NNNN点就是XX的观点」句式"),
    ),
    sentence_patterns=(
        StyleSample("我预测到了2850是婴儿底", "BV1Zt4y1H72W", "第一人称预测句式"),
        StyleSample("全中国可能只有我一个人", "BV1Zt4y1H72W", "自信强调句式"),
        StyleSample("我说从地球顶上同样的一个道理", "BV1Zt4y1H72W", "类比说理句式"),
    ),
    self_address=("我", "本人"),
    forbidden=(
        "不给操作建议（该买、该卖、仓位怎么管）——历史操作表述只能以引用形式出现",
        "不新增引用之外的数字与事实",
        "不扮演成李大霄本人正在实时发布观点：页面已明示这是 AI 分身",
    ),
)


# 语料根按仓库约定直接解析（data/transcripts 路径钉死，my-spider 写入目标），
# 不读 TRANSCRIPTS_DIR 设置项 —— 手册是代码资产，校验对象是仓库里的真实语料；
# 测试把设置覆写到合成数据集也改变不了它（覆写会发生在导入之后，恰好隔离）。
TRANSCRIPTS_ROOT = pathlib.Path(settings.REPO_ROOT) / "data" / "transcripts"


@lru_cache(maxsize=1)
def _sections_by_bv() -> dict[str, str]:
    """BV 号 -> 该视频小节的正文。转录目录缺失时同样 fail-loud。"""
    transcripts = TRANSCRIPTS_ROOT
    if not transcripts.is_dir():
        raise PersonaHandbookError(f"转录目录不存在：{transcripts}")
    sections: dict[str, str] = {}
    for path in sorted(transcripts.glob("*.md")):
        content = path.read_text(encoding="utf-8")
        # 按「## 」标题切小节；每个视频小节的元数据行带 BV 号
        matches = list(_SECTION_RE.finditer(content))
        bounds = [
            (m.start(), (matches[i + 1].start() if i + 1 < len(matches) else len(content)))
            for i, m in enumerate(matches)
        ]
        for start, end in bounds:
            block = content[start:end]
            bv = _BV_LINE_RE.search(block)
            if bv is not None:
                sections[bv.group(1)] = block
    return sections


def resolve_sample(sample: StyleSample) -> None:
    """核对一个样本：BV 能找到，样本文本在该视频小节里逐字存在。"""
    sections = _sections_by_bv()
    block = sections.get(sample.bv)
    if block is None:
        raise PersonaHandbookError(f"风格样本的出处视频不在语料中：{sample.bv}（{sample.text}）")
    if sample.text not in block:
        raise PersonaHandbookError(
            f"风格样本不是该视频的逐字原文：{sample.bv} 里找不到「{sample.text}」"
        )


def validate(handbook: StyleHandbook = HANDBOOK) -> None:
    """加载校验：任何一条样本缺出处或对不上原文都抛错，不静默跳过。"""
    for sample in handbook.samples:
        resolve_sample(sample)


# 模块加载即校验：手册带着无效样本进入运行等于分身在引用不存在的话
validate(HANDBOOK)


def digest() -> str:
    """手册内容摘要：样本、自称与禁用边界全部参与。

    与 PERSONA_VERSION 分开记：版本靠人维护，摘要靠代码算。二者不一致时说明
    有人改了正文却没升版本，此时新旧运行仍可用摘要区分。
    """
    h = hashlib.sha256()
    h.update(HANDBOOK.version.encode())
    h.update(b"\0")
    for sample in HANDBOOK.samples:
        h.update(sample.text.encode())
        h.update(b"\0")
        h.update(sample.bv.encode())
        h.update(b"\0")
        h.update(sample.note.encode())
        h.update(b"\0")
    for word in HANDBOOK.self_address:
        h.update(word.encode())
        h.update(b"\0")
    for line in HANDBOOK.forbidden:
        h.update(line.encode())
        h.update(b"\0")
    return h.hexdigest()[:16]


def versions() -> dict[str, str]:
    """写进运行指纹的双轨标识。"""
    return {"persona_version": PERSONA_VERSION, "handbook_digest": digest()}


def render() -> str:
    """渲染进润色角色系统提示词的手册正文。"""
    lines: list[str] = ["【风格手册】以下是他的真实说法样本（示范口吻，不是让你引用的内容）："]
    for sample in HANDBOOK.catchphrases:
        lines.append(f"- 口头禅示范：{sample.text}（{sample.note}）")
    for sample in HANDBOOK.sentence_patterns:
        lines.append(f"- 句式示范：{sample.text}（{sample.note}）")
    lines.append(f"- 自称只用：{'、'.join(HANDBOOK.self_address)}")
    lines.append("【禁用边界】")
    lines.extend(f"- {line}" for line in HANDBOOK.forbidden)
    return "\n".join(lines)
