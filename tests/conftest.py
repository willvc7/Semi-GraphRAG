"""共用 fixture。

測試只涵蓋不需要 LLM、嵌入服務或真實資料的純邏輯；需要外部服務的路徑用假物件替代。
"""
import pytest
from loguru import logger


@pytest.fixture
def log_messages():
    """收集測試期間的 loguru 訊息（只留訊息本文），用來斷言警告有沒有發出。"""
    messages: list[str] = []
    sink_id = logger.add(lambda m: messages.append(m.record["message"]), level="DEBUG")
    yield messages
    logger.remove(sink_id)
