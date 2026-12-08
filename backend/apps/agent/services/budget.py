"""预算控制器（specs/agent-harness「角色分工与预算强制」）。

预算在 harness 层强制，不写进提示词。三条约束各自独立：请求次数、输入 token、墙钟。

输入 token 必须是**每次请求实际发送的量**，而不是新增量 —— 工具循环每轮都会把已读
内容重发一遍，只数请求次数约束不了成本，这是本项目从既有实现里继承的教训。
"""

import time
from dataclasses import dataclass
from enum import StrEnum


class BudgetKind(StrEnum):
    REQUESTS = "requests"
    INPUT_TOKENS = "input_tokens"
    WALL_CLOCK = "wall_clock"


class BudgetExceeded(RuntimeError):
    """预算耗尽。调用方应据此结束该角色并产出可解释结果，而非静默继续。"""

    def __init__(self, kind: BudgetKind, detail: str):
        super().__init__(detail)
        self.kind = kind
        self.detail = detail


@dataclass(frozen=True)
class BudgetSpec:
    max_requests: int
    max_input_tokens: int
    wall_clock_seconds: float


class Budget:
    def __init__(self, spec: BudgetSpec, *, clock=time.monotonic):
        self.spec = spec
        self._clock = clock
        self._started = clock()
        self.requests_used = 0
        self.input_tokens_used = 0

    @property
    def elapsed_seconds(self) -> float:
        return self._clock() - self._started

    @property
    def remaining_requests(self) -> int:
        return max(0, self.spec.max_requests - self.requests_used)

    @property
    def remaining_input_tokens(self) -> int:
        return max(0, self.spec.max_input_tokens - self.input_tokens_used)

    @property
    def exhausted(self) -> bool:
        return (
            self.requests_used >= self.spec.max_requests
            or self.input_tokens_used >= self.spec.max_input_tokens
            or self.elapsed_seconds >= self.spec.wall_clock_seconds
        )

    def check_before_request(self, input_tokens: int) -> None:
        """发起一次模型调用前的把关。超限即抛错，调用方不得吞掉后继续。"""
        if self.requests_used >= self.spec.max_requests:
            raise BudgetExceeded(
                BudgetKind.REQUESTS,
                f"请求次数已达上限 {self.spec.max_requests}",
            )
        if self.input_tokens_used + input_tokens > self.spec.max_input_tokens:
            raise BudgetExceeded(
                BudgetKind.INPUT_TOKENS,
                f"本次请求需 {input_tokens} token，剩余 {self.remaining_input_tokens} 不足"
                f"（上限 {self.spec.max_input_tokens}）",
            )
        if self.elapsed_seconds >= self.spec.wall_clock_seconds:
            raise BudgetExceeded(
                BudgetKind.WALL_CLOCK,
                f"墙钟已达上限 {self.spec.wall_clock_seconds:.0f}s",
            )

    def check_before_tool(self, input_tokens: int) -> None:
        """工具调用的前置把关：只看输入 token 余量与墙钟。

        工具调用本身不消耗模型请求次数，所以不按请求数拦 —— 请求数用尽时该角色
        已经发不出下一次请求，由那次请求的把关收尾；在这里拦会白白丢掉本可拿到
        的证据。
        """
        if self.input_tokens_used + input_tokens > self.spec.max_input_tokens:
            raise BudgetExceeded(
                BudgetKind.INPUT_TOKENS,
                f"本次调用需 {input_tokens} token，剩余 {self.remaining_input_tokens} 不足"
                f"（上限 {self.spec.max_input_tokens}）",
            )
        if self.elapsed_seconds >= self.spec.wall_clock_seconds:
            raise BudgetExceeded(
                BudgetKind.WALL_CLOCK,
                f"墙钟已达上限 {self.spec.wall_clock_seconds:.0f}s",
            )

    def commit_request(self, input_tokens: int) -> None:
        """调用发起后记账。check 与 commit 分离，便于把「把关」放在工具流水线前置阶段。

        每次请求按**整段提示词**记账（而不是新增量）：工具结果会在下一轮整段重发，
        只数新增量等于把「重发的已读内容」从预算里漏掉。
        """
        self.requests_used += 1
        self.input_tokens_used += input_tokens

    def request(self, input_tokens: int) -> None:
        self.check_before_request(input_tokens)
        self.commit_request(input_tokens)

    def snapshot(self) -> dict:
        return {
            "requests_used": self.requests_used,
            "max_requests": self.spec.max_requests,
            "input_tokens_used": self.input_tokens_used,
            "max_input_tokens": self.spec.max_input_tokens,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "wall_clock_seconds": self.spec.wall_clock_seconds,
            "exhausted": self.exhausted,
        }
