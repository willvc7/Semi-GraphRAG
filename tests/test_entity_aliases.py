"""別名表（data/ontology/entity_aliases.json）的一致性。

load_alias_table 以後出現的項目覆蓋先前的：同一個名稱列在兩個主名稱底下時不會報錯，只會默默併錯。
"""
import json

from src.indexer.normalizer import (
    ALIASES_PATH,
    load_alias_names,
    load_alias_table,
    normalize_key,
    plan_normalization,
)


def _entries():
    with open(ALIASES_PATH, encoding="utf-8") as f:
        return json.load(f)["entities"]


def test_each_name_belongs_to_one_canonical():
    owner = {}
    for entry in _entries():
        for name in [entry["canonical"], *entry["aliases"]]:
            previous = owner.setdefault(normalize_key(name), entry["canonical"])
            assert previous == entry["canonical"], f"「{name}」同時屬於「{previous}」與「{entry['canonical']}」"


def test_variants_merge_but_related_companies_stay_separate():
    names = ["格芯", "GF", "格羅方德", "AWS", "亞馬遜網路服務", "亞馬遜", "華虹", "華虹半導體"]
    nodes = {name: {"entity_type": "company"} for name in names}
    plan = plan_normalization(nodes, {}, load_alias_table())

    assert {target: set(sources) for target, (sources, _type) in plan.merges.items()} == {
        "格羅方德": {"格芯", "GF"},
        "AWS": {"亞馬遜網路服務"},
    }


def test_unreadable_alias_file_does_not_break_search(tmp_path):
    broken = tmp_path / "aliases.json"
    broken.write_text("{", encoding="utf-8")
    assert load_alias_names(str(broken)) == {}
