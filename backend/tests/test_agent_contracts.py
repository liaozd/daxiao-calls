"""解析降级的纯逻辑件（task 4.8）。

区分三件事：合规、不合规（可自纠）、不可判定（明确记为未知）。
把它们混成「失败」或「没有」，后面的逐字校验就失去抓手了。
"""

from apps.agent.services.contracts import parse_object, specialist_report


def test_parse_object_tolerates_code_fences():
    payload, error = parse_object('```json\n{"found": true}\n```')
    assert payload == {"found": True}
    assert error == ""


def test_parse_object_reports_why_it_failed_instead_of_guessing():
    assert parse_object("我觉得找到了不少")[1] == "输出不是合法 JSON"
    assert parse_object("")[1] == "输出为空"
    assert parse_object("[1, 2]")[1] == "输出应为 JSON 对象，实为 list"


def test_valid_report_keeps_locators_and_notes():
    report = specialist_report(
        {"found": True, "notes": "两条证据", "refs": ["chunk:7", "BV1aaaa#3"]}
    )
    assert report.usable
    assert report.found is True
    assert report.notes == "两条证据"
    assert report.refs == ("chunk:7", "BV1aaaa#3")
    assert report.unknown_refs == 0


def test_missing_found_is_a_violation_not_a_default_false():
    """「没判定」与「判定为否」是两种事实：缺字段要回灌自纠，不能替模型补一个 false。"""
    report = specialist_report({"notes": "找到了", "refs": ["chunk:7"]})
    assert not report.usable
    assert report.found is None
    assert any("found" in v for v in report.violations)


def test_unusable_report_discards_everything():
    """一份「一半可信」的报告最危险：硬违规时整份作废，不进后续阶段。"""
    report = specialist_report(None, "输出不是合法 JSON")
    assert not report.usable
    assert report.notes == ""
    assert report.refs == ()
    assert report.event_payload("我觉得找到了不少")["violations"] == ["输出不是合法 JSON"]


def test_unjudgeable_refs_are_counted_not_dropped_silently():
    report = specialist_report(
        {
            "found": True,
            "notes": "有证据",
            "refs": ["chunk:7", "", None, "大概是第一期", "spill:ab12"],
        }
    )
    assert report.usable
    assert report.refs == ("chunk:7", "spill:ab12")
    assert report.unknown_refs == 3


def test_refs_are_optional_but_must_be_an_array_when_present():
    assert specialist_report({"found": False, "notes": "没找到"}).usable
    bad = specialist_report({"found": True, "notes": "有", "refs": "chunk:7"})
    assert not bad.usable
    assert any("refs" in v for v in bad.violations)


def test_specialist_claims_are_optional_and_default_to_empty():
    """多数问题没有可核对的说法：claims 缺省不算违规。"""
    report = specialist_report({"found": True, "notes": "两条证据", "refs": []})
    assert report.usable
    assert report.claims == ()


def test_specialist_claims_keep_only_well_shaped_entries():
    payload = {
        "found": True,
        "notes": "n",
        "refs": [],
        "claims": [
            {
                "quote": "原文一句",
                "ref": "chunk:3",
                "date": "2024-06-03",
                "level": 3300,
                "direction": "up",
            },
            {"quote": "只有 quote 的条目"},
        ],
    }
    report = specialist_report(payload)
    assert report.usable
    assert report.claims[0] == {
        "quote": "原文一句",
        "ref": "chunk:3",
        "date": "2024-06-03",
        "level": 3300,
        "direction": "up",
    }
    assert report.claims[1] == {"quote": "只有 quote 的条目"}


def test_specialist_malformed_claims_are_a_violation():
    """给了 claims 却没理解形状：回灌自纠，与 citations 同一处理。"""
    payload = {
        "found": True,
        "notes": "n",
        "refs": [],
        "claims": ["不是对象", {"ref": "chunk:1"}],
    }
    report = specialist_report(payload)
    assert not report.usable
    assert any("claims" in violation for violation in report.violations)


def test_specialist_claims_must_be_a_list():
    report = specialist_report({"found": True, "notes": "n", "refs": [], "claims": "x"})
    assert not report.usable
    assert any("claims 必须是数组" in violation for violation in report.violations)
