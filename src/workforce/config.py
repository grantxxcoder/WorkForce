"""Runtime configuration, read from environment variables (prefix ``WORKFORCE_``)."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WORKFORCE_", extra="ignore")

    data_dir: Path = Path("data")
    github_base_url: str = "https://github.com"
    github_api_url: str = "https://api.github.com"

    github_token: str = ""
    github_app_id: str = ""
    github_app_installation_id: str = ""
    github_app_private_key_path: Path | None = None

    max_running_agents: int = 5
    max_review_rounds: int = 3
    poll_interval_seconds: float = 5.0

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.database_path}"

    @property
    def database_path(self) -> Path:
        return self.data_dir / "workforce.db"

    @property
    def memory_dir(self) -> Path:
        return self.data_dir / "memory"

    @property
    def repos_dir(self) -> Path:
        return self.data_dir / "repos"

    @property
    def worktrees_dir(self) -> Path:
        return self.data_dir / "worktrees"


@lru_cache
def get_settings() -> Settings:
    return Settings()
