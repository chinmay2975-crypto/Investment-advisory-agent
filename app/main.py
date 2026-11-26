import logging
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    routes_advice,
    routes_auth,
    routes_countries,
    routes_goals,
    routes_holdings,
    routes_investor,
    routes_market_intelligence,
    routes_portfolio,
    routes_recommendation,
    routes_refinement,
    routes_scenario,
    routes_self_assessment,
    routes_tax,
)
from app.config import settings
from app.llm.base import ProviderError
from app.services.advice_plan import UnusableAdviceError
from app.jobs.self_assessment_job import run_self_assessment_batch

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
scheduler = BackgroundScheduler()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not scheduler.running:
        scheduler.add_job(
            run_self_assessment_batch,
            "interval",
            hours=settings.self_assessment_interval_hours,
            id="self_assessment_batch",
            replace_existing=True,
        )
        scheduler.start()
    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)


app = FastAPI(title="InvestAd API", lifespan=lifespan)


@app.exception_handler(ProviderError)
def _providers_unavailable(request: Request, exc: ProviderError) -> JSONResponse:
    """Every AI provider failed (overloaded, rate-limited or returned unusable output) even after
    the router's fallback and retry. Say so plainly instead of a bare 500; nothing was saved."""
    logger.warning("All LLM providers failed for %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "The AI providers are busy or returned an unusable answer. Nothing was saved; "
                           "please try again in a minute."},
        headers={"Retry-After": "60"},
    )


@app.exception_handler(UnusableAdviceError)
def _unusable_answer(request: Request, exc: UnusableAdviceError) -> JSONResponse:
    logger.warning("Unusable LLM answer for %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=502,
        content={"detail": "The AI's answer could not be turned into a plan, even after asking again. "
                           "Nothing was saved; please try again."},
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(routes_auth.router)
app.include_router(routes_countries.router)
app.include_router(routes_portfolio.router)
app.include_router(routes_advice.router)
app.include_router(routes_investor.router)
app.include_router(routes_goals.router)
app.include_router(routes_holdings.router)
app.include_router(routes_tax.router)
app.include_router(routes_recommendation.router)
app.include_router(routes_refinement.router)
app.include_router(routes_scenario.router)
app.include_router(routes_self_assessment.router)
app.include_router(routes_market_intelligence.router)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/health/deep")
def health_deep():
    """Touches the database too. The keep-alive workflow calls this so a free Supabase project
    sees activity and is not paused, and a sleeping free web service is woken up."""
    from sqlalchemy import text

    from app.db.session import engine

    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return {"status": "ok", "database": "ok"}
