
import logging

from fastapi import FastAPI
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from app.api.routes import admin, auth, dev, health
from app.core.errors import register_error_handlers
from app.core.limiter import limiter

logging.basicConfig(level=logging.INFO)

app = FastAPI(
    title="PaySplit API",
    version="0.1.0",
)

app.state.limiter = limiter
app.add_exception_handler(
    RateLimitExceeded,
    _rate_limit_exceeded_handler,
)
app.add_middleware(SlowAPIMiddleware)

register_error_handlers(app)

app.include_router(health.router)
app.include_router(dev.router)
app.include_router(auth.router, prefix="/api/v1")
app.include_router(admin.router,prefix="/api/v1")