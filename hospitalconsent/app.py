from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import api, console, transports, worker


@asynccontextmanager
async def lifespan(app):
    transports.load_plugins()
    worker.start_background()
    yield


app = FastAPI(title="Hospital consent ledger", lifespan=lifespan, docs_url="/api/docs", redoc_url=None)
app.include_router(api.router)
app.include_router(console.router)


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True}
