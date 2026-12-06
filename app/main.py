import logging

from fastapi import FastAPI

from app.api.routes import dev, health

logging.basicConfig(level=logging.INFO)

app = FastAPI(title="PaySplit API", version="0.1.0")

app.include_router(health.router)
app.include_router(dev.router)
