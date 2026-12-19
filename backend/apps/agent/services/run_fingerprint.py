"""运行指纹：把「这次结论是怎么来的」钉成一份可反查的记录。

五项缺一不可：模型标识、解码参数、提示词与结构版本、代码版本、语料入库指纹。
少任何一项，两次结果不同就说不清是哪一层变了。

代码版本额外记工作区是否脏：脏树上的 commit 号并不能定位实际运行的代码，
把它当作可复现标识是自欺。
"""

import hashlib
import subprocess
from typing import Any

from django.conf import settings

from apps.agent.services import persona, prompts
from apps.kb.models import IngestRun

_CACHE: dict[str, Any] = {}


def _git(*args: str) -> str | None:
    """跑 git 取信息。取不到就返回 None，不抛错——指纹缺项可以标注，
    让一次提问因此失败是不可接受的降级。"""
    try:
        out = subprocess.run(
            ["git", "-C", str(settings.REPO_ROOT), *args],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def git_revision() -> str | None:
    if "revision" not in _CACHE:
        _CACHE["revision"] = _git("rev-parse", "HEAD")
    return _CACHE["revision"]


def worktree_dirty() -> bool | None:
    """None 表示查不出来，与「干净」「脏」是三种不同事实。"""
    if "dirty" not in _CACHE:
        status = _git("status", "--porcelain")
        _CACHE["dirty"] = None if status is None else bool(status)
    return _CACHE["dirty"]


def decode_params() -> dict[str, Any]:
    cfg = settings.LLM
    return {
        "model": cfg.get("model"),
        "embedding_model": cfg.get("embedding_model"),
        "temperature": cfg.get("temperature"),
        "seed": cfg.get("seed"),
        # 维度进指纹：换嵌入模型但维度恰好相同，否则查不出来
        "embedding_dimensions": cfg.get("embedding_dimensions"),
    }


def corpus_fingerprint() -> dict:
    """语料的身份 = 最近一次入库批次。

    换了解析版本、分块参数或嵌入模型，召回内容就变了；不把这一层钉住，
    两次答案不同就分不清是模型换了还是语料重灌了。
    """
    latest = (
        IngestRun.objects.order_by("-started_at")
        .values(
            "pk",
            "started_at",
            "finished_at",
            "status",
            "parser_version",
            "embedding_model",
            "chunks_written",
            "source_fingerprint",
        )
        .first()
    )
    if latest is None:
        return {"known": False, "reason": "尚无入库批次"}

    sources = sorted(latest["source_fingerprint"] or [])
    digest = hashlib.sha256("|".join(sources).encode()).hexdigest()[:16]
    return {
        "known": True,
        "ingest_run": latest["pk"],
        "status": latest["status"],
        "started_at": latest["started_at"].isoformat(),
        "finished_at": latest["finished_at"].isoformat() if latest["finished_at"] else None,
        "parser_version": latest["parser_version"],
        "embedding_model": latest["embedding_model"],
        "chunks": latest["chunks_written"],
        "sources": len(sources),
        "source_digest": digest,
    }


def build(*, corpus: dict[str, Any] | None = None, extra: dict[str, Any] | None = None) -> dict:
    """组装运行指纹（写入 ``Run.fingerprint`` 的 jsonb）。

    ``corpus`` 由入库层提供（parser/embedding 版本与各源文件指纹）。缺它时
    仍然构造出该字段并标记 unknown，而不是整个指纹不落库——部分可归因
    好于完全不可归因，但必须显式标明哪一部分缺失。

    五项之外的运行期事实（如内容采集开关状态）进 ``extra``：它不该冒充可复现性
    分层，但仍要随同一条记录落库、能被事后查明。
    """
    fingerprint = {
        "model": decode_params(),
        "prompt": prompts.versions(),
        # 分身手册同走「版本 + 摘要」双轨：grounded 模式的运行也记它 —— 指纹描述
        # 的是代码与配置的状态，模式本身另在 Run.mode 上
        "persona": persona.versions(),
        "code": {
            "revision": git_revision(),
            "dirty": worktree_dirty(),
            "django": _django_version(),
        },
        "corpus": corpus if corpus is not None else {"known": False},
        "budget": {
            role: settings.HARNESS[role]
            for role in ("router", "specialist", "answerer", "verifier", "persona")
            if role in settings.HARNESS
        },
    }
    if extra:
        fingerprint["extra"] = extra
    return fingerprint


def _django_version() -> str:
    import django

    return ".".join(str(part) for part in django.VERSION[:3])


def completeness(fingerprint: dict) -> tuple[str, ...]:
    """返回指纹里查不出来的项名。

    空元组表示各项齐全。页面上把缺项显式呈现，比让用户以为「这次运行完全可复现」
    要诚实。
    """
    missing: list[str] = []
    model = fingerprint.get("model") or {}
    if not model.get("model"):
        missing.append("model")
    if not (fingerprint.get("prompt") or {}).get("prompt_version"):
        missing.append("prompt")
    code = fingerprint.get("code") or {}
    if not code.get("revision"):
        missing.append("code")
    corpus = fingerprint.get("corpus") or {}
    if corpus.get("known") is False or not corpus:
        missing.append("corpus")
    return tuple(missing)
