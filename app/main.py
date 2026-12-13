
from fastapi import FastAPI

from app.api.routes.user_management import router as user_management_router
from app.api.routes.auth import router as auth_router
from app.api.routes.wallets import router as wallets_router
from app.api.routes.billers import router as billers_router


app = FastAPI(
    title="PayLink API",
    description="Bill Payment and Digital Wallet Backend",
    version="0.4.0",
)

app.include_router(wallets_router)
app.include_router(billers_router)
app.include_router(auth_router)
app.include_router(user_management_router)


@app.get("/", tags=["General"])
def home():
    return {
        "message": "Welcome to PayLink API"
    }


@app.get("/health", tags=["Health"])
def health_check():
    return {
        "status": "ok",
        "service": "PayLink API",
    }
