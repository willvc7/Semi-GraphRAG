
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
    history_turns: int = 3
    max_retries: int = 2

class LLMConfig(BaseModel):
    provider: str
    host: str
    model: str
    max_async: int = 1
    timeout_seconds: int = 3000
    num_ctx: int = 8192
    max_sources: int = 3
    max_core_companies: int = 10
    temperature: float = 0
    stream: bool = False

    embedding: EmbeddingConfig 
    rag: RagConfig

class PromptConfig(BaseModel):
    system_prompt: str
    user_prompt: str
    entity_resolution: str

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

def _inject_db_entities_to_settings():
    try:
        from src.query.duckdb_impl import DuckDBRepository
        if not os.path.exists(settings.DB_PATH):
            return
            
        repo = DuckDBRepository()
        db_nodes = repo.get_nodes()
        
        db_entity_names = [n["name"] for n in db_nodes if n.get("name")]
        
        existing_seeds = settings.ontology.get("seed_entities", [])
        
        combined_seeds = sorted(list(set(existing_seeds + db_entity_names)))
        
        settings.ontology["seed_entities"] = combined_seeds
        
        logger.info(f"[Settings] 成功從 DuckDB 載入並整合 {len(combined_seeds)} 個 seed_entities！")
        
    except Exception as e:
        logger.info(f"[Settings] 無法從 DuckDB 抓取實體名稱，將僅使用 YAML 預設值。錯誤訊息: {e}")

_inject_db_entities_to_settings()

# 套用管理中心 runtime 覆寫（資料來源 / seed 實體）
apply_overrides_to_settings(settings)