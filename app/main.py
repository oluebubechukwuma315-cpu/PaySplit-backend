import logging
from contextlib import asynccontextmanager, nullcontext

from fastapi import FastAPI
from slowapi.middleware import SlowAPIMiddleware

from app.api.routes import (
    admin,
    auth,
    balances,
    beneficiaries,
    dashboard,
    health,
    kyc,
    notifications,
    profile,
    salary,
    split_rules,
    splits,
    statements,
    transactions,
    wallets,
    webhooks,
)
from app.core.config import settings
from app.core.errors import register_error_handlers
from app.core.limiter import limiter
from app.db.session import SessionLocal
from app.mailer import mailer

logging.basicConfig(level=logging.INFO)

# HTTPX request logs can expose KYC reference IDs in query strings.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

# Writes several lines about fonts for every PDF.
logging.getLogger("fontTools").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Normally the worker does this. Both at once is safe, too.
    sends = settings.send_emails_in_api
    with mailer(SessionLocal) if sends else nullcontext():
        yield


app = FastAPI(
    title="PaySplit API",
    version="0.1.0",
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_middleware(SlowAPIMiddleware)

register_error_handlers(app)

app.include_router(health.router)
app.include_router(auth.router, prefix="/api/v1")
app.include_router(admin.router, prefix="/api/v1")
app.include_router(profile.router, prefix="/api/v1")
app.include_router(kyc.router, prefix="/api/v1")
app.include_router(balances.router, prefix="/api/v1")
app.include_router(salary.router, prefix="/api/v1")
app.include_router(wallets.router, prefix="/api/v1")
app.include_router(beneficiaries.router, prefix="/api/v1")
app.include_router(split_rules.router, prefix="/api/v1")
app.include_router(splits.router, prefix="/api/v1")
app.include_router(dashboard.router, prefix="/api/v1")
app.include_router(transactions.router, prefix="/api/v1")
app.include_router(statements.router, prefix="/api/v1")
app.include_router(notifications.router, prefix="/api/v1")
app.include_router(webhooks.router, prefix="/api/v1")

# Development-only routes are not registered outside local.
if settings.app_env == "local":
    from app.api.routes import dev

    app.include_router(dev.router, prefix="/api/v1")
