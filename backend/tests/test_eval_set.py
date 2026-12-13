"""评测集格式与加载校验（specs/agent-evaluation「版本化评测集」）。

不合规必须指明条目与字段；结构校验不连库。
"""

import json
from pathlib import Path

import pytest

from apps.agent.services.eval_set import EvalSetError, load_eval_set


def _write(tmp_path, lines):
    path = tmp_path / "cases.jsonl"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def test_load_valid_cases():
    path = _write(
        Path(tmp := __import__("tempfile").mkdtemp()),
        [
            json.dumps(
                {
                    "id": "route-bv",
                    "question": "BV1nm1DzGEP9 里他怎么说3300点的",
                    "expect": {"route": "structured"},
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "id": "refuse-weather",
                    "question": "明天天气怎么样",
                    "expect": {"refusal": "out_of_scope"},
                    "tags": [],
                },
                ensure_ascii=False,
            ),
        ],
    )
    cases = load_eval_set(path)
    assert len(cases) == 2
    assert cases[0].id == "route-bv" and cases[0].mode == "grounded"
    assert cases[1].expects_refusal is True


def test_missing_question_names_the_case():
    path = _write(Path(__import__("tempfile").mkdtemp()), [json.dumps({"id": "no-q"})])
    with pytest.raises(EvalSetError) as excinfo:
        load_eval_set(path)
    assert "no-q" in str(excinfo.value) and "question" in str(excinfo.value)


def test_duplicate_id_is_rejected():
    case = json.dumps({"id": "dup", "question": "q"})
    path = _write(Path(__import__("tempfile").mkdtemp()), [case, case])
    with pytest.raises(EvalSetError) as excinfo:
        load_eval_set(path)
    assert "重复" in str(excinfo.value)


def test_invalid_expect_enum_names_the_field():
    path = _write(
        Path(__import__("tempfile").mkdtemp()),
        [json.dumps({"id": "bad-route", "question": "q", "expect": {"route": "fast"}})],
    )
    with pytest.raises(EvalSetError) as excinfo:
        load_eval_set(path)
    assert "bad-route" in str(excinfo.value) and "route" in str(excinfo.value)


def test_unknown_expect_key_and_tag_are_named():
    tmp = Path(__import__("tempfile").mkdtemp())
    with pytest.raises(EvalSetError) as excinfo:
        load_eval_set(
            _write(tmp, [json.dumps({"id": "a", "question": "q", "expect": {"speed": 1}})])
        )
    assert "speed" in str(excinfo.value)
    with pytest.raises(EvalSetError) as excinfo:
        load_eval_set(
            _write(tmp, [json.dumps({"id": "b", "question": "q", "tags": ["magic"]})])
        )
    assert "magic" in str(excinfo.value)


def test_malformed_json_names_the_line():
    path = _write(Path(__import__("tempfile").mkdtemp()), ["{not json"])
    with pytest.raises(EvalSetError) as excinfo:
        load_eval_set(path)
    assert "第 1 行" in str(excinfo.value)


def test_empty_set_is_an_error(tmp_path):
    path = _write(tmp_path, ["", "// 注释行被跳过"])
    with pytest.raises(EvalSetError) as excinfo:
        load_eval_set(path)
    assert "评测集为空" in str(excinfo.value)


def test_project_eval_set_loads_cleanly():
    """仓库里的正式评测集必须始终可加载 —— 这是它的持续契约。"""
    from apps.agent.services.eval_set import DEFAULT_EVAL_PATH

    root = Path(__file__).resolve().parents[2]
    cases = load_eval_set(root / DEFAULT_EVAL_PATH)
    assert len(cases) >= 10
    assert any("injection" in case.tags for case in cases)
    assert any(case.expects_refusal for case in cases)
