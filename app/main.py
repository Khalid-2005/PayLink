
from fastapi import FastAPI

app = FastAPI(
    title="PayLink API",
    description="Bill Payment and Digital Wallet Backend",
    version="0.1.0"
)


@app.get("/", tags=["General"])
def home():
    return {
        "message": "Welcome to PayLink API"
    }


@app.get("/health", tags=["Health"])
def health_check():
    return {
        "status": "ok",
        "service": "PayLink API"
    }
