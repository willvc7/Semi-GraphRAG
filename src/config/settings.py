
import os
import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from loguru import logger
from src.config.overrides import apply_overrides_to_settings

# --- 子配置結構 ---
class EmbeddingConfig(BaseModel):
    provider: str
    model: str
    dim: int
    max_token_size: int = 8192
    host: str | None = None  # Ollama 嵌入服務位址；未設定時沿用 llm.host

class RagConfig(BaseModel):
    mode: str = "hybrid"
    chunk_size: int = 200
    overlap: int = 20
    top_k: int = 20
    chunk_top_k: int = 21
    cosine_threshold: float = 0.5
    max_entity_tokens: int = 6000
    max_relation_tokens: int = 8000
    max_total_tokens: int = 30000
    enable_rerank: bool = False
    max_retries: int = 2

class LLMConfig(BaseModel):
    provider: str
    host: str
    model: str
    max_async: int = 1  # LLM 並發上限（LightRAG 以 llm_model_max_async 控制，Gemini/Ollama 皆適用）
    timeout_seconds: int = 3000
    num_ctx: int = 8192
    temperature: float = 0

    embedding: EmbeddingConfig
    rag: RagConfig

class PromptConfig(BaseModel):
    user_prompt: str
    entity_resolution: str = ""


def _warn_unknown_keys(data: dict, model: type[BaseModel], path: str = "") -> None:
    """settings.yaml 出現 model 沒有定義的鍵時發出警告。

    Settings 與子模型都會靜默忽略多餘的鍵（extra="ignore"），打錯字（例如曾經的
    `rightrag:`）或殘留已移除的設定會「看起來有設、實際沒生效」，所以載入時主動指出。
    """
    if not isinstance(data, dict):
        return
    for key, value in data.items():
        field = model.model_fields.get(key)
        full_key = f"{path}{key}"
        if field is None:
            logger.warning(f"[Settings] settings.yaml 的 `{full_key}` 不是有效設定，已忽略（拼字錯誤或已移除的設定？）")
            continue
        annotation = field.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            _warn_unknown_keys(value, annotation, f"{full_key}.")

def _apply_host_env_overrides(yaml_data: dict) -> None:
    """以環境變數覆寫 Ollama 位址。

    settings.yaml 的 host 是本機開發用的 localhost；容器內的 localhost 是容器自己，
    連不到主機上的 Ollama（嵌入預設走 Ollama，連不到就無法啟動）。
    docker-compose 以 LLM_HOST / EMBEDDING_HOST 指到 host.docker.internal，不必改 yaml。
    """
    llm = yaml_data.setdefault("llm", {})
    if os.getenv("LLM_HOST"):
        llm["host"] = os.environ["LLM_HOST"]
    if os.getenv("EMBEDDING_HOST"):
        llm.setdefault("embedding", {})["host"] = os.environ["EMBEDDING_HOST"]


# --- 主配置類別 ---
class Settings(BaseSettings):
    working_dir: str= "data/index_output/lightrag_workspace"
    DB_PATH: str = "data/index_output/semi_graph.duckdb"
    LOG_LEVEL: str = "INFO"
    PROCESSED_DOCS_PATH: str = "data/processed/processed_docs.jsonl"
    DYNAMIC_GRAPH_PATH: str = "data/index_output/lightrag_workspace/graph_chunk_entity_relation.graphml"

    scrapers: dict = Field(default_factory=lambda: {"rss_feeds": []})
    ontology: dict = Field(default_factory=lambda: {"seed_entities": []})
    prompts: PromptConfig
    llm: LLMConfig

    model_config = SettingsConfigDict(
        env_file=".env", 
        env_file_encoding="utf-8",
        extra="ignore"
    )

    @classmethod
    def load(cls, yaml_path: str = "settings.yaml"):
        with open(yaml_path, "r", encoding="utf-8") as f:
            yaml_data = yaml.safe_load(f)
        _apply_host_env_overrides(yaml_data)
        _warn_unknown_keys(yaml_data, cls)
        return cls(**yaml_data)
    
    def model_post_init(self, __context):
        os.environ["LLM_TIMEOUT"] = str(self.llm.timeout_seconds)
        os.environ["CHUNK_TOP_K"] = str(self.llm.rag.chunk_top_k)
        os.environ["COSINE_THRESHOLD"] = str(self.llm.rag.cosine_threshold)
        os.environ["MAX_ENTITY_TOKENS"] = str(self.llm.rag.max_entity_tokens)
        os.environ["MAX_RELATION_TOKENS"] = str(self.llm.rag.max_relation_tokens)
        os.environ["MAX_TOTAL_TOKENS"] = str(self.llm.rag.max_total_tokens)
        os.environ["NUM_CTX"] = str(self.llm.num_ctx)
        os.environ["WORKING_DIR"] = str(self.working_dir)

settings = Settings.load()

# 套用管理中心 runtime 覆寫（資料來源），並以 YAML + DuckDB 實體名稱 + 自訂 seed 組出 seed_entities
apply_overrides_to_settings(settings)
logger.info(f"[Settings] 已載入 {len(settings.ontology.get('seed_entities', []))} 個 seed_entities")