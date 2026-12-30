import asyncio
import json
import os
import time
import uuid
from typing import Awaitable, Callable, Dict, List, Optional, Set

from src.config.settings import settings
from src.utils.errors import public_failure_reason
from src.utils.logger import logger

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"

TERMINAL_STATUSES = (STATUS_SUCCEEDED, STATUS_FAILED)

JOBS_FILE = os.path.join(
    os.path.dirname(settings.PROCESSED_DOCS_PATH) or "data/processed", "jobs.jsonl"
)


class JobRecord:
    """單一擷取工作 (Job) 的記憶體狀態記錄"""

    __slots__ = (
        "job_id",
        "kind",
        "status",
        "stage",
        "parsed",
        "valid",
        "resumed",
        "reason",
        "created_at",
        "started_at",
        "finished_at",
    )

    def __init__(self, job_id: str, kind: str):
        self.job_id = job_id
        self.kind = kind
        self.status = STATUS_QUEUED
        self.stage = "queued"
        self.parsed = 0
        self.valid = 0
        self.resumed = 0
        self.reason: Optional[str] = None
        self.created_at = time.time()
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "status": self.status,
            "stage": self.stage,
            "parsed": self.parsed,
            "valid": self.valid,
            "resumed": self.resumed,
            "reason": self.reason,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "JobRecord":
        record = cls(data.get("job_id", ""), data.get("kind", "unknown"))
        record.status = data.get("status", STATUS_QUEUED)
        record.stage = data.get("stage", "queued")
        record.parsed = int(data.get("parsed", 0) or 0)
        record.valid = int(data.get("valid", 0) or 0)
        record.resumed = int(data.get("resumed", 0) or 0)
        record.reason = data.get("reason")
        record.created_at = data.get("created_at", time.time())
        record.started_at = data.get("started_at")
        record.finished_at = data.get("finished_at")
        return record


class JobService:
    """Job registry，狀態持久化於 jobs.jsonl（服務重啟後仍可查詢）。"""

    MAX_JOBS = 50

    def __init__(self):
        self._jobs: Dict[str, JobRecord] = {}
        self._lock = asyncio.Lock()
        # event loop 對 task 只持有弱參考：不自己保存的話，執行中的擷取 task 可能被 GC 回收而無聲中斷
        self._tasks: Set[asyncio.Task] = set()
        self._load()

    def _load(self):
        """從 jobs.jsonl 復原 job 紀錄；重啟前仍在執行中的 job 標記為失敗。"""
        if not os.path.exists(JOBS_FILE):
            return
        try:
            with open(JOBS_FILE, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        record = JobRecord.from_dict(json.loads(line))
                    except Exception as e:
                        # 只略過這一行：中止的話，後面的紀錄會在下次寫檔時永久消失
                        logger.warning("Skipping unreadable job record: {e}", e=str(e))
                        continue
                    if record.status not in TERMINAL_STATUSES:
                        record.status = STATUS_FAILED
                        record.stage = "failed"
                        record.reason = record.reason or "interrupted by restart"
                    self._jobs[record.job_id] = record
            logger.info(f"Loaded {len(self._jobs)} job records from disk")
        except Exception as e:
            logger.warning("Failed to load persisted jobs: {e}", e=str(e))

    def _persist(self):
        """將所有 job 紀錄原子寫入 jobs.jsonl（先寫暫存檔再取代）。"""
        try:
            os.makedirs(os.path.dirname(JOBS_FILE) or ".", exist_ok=True)
            tmp_file = JOBS_FILE + ".tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                for record in self._jobs.values():
                    f.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")
            os.replace(tmp_file, JOBS_FILE)
        except Exception as e:
            logger.warning("Failed to persist jobs: {e}", e=str(e))

    async def submit(self, kind: str, coro_factory: Callable[[str], Awaitable[dict]]) -> str:
        """提交一個背景工作。

        :param kind: 工作類型（如 scheduled / upload）
        :param coro_factory: 接收 job_id、回傳 dict（含 status/parsed/valid）的 async 函式
        :return: job_id
        """
        job_id = uuid.uuid4().hex
        record = JobRecord(job_id, kind)
        async with self._lock:
            self._jobs[job_id] = record
            self._evict_finished()
        task = asyncio.create_task(self._run(record, coro_factory))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        self._persist()
        return job_id

    def _evict_finished(self) -> None:
        """超過 MAX_JOBS 筆時，從最舊的開始刪除「已結束」的紀錄。

        舊版直接刪最舊的，排隊或執行中的工作也會被刪掉，前端輪詢狀態時就拿到 404。
        未結束的工作永遠保留；全都未結束時寧可暫時超過上限。
        """
        overflow = len(self._jobs) - self.MAX_JOBS
        if overflow <= 0:
            return
        finished = sorted(
            (r for r in self._jobs.values() if r.status in TERMINAL_STATUSES),
            key=lambda r: r.created_at,
        )
        for old in finished[:overflow]:
            self._jobs.pop(old.job_id, None)

    async def _run(self, record: JobRecord, coro_factory: Callable[[str], Awaitable[dict]]):
        record.status = STATUS_RUNNING
        record.stage = "running"
        record.started_at = time.time()
        try:
            result = await coro_factory(record.job_id)
            record.parsed = int(result.get("parsed", 0) or 0)
            record.valid = int(result.get("valid", 0) or 0)
            record.resumed = int(result.get("resumed", 0) or 0)
            if result.get("status") == "error":
                record.status = STATUS_FAILED
                record.stage = "failed"
                record.reason = result.get("reason") or "unknown"
            else:
                record.status = STATUS_SUCCEEDED
                record.stage = "done"
        except Exception as e:
            logger.error(f"Job {record.job_id} ({record.kind}) failed: {e}", exc_info=True)
            record.status = STATUS_FAILED
            record.stage = "failed"
            # 原始例外只進日誌：GET /ingest/jobs 不需驗證，str(e) 可能含路徑等內部細節
            record.reason = public_failure_reason(e, record.job_id)
        finally:
            record.finished_at = time.time()
            self._persist()

    def get(self, job_id: str) -> Optional[JobRecord]:
        return self._jobs.get(job_id)

    def recent(self, limit: int = 20) -> List[dict]:
        jobs = list(self._jobs.values())
        jobs.sort(key=lambda r: r.created_at, reverse=True)
        return [r.to_dict() for r in jobs[:limit]]

    async def update_progress(self, job_id: str, **kwargs) -> None:
        """供執行中的 pipeline 回報進度（stage / parsed / valid / resumed / status）"""
        record = self._jobs.get(job_id)
        if not record:
            return
        updated = False
        for key, value in kwargs.items():
            if hasattr(record, key) and getattr(record, key) != value:
                setattr(record, key, value)
                updated = True
        if updated:
            self._persist()


job_service = JobService()