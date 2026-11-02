import json
import os
import time
from typing import Optional, Dict, Any, List
from pydantic import BaseModel, Field, model_validator
from atm.utils.paths import get_app_data_dir
from atm.utils.logger import get_logger
from atm.storage.repositories.json_storage import atomic_write
from atm.core.jobs.manager import JobStatus

logger = get_logger(__name__, "launcher.log")

class TranslationJob(BaseModel):
    game_id: str
    job_id: Optional[str] = None
    type: str = "translation"
    status: str = JobStatus.QUEUED  # Canonical: queued, running, paused, completed, failed, cancelled, interrupted
    progress: int = 0
    total: int = 0
    message_code: str = ""
    code: Optional[str] = None
    params: Dict[str, Any] = Field(default_factory=dict)
    error_details: str = ""
    error_code: Optional[str] = None
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)

    @model_validator(mode="before")
    @classmethod
    def _normalize_contract(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        
        # Dual-contract synchronization: code <-> message_code
        code_val = data.get("code") or data.get("message_code") or ""
        data["code"] = code_val
        data["message_code"] = code_val

        # Status normalization to canonical JobStatus
        raw_status = data.get("status", JobStatus.QUEUED)
        data["status"] = JobStatus.normalize(raw_status, code_val)
        return data

    def to_contract_dict(self) -> Dict[str, Any]:
        """Adapter preserving status contract for Frontend i18n and legacy consumers."""
        return {
            "game_id": self.game_id,
            "job_id": self.job_id,
            "type": self.type,
            "status": self.status,
            "progress": self.progress,
            "total": self.total,
            "code": self.code or self.message_code,
            "message_code": self.message_code or self.code or "",
            "params": self.params,
            "error_details": self.error_details,
            "error_code": self.error_code,
            "created_at": self.created_at,
            "updated_at": self.updated_at
        }

JOBS_DIR = os.path.join(get_app_data_dir(), "jobs")

class JobRepository:
    def __init__(self, storage_dir: Optional[str] = None):
        self.storage_dir = storage_dir or JOBS_DIR
        if not os.path.exists(self.storage_dir):
            os.makedirs(self.storage_dir, exist_ok=True)
            
    def save(self, job: TranslationJob) -> None:
        filepath = os.path.join(self.storage_dir, f"{job.game_id}.json")
        atomic_write(filepath, job.model_dump_json(indent=4))
            
    def load(self, game_id: str) -> Optional[TranslationJob]:
        filepath = os.path.join(self.storage_dir, f"{game_id}.json")
        if not os.path.exists(filepath):
            return None
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
            return TranslationJob(**data)
        except Exception as e:
            logger.error(f"Failed to load job {game_id}: {e}")
            return None

    def get_by_game_id(self, game_id: str) -> Optional[TranslationJob]:
        """Alias for load() for compatibility."""
        return self.load(game_id)

    def get_all(self) -> List[TranslationJob]:
        jobs = []
        if not os.path.exists(self.storage_dir):
            return jobs
        for filename in os.listdir(self.storage_dir):
            if filename.endswith(".json"):
                game_id = filename[:-5]
                job = self.load(game_id)
                if job:
                    jobs.append(job)
        return jobs
            
    def delete(self, game_id: str) -> bool:
        filepath = os.path.join(self.storage_dir, f"{game_id}.json")
        if os.path.exists(filepath):
            try:
                os.remove(filepath)
                return True
            except OSError:
                pass
        return False

    def recover_interrupted_jobs(self) -> int:
        """Scan job storage for active jobs across restarts and mark them INTERRUPTED."""
        recovered_count = 0
        try:
            jobs = self.get_all()
            for job in jobs:
                if job.status in (JobStatus.RUNNING, JobStatus.PAUSED, "running", "paused"):
                    job.status = JobStatus.INTERRUPTED
                    job.code = "INTERRUPTED_BY_RESTART"
                    job.message_code = "INTERRUPTED_BY_RESTART"
                    job.error_details = "Backend process was restarted while job was active"
                    job.updated_at = time.time()
                    self.save(job)
                    recovered_count += 1
                    logger.info(f"Recovered zombie job for game_id={job.game_id} -> INTERRUPTED")
        except Exception as e:
            logger.error(f"Failed to recover interrupted jobs: {e}")
        return recovered_count
