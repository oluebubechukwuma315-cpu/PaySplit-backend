from pydantic import model_validator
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
    # Only for hosts where the worker can't run all the time.
    send_emails_in_api: bool = False

    # Payment settings
    payment_provider: str = "fake"
    paystack_secret_key: str = ""
    paystack_public_key: str = ""
    paystack_webhook_secret: str = ""
    paystack_base_url: str = "https://api.paystack.co"
    paystack_account_bank: str = "test-bank"
    paystack_timeout_seconds: int = 20

    dojah_app_id: str = ""
    dojah_secret_key: str = ""
    dojah_base_url: str = "https://sandbox.dojah.io"

    # KYC settings
    kyc_provider: str = "fake"
    dojah_widget_id: str = ""
    dojah_webhook_secret: str = ""
    dojah_hosted_url: str = "https://identity.dojah.io/verify/"
    kyc_timeout_seconds: int = 30
    kyc_max_attempts: int = 3

    # Tier 1 limits (amounts in kobo)
    tier1_single_transfer_limit: int = 5_000_000
    tier1_daily_outgoing_limit: int = 20_000_000

    # Authentication settings
    access_token_minutes: int = 15
    refresh_token_days: int = 30
    otp_length: int = 6
    otp_ttl_minutes: int = 10
    otp_max_attempts: int = 5
    login_max_failures: int = 5
    lockout_minutes: int = 15
    rate_limit_enabled: bool = True

    @model_validator(mode="after")
    def validate_dojah_settings(self):
        if self.kyc_provider == "dojah":
            required = {
                "DOJAH_APP_ID": self.dojah_app_id,
                "DOJAH_SECRET_KEY": self.dojah_secret_key,
                "DOJAH_WIDGET_ID": self.dojah_widget_id,
                "DOJAH_WEBHOOK_SECRET": self.dojah_webhook_secret,
            }

            missing = [
                name for name, value in required.items()
                if not value.strip()
            ]

            if missing:
                raise ValueError(
                    f"KYC_PROVIDER is dojah but these settings are empty: "
                    f"{', '.join(missing)}"
                )

        return self

    @model_validator(mode="after")
    def validate_paystack_settings(self):
        key = self.paystack_secret_key.strip()

        if self.payment_provider == "paystack" and not key:
            raise ValueError(
                "PAYMENT_PROVIDER is paystack but PAYSTACK_SECRET_KEY is empty"
            )

        # The fake hands out made-up account numbers. Salary paid to one
        # of those would be lost.
        if self.payment_provider == "fake" and self.app_env == "production":
            raise ValueError(
                "PAYMENT_PROVIDER can't be fake while APP_ENV is production"
            )

        if self.app_env == "local" and key.startswith("sk_live_"):
            raise ValueError(
                "Never use a live Paystack key while APP_ENV is local"
            )

        return self


settings = Settings()
