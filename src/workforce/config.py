"""Runtime configuration, read from environment variables (prefix ``WORKFORCE_``)."""

from datetime import time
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

    discord_bot_token: str = ""
    # Where agents' checks run. Empty means agents cannot run anything.
    sandbox_url: str = ""
    check_timeout_seconds: int = 600
    # Where approved packages are fetched. Empty means agents cannot ask for packages.
    installer_url: str = ""
    discord_owner_user_id: int = 0
    notify_from: time = time(7, 0)
    notify_until: time = time(16, 0)
    timezone: str = "Europe/London"
    # Where the office "is", for the weather outside its windows. Default: London.
    office_latitude: float = 51.5074
    office_longitude: float = -0.1278

    # The machine. Zero or empty means "detect it". Set a value only to correct what was
    # detected; machine_gpu = "none" says there is no GPU to use.
    machine_cores: int = 0
    machine_memory_gb: float = 0.0
    machine_gpu: str = ""
    machine_gpu_memory_gb: float = 0.0
    # The part of the machine agents' runs may use, 0.1 to 1.0. Half leaves room for you.
    machine_share: float = 0.5

    # Nothing below spends tokens by itself unless you turn it on.
    # Training from mistakes agents make on real work. Off: the Coach takes them when you
    # say /train. What you report yourself (/incident, /standard, /retrain) always runs.
    training_auto: bool = False
    # The daily morning brief. Off: one is made only when you ask with /morning.
    brief_daily: bool = False
    brief_time: time = time(7, 0)  # when the daily brief is made, in your time zone
    # The Archivist's daily sweep of the binder. Off: it sweeps only when you ask.
    binder_daily: bool = False
    binder_time: time = time(17, 0)  # when the daily sweep runs, in your time zone
    binder_max_sections: int = 15  # the most sections one sweep writes or revisits
    owner_name: str = "Grant"  # what the Captain and Leads call you in conversation
    company_name: str = "Head office"  # your company: the name on your building
    # The most one conversation with the Architect may cost. It runs on the largest model;
    # at the cap it stops and says so. "/architect new" starts a fresh conversation.
    architect_cap_usd: float = 5.0
    # Conversation runs on a cheaper model than planning; real work keeps each role's own.
    chat_model: str = "claude-sonnet-5-5"
    # The models offered when you change one agent's model in the office.
    models: list[str] = [
        "claude-fable-5-2",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
    ]

    # Needed to change anything from the office view. Empty: its controls stay shut.
    office_password: str = ""

    # When a task fails: this many plain retries, then one on the next model up this
    # list, and only then is anyone told.
    task_retries: int = 1
    model_ladder: list[str] = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]

    # The repository's own checks on a pull request. The owner is told a task is ready
    # only once they pass; after this long they are given up on and he is told anyway.
    ci_gate: bool = True
    ci_look_seconds: int = 60
    ci_wait_minutes: int = 30

    max_running_agents: int = 5
    monthly_cap_usd: float = 100.0  # shown in the office; not yet enforced
    max_review_rounds: int = 3
    poll_interval_seconds: float = 5.0

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.database_path}"

    @property
    def database_path(self) -> Path:
        return self.data_dir / "workforce.db"

    @property
    def office_changes_path(self) -> Path:
        """Teams added and roles changed from the office; `workforce seed` re-applies it."""
        return self.data_dir / "office.toml"

    @property
    def memory_dir(self) -> Path:
        return self.data_dir / "memory"

    @property
    def repos_dir(self) -> Path:
        return self.data_dir / "repos"

    @property
    def worktrees_dir(self) -> Path:
        return self.data_dir / "worktrees"

    @property
    def deps_dir(self) -> Path:
        """Dependencies the owner installed for the sandbox, one folder per project."""
        return self.data_dir / "deps"


@lru_cache
def get_settings() -> Settings:
    return Settings()
