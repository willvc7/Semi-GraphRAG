from collections import Counter

import pytest

from src.indexer.normalizer import normalize_key
from src.indexer.relation_direction import DirectionIndex, build_direction_index
from src.indexer.schema import relation_type_of, relation_types_of
from src.ingestion.jsonl_repair import parse_line_fragments
from src.query.doc_repository import title_from_content


# ---- schema：keywords 會被 LightRAG 排序去重，關係類型不一定在第一個 ----

def test_relation_types_found_anywhere_in_keywords():
    assert relation_types_of("hbm,SUPPLIES_TO,記憶體") == ["SUPPLIES_TO"]
    assert relation_types_of("competes_with，SUPPLIES_TO") == ["SUPPLIES_TO", "COMPETES_WITH"]
    assert relation_types_of("hbm,記憶體") == []


def test_relation_type_of_prefers_schema_order():
    assert relation_type_of("COMPETES_WITH,SUPPLIES_TO") == "SUPPLIES_TO"
    assert relation_type_of("") is None


# ---- 正規化鍵 ----

@pytest.mark.parametrize(
    "a, b",
    [
        ("應用材料公司", "應用材料"),
        ("SK 海力士", "SK海力士"),
        ('"台積電"', "台積電"),
        ("Intel Corp.", "intel"),
        ("NVIDIA", "nvidia"),
    ],
)
def test_normalize_key_merges_variants(a, b):
    assert normalize_key(a) == normalize_key(b)


def test_normalize_key_keeps_suffix_only_names():
    # 整個名稱就是字尾時不可變成空字串
    assert normalize_key("公司") == "公司"


# ---- 關係方向：多數決、對稱關係與平手不定向 ----

def test_direction_majority_vote():
    index = DirectionIndex(Counter({("SUPPLIES_TO", "台積電", "輝達"): 3, ("SUPPLIES_TO", "輝達", "台積電"): 1}))
    assert index.direction("輝達", "台積電", "SUPPLIES_TO") == ("台積電", "輝達")


def test_direction_tie_symmetric_and_unknown_are_undirected():
    index = DirectionIndex(Counter({("SUPPLIES_TO", "A", "B"): 1, ("SUPPLIES_TO", "B", "A"): 1, ("COMPETES_WITH", "A", "B"): 5}))
    assert index.direction("A", "B", "SUPPLIES_TO") is None
    assert index.direction("A", "B", "COMPETES_WITH") is None
    assert index.direction("A", "B", "INVESTS_IN") is None
    assert index.direction("A", "B", None) is None


def test_build_direction_index_resolves_names_like_the_normalizer():
    relations = [
        ("應用材料公司", "台積電", "SUPPLIES_TO,設備"),  # 公司字尾
        ("AMAT", "台積電", "SUPPLIES_TO"),  # 別名表
        ("不存在的公司", "台積電", "SUPPLIES_TO"),  # 對不到節點：忽略
    ]
    aliases = {"amat": ("應用材料", "company")}
    index = build_direction_index(relations, ["應用材料", "台積電"], alias_table=aliases)
    assert index.votes[("SUPPLIES_TO", "應用材料", "台積電")] == 2
    assert index.direction("台積電", "應用材料", "SUPPLIES_TO") == ("應用材料", "台積電")


# ---- 參考文獻標題 ----

def test_title_is_first_line_of_content():
    assert title_from_content("台積電談 Terafab\n隨著 NVIDIA 需求增加…") == "台積電談 Terafab"


def test_long_title_is_truncated():
    title = title_from_content("長" * 80 + "\n摘要")
    assert len(title) == 61 and title.endswith("…")


# ---- JSONL 黏行修復 ----

def test_parse_single_line():
    assert parse_line_fragments('{"a": 1}') == ([{"a": 1}], False)


def test_parse_glued_lines_with_braces_inside_strings():
    docs, repaired = parse_line_fragments('{"a": "x}y"}{"b": 2}')
    assert docs == [{"a": "x}y"}, {"b": 2}]
    assert repaired is True


def test_parse_garbage_returns_empty():
    assert parse_line_fragments('{"a": 1}{broken') == ([], False)
    assert parse_line_fragments("   ") == ([], False)
