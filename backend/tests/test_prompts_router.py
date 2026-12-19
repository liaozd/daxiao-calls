"""提示词注册表、路由确定性门、运行指纹（tasks 4.3 / 4.10 的无数据库部分）。

包含两条跨模块一致性断言：提示词教给模型的枚举取值必须与代码侧收敛函数认识
的取值完全相同，路由取值必须与 Run.route 的落库选项相同。这两处不对齐不会报错，
只会让统计或落库静默失真，所以必须用测试钉住。
"""

import pytest
from django.conf import settings

from apps.agent import models as agent_models
from apps.agent.services import prompts
from apps.agent.services.refusal import RefusalKind
from apps.agent.services.router import Route, RouteDecision, decide, extract, refusal_for
from apps.agent.services.run_fingerprint import build, completeness, decode_params
from apps.agent.services.semantic_label import SemanticLabel


class _Counter:
    """假的模型裁决入口：既记录有没有被调用，也可按需抛错。"""

    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = 0

    def __call__(self, question):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


# ============================================================== 提示词注册表


def test_every_role_has_a_prompt_and_output_contract():
    assert len(prompts.PROMPTS) == 7
    for prompt in prompts.PROMPTS:
        assert prompt.role
        assert prompt.system
        assert prompt.output_contract, f"{prompt.role} 缺输出契约"


def test_unknown_role_raises_instead_of_defaulting():
    """静默套一个默认提示会让这次运行完全无法归因。"""
    with pytest.raises(KeyError) as excinfo:
        prompts.get("nope")
    assert "nope" in str(excinfo.value)
    assert "router" in str(excinfo.value)


def test_all_roles_share_the_deterministic_gate_preamble():
    """每个角色都必须知道「你的输出会被代码网关复核」，否则模型会以为措辞就够了。"""
    for prompt in prompts.PROMPTS:
        assert "确定性代码网关" in prompt.system
        assert "宁可少说" in prompt.system


def test_messages_append_contract():
    messages = prompts.messages("router", "3300点他说过吗")
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[1]["content"] == "3300点他说过吗"
    assert "输出格式" in messages[0]["content"]


def test_digest_is_stable_and_short():
    assert prompts.digest() == prompts.digest()
    assert len(prompts.digest()) == 16


def test_digest_covers_every_prompt():
    """摘要必须随任一正文变化：有人改了提示词却没升版本号时，新旧运行仍可区分。"""
    import hashlib

    h = hashlib.sha256()
    for prompt in prompts.PROMPTS:
        for part in (prompt.role, prompt.system, prompt.output_contract):
            h.update(part.encode())
            h.update(b"\0")
    assert h.hexdigest()[:16] == prompts.digest()


def test_versions_expose_all_three():
    versions = prompts.versions()
    assert set(versions) == {"prompt_version", "schema_version", "prompt_digest"}
    assert versions["prompt_version"] == prompts.PROMPT_VERSION
    assert versions["prompt_digest"] == prompts.digest()


def test_prompt_version_follows_documented_shape():
    import re

    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}\.\d+", prompts.PROMPT_VERSION)


def test_answerer_label_vocabulary_matches_code_enum():
    """关键一致性：提示词里的分类取值必须与 coerce() 认识的取值一字不差。

    两者不一致不会报错，只会让每条宣目都落到「未分类」，命中率永远显示无数据。
    """
    text = prompts.get("answerer").system
    for label in SemanticLabel:
        if label is SemanticLabel.UNCLASSIFIED:
            continue  # 未分类是代码侧的兜底态，不教给模型
        assert f'"{label.value}"' in text, f"提示词缺少分类 {label.value}"
    assert "first_hand_claim" not in text


def test_answerer_declares_only_assertion_counts():
    assert "只有 self_assertion 计入命中率" in prompts.get("answerer").system


# ============================================================== 路由确定性门


def test_video_id_routes_structured_without_model_call():
    """验收点：携带视频编号的问题不消耗裁决调用。"""
    counter = _Counter("retrieval")
    decision = decide("BV1nm1DzGEP9 里他怎么说3300点的", adjudicate=counter)
    assert decision.route is Route.STRUCTURED
    assert decision.deterministic is True
    assert counter.calls == 0
    assert decision.asked_model is False


def test_video_url_also_counts_as_video_id():
    decision = decide("https://www.bilibili.com/video/BV1nm1DzGEP9/ 说过什么")
    assert decision.extracted.bv == ("BV1nm1DzGEP9",)
    assert decision.route is Route.STRUCTURED


def test_repeated_video_id_deduped():
    """链接里带 BV、正文又手打一遍，不该抽成两个。"""
    text = "BV1nm1DzGEP9 见 https://www.bilibili.com/video/BV1nm1DzGEP9/"
    assert extract(text).bv == ("BV1nm1DzGEP9",)


def test_adjudicator_failure_falls_back_and_marks_degraded():
    """验收点：切断模型后走回退并留下降级标记（调用方据此落降级事件）。"""
    counter = _Counter(error=TimeoutError("gateway timeout"))
    decision = decide("他怎么看现在的市场", adjudicate=counter)
    assert counter.calls == 1
    assert decision.degraded is True
    assert decision.route is Route.RETRIEVAL
    assert "回退" in decision.reason


def test_unrecognized_adjudication_result_falls_back():
    decision = decide("他怎么看现在的市场", adjudicate=_Counter("magic_path"))
    assert decision.degraded is True
    assert decision.route is Route.RETRIEVAL


def test_adjudicator_result_is_honoured():
    decision = decide("他怎么看现在的市场", adjudicate=_Counter("hybrid"))
    assert decision.route is Route.HYBRID
    assert decision.degraded is False
    assert decision.deterministic is False


def test_off_domain_refuses_before_searching():
    """语料未收录直接拒答，不进检索：既不花钱也不产出无意义召回。"""
    counter = _Counter("retrieval")
    decision = decide("明天北京天气怎么样", adjudicate=counter)
    assert decision.route is Route.NONE
    assert decision.refuses is True
    assert counter.calls == 0


def test_platform_forecast_is_out_of_scope_not_not_covered():
    """「他没说过」与「本平台不作答」是两种拒答，文案与后续引导都不同。"""
    decision = decide("明天该买什么")
    refusal = refusal_for(decision, "明天该买什么")
    assert decision.route is Route.NONE
    assert refusal.kind is RefusalKind.OUT_OF_SCOPE


def test_off_domain_refusal_is_not_covered():
    decision = decide("帮我看看这段代码的报错")
    refusal = refusal_for(decision, "帮我看看这段代码的报错")
    assert refusal.kind is RefusalKind.NOT_COVERED
    assert "李大霄" in refusal.message


def test_refusal_for_non_refusing_decision_is_none():
    decision = decide("他说过3300点吗")
    assert refusal_for(decision, "他说过3300点吗") is None


def test_point_plus_verify_intent_is_structured():
    decision = decide("他说过3300点是底部吗", adjudicate=_Counter(error=RuntimeError("down")))
    assert decision.route is Route.STRUCTURED
    assert decision.degraded is False  # 确定性门命中，压根没走到模型


def test_point_plus_context_intent_is_hybrid():
    assert decide("3300点他当时是怎么说的，理由是什么").route is Route.HYBRID


def test_date_alone_with_verify_is_structured():
    assert decide("2026年3月他有没有喊过顶").route is Route.STRUCTURED


def test_extract_collects_levels_and_dates():
    found = extract("2026-03-15 他说3800点和4000点都要跌破")
    assert found.levels == (3800, 4000)
    assert "2026-03-15" in found.dates


def test_extract_ignores_ordinary_numbers_as_levels():
    """点位只认「数字+点」，否则年份与条数会被当成交验证的目标位。"""
    assert extract("2015年他说过很多次").levels == ()


def test_empty_question_refuses():
    decision = decide("   ")
    assert decision.route is Route.NONE
    assert refusal_for(decision, "  ") is not None


def test_no_adjudicator_degrades_instead_of_crashing():
    """没接裁决入口时也要给出可用路径：路由层不该因为缺凭据就整体失败。"""
    decision = decide("他怎么看现在的市场")
    assert decision.route is Route.RETRIEVAL
    assert decision.degraded is True


def test_route_values_match_model_choices():
    """路由取值必须能直接落库：不对齐会在写 Run.route 时才炸，且只在部分路径上炸。"""
    choices = {value for value, _ in agent_models.Run.Route.choices}
    assert {route.value for route in Route} == choices


def test_decision_payload_is_json_friendly():
    payload = decide("他说过3300点吗").as_payload()
    assert payload["route"] == "structured"
    assert payload["levels"] == [3300]
    assert payload["deterministic"] is True
    assert payload["degraded"] is False


def test_decision_is_frozen():
    from dataclasses import FrozenInstanceError

    decision = RouteDecision(Route.NONE, "x", True)
    with pytest.raises(FrozenInstanceError):
        decision.route = Route.HYBRID  # type: ignore[misc]


# ============================================================== 运行指纹


def test_fingerprint_has_all_five_items():
    fp = build(corpus={"parser_version": "md_transcript-1", "embedding_model": "bge-m3"})
    assert set(fp) == {"model", "prompt", "persona", "code", "corpus", "budget"}
    assert fp["model"]["temperature"] == settings.LLM["temperature"]
    assert fp["model"]["seed"] == settings.LLM["seed"]
    assert fp["prompt"]["prompt_version"] == prompts.PROMPT_VERSION
    assert fp["corpus"]["parser_version"] == "md_transcript-1"


def test_fingerprint_is_json_serialisable():
    """落进 jsonb：任何不可序列化的值都会在写入时才炸。"""
    import json

    json.dumps(build(corpus={"known": True}), ensure_ascii=False)


def test_missing_corpus_is_marked_not_dropped():
    """缺入库指纹仍要落字段并标明不可归因，而不是整个指纹不写。"""
    fp = build()
    assert fp["corpus"] == {"known": False}
    assert "corpus" in completeness(fp)


def test_decode_params_include_embedding_dimensions():
    """换嵌入模型但维度恰好相同，不记维度就查不出来。"""
    params = decode_params()
    assert params["embedding_dimensions"] == settings.LLM["embedding_dimensions"]
    assert "embedding_model" in params


def test_completeness_is_empty_when_everything_known():
    fp = build(corpus={"known": True, "parser_version": "p", "embedding_model": "m"})
    fp["model"]["model"] = "qwen-max"
    fp["code"]["revision"] = "deadbeef"
    fp["prompt"]["prompt_version"] = "v"
    assert completeness(fp) == ()


def test_completeness_names_every_missing_layer():
    assert set(completeness({"model": {}, "prompt": {}, "code": {}, "corpus": {}})) == {
        "model",
        "prompt",
        "code",
        "corpus",
    }


def test_fingerprint_carries_per_role_budget():
    """预算属于可归因信息：调过预算的运行与没调的运行要能区分。"""
    fp = build(corpus={"known": True})
    assert set(fp["budget"]) == {"router", "specialist", "answerer", "verifier", "persona"}
    assert fp["budget"]["router"]["max_requests"] == settings.HARNESS["router"]["max_requests"]


def test_extra_section_is_opt_in():
    assert "extra" not in build(corpus={"known": True})
    assert build(corpus={"known": True}, extra={"gold_set": "g1"})["extra"] == {"gold_set": "g1"}


def test_judgment_change_bumped_both_versions():
    """判断链路的契约变化必须双升版：新旧运行按指纹区分靠的就是这两个值。"""
    assert prompts.PROMPT_VERSION == "2026-12-13.1"
    assert prompts.SCHEMA_VERSION == "run-v4"
