import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes.auth import router as auth_router
from app.api.routes.billers import router as billers_router
from app.api.routes.configuration import router as configuration_router
from app.api.routes.payments import router as payments_router
from app.api.routes.reconciliation import router as reconciliation_router
from app.api.routes.topupnet_callbacks import router as topupnet_callbacks_router
from app.api.routes.user_management import router as user_management_router
from app.api.routes.wallets import router as wallets_router


async def _requery_loop() -> None:
    from app.workers.payment_requery import run_once

    while True:
        try:
            await asyncio.to_thread(run_once)
        except Exception:  # pragma: no cover - operational loop
            pass

        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = None

    if os.getenv("PAYLINK_ENABLE_REQUERY_WORKER", "false").lower() == "true":
        task = asyncio.create_task(_requery_loop())

    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title="PayLink API",
    description="Bill Payment and Digital Wallet Backend",
    version="0.4.0",
    lifespan=lifespan,
)

app.include_router(wallets_router)
app.include_router(billers_router)
app.include_router(configuration_router)
app.include_router(payments_router)
app.include_router(auth_router)
app.include_router(user_management_router)
app.include_router(reconciliation_router)
app.include_router(topupnet_callbacks_router)


@app.get("/", tags=["General"])
def home():
    return {"message": "Welcome to PayLink API"}


@app.get("/health", tags=["Health"])
def health_check():
    return {
        "status": "ok",
        "service": "PayLink API",
    }
