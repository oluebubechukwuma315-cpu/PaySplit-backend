
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (or .env locally)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "local"
    secret_key: str
    database_url: str
    test_database_url: str = ""
    email_provider: str = "console"
    email_from: str = "PaySplit <no-reply@paysplit.local>"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = False
    resend_api_key: str = ""

    paystack_secret_key: str = ""
    paystack_public_key: str = ""
    dojah_app_id: str = ""
    dojah_secret_key: str = ""
    dojah_base_url: str = "https://sandbox.dojah.io"

    # Authentication settings
    access_token_minutes: int = 15
    refresh_token_days: int = 30
    otp_length: int = 6
    otp_ttl_minutes: int = 10
    otp_max_attempts: int = 5
    login_max_failures: int = 5
    lockout_minutes: int = 15
    rate_limit_enabled: bool = True


settings = Settings()
