from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.agents import common
from app.agents.advice.graph import advice_graph
from app.db.models import Goal, Investor, InvestorProfile, Recommendation
from app.db.session import get_db
from app.dependencies import require_self
from app.schemas.recommendation import RecommendationRead
from app.services.goal_simulation import apply_goal_simulation
from app.services.pdf_export import build_investment_target_sheet

router = APIRouter(
    prefix="/investors/{investor_id}/recommendations",
    tags=["recommendations"],
    dependencies=[Depends(require_self)],
)

# Forward-only status transitions per the tech-stack doc: pending -> approved -> confirmed.
NEXT_STATUS = {"pending": "approved", "approved": "confirmed"}


@router.post("/", response_model=RecommendationRead)
def create_recommendation(investor_id: int, goal_id: int, db: Session = Depends(get_db)):
    investor = db.get(Investor, investor_id)
    if investor is None:
        raise HTTPException(status_code=404, detail="Investor not found")

    profile = db.query(InvestorProfile).filter(InvestorProfile.investor_id == investor_id).first()
    if profile is None:
        raise HTTPException(status_code=404, detail="Investor profile not found")

    goal = db.query(Goal).filter(Goal.investor_id == investor_id, Goal.id == goal_id).first()
    if goal is None:
        raise HTTPException(status_code=404, detail="Goal not found")

    try:
        initial = common.initial_state(db, investor_id, profile, goal)
    except ValueError as exc:  # unknown risk level or country, or nothing to work with
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Same agent as the Advice page (analysis -> verified candidates -> one LLM call -> plan).
    state = advice_graph.invoke(initial)
    goal_dict, provider_name = initial["goal"], state["llm_provider"]

    recommendation = Recommendation(
        investor_id=investor_id,
        goal_id=goal_id,
        status="pending",
        payload=apply_goal_simulation(state["recommendation"], goal_dict, state["country_code"]),
        llm_provider=provider_name,
    )
    db.add(recommendation)
    db.commit()
    db.refresh(recommendation)
    return recommendation


@router.get("/", response_model=list[RecommendationRead])
def list_recommendations(investor_id: int, db: Session = Depends(get_db)):
    return db.query(Recommendation).filter(Recommendation.investor_id == investor_id).all()


@router.get("/{recommendation_id}", response_model=RecommendationRead)
def get_recommendation(investor_id: int, recommendation_id: int, db: Session = Depends(get_db)):
    recommendation = (
        db.query(Recommendation)
        .filter(Recommendation.investor_id == investor_id, Recommendation.id == recommendation_id)
        .first()
    )
    if recommendation is None:
        raise HTTPException(status_code=404, detail="Recommendation not found")
    return recommendation


def _get_recommendation_or_404(investor_id: int, recommendation_id: int, db: Session) -> Recommendation:
    recommendation = (
        db.query(Recommendation)
        .filter(Recommendation.investor_id == investor_id, Recommendation.id == recommendation_id)
        .first()
    )
    if recommendation is None:
        raise HTTPException(status_code=404, detail="Recommendation not found")
    return recommendation


def _advance_status(investor_id: int, recommendation_id: int, expected_current: str, db: Session) -> Recommendation:
    recommendation = _get_recommendation_or_404(investor_id, recommendation_id, db)
    if recommendation.status != expected_current:
        raise HTTPException(
            status_code=409,
            detail=f"Recommendation must be '{expected_current}' to perform this transition "
            f"(currently '{recommendation.status}')",
        )
    recommendation.status = NEXT_STATUS[expected_current]
    db.commit()
    db.refresh(recommendation)
    return recommendation


@router.post("/{recommendation_id}/approve", response_model=RecommendationRead)
def approve_recommendation(investor_id: int, recommendation_id: int, db: Session = Depends(get_db)):
    return _advance_status(investor_id, recommendation_id, "pending", db)


@router.post("/{recommendation_id}/confirm", response_model=RecommendationRead)
def confirm_recommendation(investor_id: int, recommendation_id: int, db: Session = Depends(get_db)):
    return _advance_status(investor_id, recommendation_id, "approved", db)


@router.get("/{recommendation_id}/export-pdf")
def export_recommendation_pdf(investor_id: int, recommendation_id: int, db: Session = Depends(get_db)):
    recommendation = _get_recommendation_or_404(investor_id, recommendation_id, db)

    investor = db.get(Investor, investor_id)
    goal = db.get(Goal, recommendation.goal_id) if recommendation.goal_id else None
    if goal is None:
        raise HTTPException(status_code=400, detail="Recommendation has no associated goal to export")

    pdf_bytes = build_investment_target_sheet(
        investor={"email": investor.email, "full_name": investor.full_name},
        goal={"category": goal.category, "target_amount": goal.target_amount, "target_date": goal.target_date},
        recommendation={"status": recommendation.status, "payload": recommendation.payload},
    )

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="investment-target-sheet-{recommendation.id}.pdf"'
        },
    )
