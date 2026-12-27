from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    database_url: str = "sqlite:///./tomato.db"
    database_pool_size: int = 20
    database_max_overflow: int = 20
    jwt_secret: str = "dev-only-change-me"
    jwt_expire_minutes: int = 1440
    payment_webhook_secret: str = "whsec_aiopen_r2_test"
    enable_eval_actors: bool = False
    dispatch_radius_km: float = 5.0
    offer_timeout_seconds: int = 30
    rider_silence_seconds: int = 60
    location_history_limit: int = 100
    redis_url: str | None = None
    tracking_poll_seconds: float = 2.0
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @field_validator("database_url")
    @classmethod
    def use_psycopg3_driver(cls, value: str) -> str:
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                return "postgresql+psycopg://" + value[len(prefix):]
        return value

settings = Settings()
