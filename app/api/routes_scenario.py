from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.agents import common
from app.agents.scenario.graph import scenario_graph
from app.db.models import Goal, Investor, InvestorProfile, Recommendation, ScenarioRun
from app.db.session import get_db
from app.dependencies import require_self
from app.schemas.scenario import ScenarioRunRead
from app.services.goal_simulation import apply_goal_simulation

router = APIRouter(
    prefix="/investors/{investor_id}/goals/{goal_id}/scenarios",
    tags=["scenarios"],
    dependencies=[Depends(require_self)],
)


@router.post("/", response_model=ScenarioRunRead)
def create_scenario_run(investor_id: int, goal_id: int, db: Session = Depends(get_db)):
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
    goal_dict = initial["goal"]

    result = scenario_graph.invoke({"initial": initial})
    country_code = result["context"]["country_code"]

    recommendations = {}
    for variant in ("conservative", "balanced", "aggressive"):
        recommendation = Recommendation(
            investor_id=investor_id,
            goal_id=goal_id,
            status="pending",
            payload=apply_goal_simulation(result[variant], goal_dict, country_code),
            llm_provider=result["llm_provider"],
        )
        db.add(recommendation)
        recommendations[variant] = recommendation
    db.flush()

    scenario_run = ScenarioRun(
        investor_id=investor_id,
        goal_id=goal_id,
        conservative_recommendation_id=recommendations["conservative"].id,
        balanced_recommendation_id=recommendations["balanced"].id,
        aggressive_recommendation_id=recommendations["aggressive"].id,
    )
    db.add(scenario_run)
    db.commit()
    db.refresh(scenario_run)
    return scenario_run


@router.get("/", response_model=list[ScenarioRunRead])
def list_scenario_runs(investor_id: int, goal_id: int, db: Session = Depends(get_db)):
    return (
        db.query(ScenarioRun)
        .filter(ScenarioRun.investor_id == investor_id, ScenarioRun.goal_id == goal_id)
        .all()
    )


@router.get("/{scenario_run_id}", response_model=ScenarioRunRead)
def get_scenario_run(investor_id: int, goal_id: int, scenario_run_id: int, db: Session = Depends(get_db)):
    scenario_run = (
        db.query(ScenarioRun)
        .filter(
            ScenarioRun.investor_id == investor_id,
            ScenarioRun.goal_id == goal_id,
            ScenarioRun.id == scenario_run_id,
        )
        .first()
    )
    if scenario_run is None:
        raise HTTPException(status_code=404, detail="Scenario run not found")
    return scenario_run
