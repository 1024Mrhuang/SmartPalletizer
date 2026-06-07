from functools import lru_cache
import os


class Settings:
    def __init__(self) -> None:
        self.app_name = os.getenv("APP_NAME", "SmartPalletizer")
        self.database_url = os.getenv("DATABASE_URL", "sqlite:///./smartpalletizer.db")
        cors = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:8080")
        self.cors_origins = [item.strip() for item in cors.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
