from src.config.settings import Settings, _warn_unknown_keys


def test_unknown_top_level_and_nested_keys_are_reported(log_messages):
    data = {
        "rightrag": {"working_dir": "x"},  # 曾經真實發生的拼字錯誤
        "llm": {"provider": "gemini", "stream": True, "rag": {"history_turns": 3, "top_k": 5}},
    }
    _warn_unknown_keys(data, Settings)

    warned = "\n".join(log_messages)
    assert "`rightrag`" in warned
    assert "`llm.stream`" in warned
    assert "`llm.rag.history_turns`" in warned
    # 合法的鍵不可被誤報
    assert "`llm.provider`" not in warned
    assert "`llm.rag.top_k`" not in warned


def test_repository_settings_yaml_has_no_unknown_keys(log_messages):
    import yaml

    with open("settings.yaml", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    _warn_unknown_keys(data, Settings)
    assert not [m for m in log_messages if "不是有效設定" in m]
