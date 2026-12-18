from fastapi import FastAPI

from app.services.integrations.topupnet.mock_server import create_topupnet_router

app = FastAPI(title="TopUpNet Mock", version="1.0.0")
app.include_router(create_topupnet_router())


@app.get("/health")
def health():
    return {"status": "ok", "service": "TopUpNet Mock"}
