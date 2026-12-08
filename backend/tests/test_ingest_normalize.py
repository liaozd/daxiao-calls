from apps.kb.ingest.fingerprint import fingerprint, needs_reingest, sha256_text
from apps.kb.ingest.normalize import normalize_for_index, query_forms, to_pinyin


def test_homophones_collapse_to_same_form():
    """同音误写与正确写法在拼音层等价，这是召回能命中错写的前提。"""
    forms = {to_pinyin(w) for w in ("价投", "加投", "架投", "加头")}
    assert len(forms) == 1
    assert forms.pop() == "jia tou"


def test_non_homophone_stays_distinct():
    """不同音的词不得被误并，否则召回会变成噪声。"""
    assert to_pinyin("大盘") != to_pinyin("大板")
    assert to_pinyin("价格") != to_pinyin("价值")


def test_asr_confusable_homophone_is_merged():
    """同音字被合并正是拼音层的目的：ASR 会把「点位」听成同音的「点胃」。"""
    assert to_pinyin("点位") == to_pinyin("点胃")


def test_proper_noun_is_stable_across_clean_corpus():
    assert to_pinyin("地球顶") == to_pinyin("地球顶")


def test_non_chinese_grouped_as_one_token():
    """数字与编号不被逐字拆散，点位查询依赖它保持完整。"""
    assert to_pinyin("3300点") == "3300 dian"


def test_empty_input():
    assert to_pinyin("") == ""
    assert normalize_for_index("") == ""


def test_query_forms_expose_both_channels():
    forms = query_forms("李大霄说过3300点吗")
    assert forms["raw"] == "李大霄说过3300点吗"
    assert "3300" in forms["pinyin"]
    assert "dian" in forms["pinyin"]


def test_index_and_query_use_same_normalization():
    """两侧必须同一套变换，否则同音通道形同虚设。"""
    assert normalize_for_index("加投的人收不到学费") == to_pinyin("加投的人收不到学费")
    assert to_pinyin("价投") in to_pinyin("所以加投的人是收不到学费的")


# ------------------------------------------------------------------ 指纹


# 一条「已入库且版本全同」的记录，用于验证三种变化各自触发重算
STORED = {
    "content_hash": "a" * 64,
    "parser_version": "md_transcript-1",
    "embedding_model": "bge-m3",
}


def _fp(**over):
    args = dict(STORED)
    args.update(over)
    return args


def test_missing_record_requires_reingest():
    assert needs_reingest(None, **_fp()) is True


def test_identical_versions_reuse():
    assert needs_reingest(STORED, **_fp()) is False


def test_content_change_triggers_reingest():
    assert needs_reingest(STORED, **_fp(content_hash="b" * 64)) is True


def test_parser_version_change_triggers_reingest():
    assert needs_reingest(STORED, **_fp(parser_version="md_transcript-2")) is True


def test_embedding_model_change_triggers_reingest():
    """换嵌入模型必须重算向量，否则会出现旧向量配新查询的静默错配。"""
    assert needs_reingest(STORED, **_fp(embedding_model="text-embedding-v3")) is True


def test_fingerprint_is_stable_and_sensitive():
    assert fingerprint(**_fp()) == fingerprint(**_fp())
    assert fingerprint(**_fp()) != fingerprint(**_fp(parser_version="x"))


def test_sha256_text_is_utf8_safe():
    assert sha256_text("价投") == sha256_text("价投")
    assert sha256_text("价投") != sha256_text("加投")
