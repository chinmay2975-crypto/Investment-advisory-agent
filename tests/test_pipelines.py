"""Goal-based recommendations, refinement and scenarios all run the position-level pipeline:
portfolio analysis -> verified candidates -> one LLM call -> plan computed in code."""

from datetime import datetime, timedelta, timezone

import pytest

from app.db.models import Goal, Holding, Investor, InvestorProfile, Recommendation
from app.llm.base import LLMClient
from app.llm.router import LLMRouter
from app.schemas.recommendation import AdviceOutput, AdvicePosition, ScenarioOutput
from app.services import instrument_universe
from tests import market_fakes


def advice(what: str, *positions: tuple[str, float]) -> AdviceOutput:
    return AdviceOutput(
        what=what,
        positions=[AdvicePosition(ticker=t, target_weight=w, reason=f"reason for {t}") for t, w in positions],
        why="Because",
        expected_behavior="Steady",
        goal_probability=0.7,
        risks=["Market risk"],
    )


BALANCED = advice("balanced pick", ("RELIANCE.NS", 30), ("TCS.NS", 20), ("NIFTYBEES.NS", 10), ("GILT5YBEES.NS", 40))
THREE = ScenarioOutput(
    conservative=advice("conservative pick", ("RELIANCE.NS", 10), ("TCS.NS", 10), ("NIFTYBEES.NS", 10), ("GILT5YBEES.NS", 70)),
    balanced=BALANCED,
    aggressive=advice("aggressive pick", ("RELIANCE.NS", 40), ("TCS.NS", 30), ("NIFTYBEES.NS", 20), ("GILT5YBEES.NS", 10)),
)


class Scripted(LLMClient):
    """Returns queued outputs in order (the last one repeats) and records every prompt."""

    name = "fake"

    def __init__(self, *outputs):
        self.outputs, self.prompts, self.schemas = list(outputs), [], []

    def generate(self, prompt, schema):
        self.prompts.append(prompt)
        self.schemas.append(schema)
        output = self.outputs.pop(0) if len(self.outputs) > 1 else self.outputs[0]
        assert isinstance(output, schema), f"pipeline asked for {schema.__name__}"
        return output


@pytest.fixture
def use_llm(monkeypatch):
    market_fakes.install(monkeypatch)
    monkeypatch.setattr("app.agents.advice.nodes.query_context", lambda *a, **k: [])

    def _use(*outputs) -> Scripted:
        client = Scripted(*outputs)
        router = LLMRouter([client])
        monkeypatch.setattr("app.agents.advice.nodes.get_router", lambda: router)
        monkeypatch.setattr("app.agents.common.get_router", lambda: router)
        return client

    return _use


def seed(db, holdings=True, country=None):
    investor = Investor(email="pipeline@example.com", hashed_password="x")
    db.add(investor)
    db.flush()
    db.add(InvestorProfile(investor_id=investor.id, risk_cadence="Balanced", horizon_years=15, country=country))
    if holdings:
        bought = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=800)
        db.add(Holding(investor_id=investor.id, ticker="RELIANCE.NS", quantity=10, cost_basis=2000, acquired_at=bought))
        db.add(Holding(investor_id=investor.id, ticker="TCS.NS", quantity=5, cost_basis=3000, acquired_at=bought))
    goal = Goal(
        investor_id=investor.id,
        category="Retirement",
        target_amount=1_000_000,
        current_amount=50_000,
        target_date=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=365 * 15),
        contribution_cadence="monthly",
        contribution_amount=2000,
    )
    db.add(goal)
    db.commit()
    return investor, goal


def assert_position_level(payload: dict):
    assert sum(p["target_weight"] for p in payload["positions"]) == pytest.approx(100, abs=0.2)
    assert all(p["action"] in {"buy", "add", "hold", "trim", "sell"} and p["reason"] for p in payload["positions"])
    assert payload["suggested_instruments"] == [p["ticker"] for p in payload["positions"] if p["target_weight"] > 0]
    assert payload["rebalance"]["trades"] and payload["rebalance"]["cash_left"] >= 0
    assert payload["contribution_plan"]["amount"] == 2000
    assert payload["goal_probability_method"] == "monte_carlo"


# --------------------------------------------------------------------------- goal-based recommendation
def test_goal_recommendation_is_position_level_with_one_llm_call(client, db_session, auth_headers, use_llm):
    investor, goal = seed(db_session)
    llm = use_llm(BALANCED)

    response = client.post(f"/investors/{investor.id}/recommendations/?goal_id={goal.id}", headers=auth_headers(investor.id))
    assert response.status_code == 200
    payload = response.json()["payload"]

    assert len(llm.prompts) == 1 and llm.schemas == [AdviceOutput]
    assert_position_level(payload)
    assert payload["target_allocation"] == {"equity": 60.0, "bonds": 40.0}
    prompt = llm.prompts[0]
    assert "Retirement: reach 1000000.0" in prompt and "Contribution: 2000.0 per monthly" in prompt
    assert "RELIANCE.NS | Reliance Industries | Energy" in prompt and "long-term" in prompt  # holdings with tax term
    assert "GILT5YBEES.NS | Nippon India 5-Year Gilt ETF" in prompt  # verified candidates


def test_goal_recommendation_without_holdings_needs_a_country(client, db_session, auth_headers, use_llm):
    investor, goal = seed(db_session, holdings=False)
    llm = use_llm(BALANCED)
    response = client.post(f"/investors/{investor.id}/recommendations/?goal_id={goal.id}", headers=auth_headers(investor.id))
    assert response.status_code == 400 and "country" in response.json()["detail"]
    assert llm.prompts == []


def test_goal_recommendation_builds_a_new_portfolio_when_only_a_country_is_set(client, db_session, auth_headers, use_llm):
    investor, goal = seed(db_session, holdings=False, country="IN")
    use_llm(advice("start fresh", ("NIFTYBEES.NS", 60), ("GILT5YBEES.NS", 40)))
    payload = client.post(
        f"/investors/{investor.id}/recommendations/?goal_id={goal.id}", headers=auth_headers(investor.id)
    ).json()["payload"]
    assert [(p["ticker"], p["action"]) for p in payload["positions"]] == [("NIFTYBEES.NS", "buy"), ("GILT5YBEES.NS", "buy")]
    assert payload["rebalance"] is None  # nothing to rebalance yet
    assert {s["ticker"]: s["amount"] for s in payload["contribution_plan"]["split"]} == {"NIFTYBEES.NS": 1200.0, "GILT5YBEES.NS": 800.0}


# --------------------------------------------------------------------------- refinement
def _saved_recommendation(db, investor, goal, payload):
    recommendation = Recommendation(investor_id=investor.id, goal_id=goal.id, status="pending", payload=payload, llm_provider="fake")
    db.add(recommendation)
    db.commit()
    return recommendation


PRIOR = {
    "what": "Hold RELIANCE.NS and TCS.NS, add bonds",
    "positions": [
        {"ticker": "RELIANCE.NS", "target_weight": 40.0},
        {"ticker": "TCS.NS", "target_weight": 30.0},
        {"ticker": "GILT5YBEES.NS", "target_weight": 30.0},
        {"ticker": "INFY.NS", "target_weight": 0.0},
    ],
    "target_allocation": {"equity": 70, "bonds": 30},
    "suggested_instruments": ["RELIANCE.NS", "TCS.NS", "GILT5YBEES.NS"],
}


def test_refinement_keeps_positions_and_accumulates_constraints(client, db_session, auth_headers, use_llm):
    investor, goal = seed(db_session)
    origin = _saved_recommendation(db_session, investor, goal, PRIOR)
    headers = auth_headers(investor.id)
    llm = use_llm(
        advice("Exit TCS.NS into GILT5YBEES.NS", ("RELIANCE.NS", 40), ("TCS.NS", 0), ("GILT5YBEES.NS", 60)),
        advice("More gold", ("RELIANCE.NS", 30), ("TCS.NS", 0), ("GILT5YBEES.NS", 50), ("GOLDBEES.NS", 20)),
    )

    first = client.post(
        f"/investors/{investor.id}/recommendations/{origin.id}/refine", json={"message": "remove TCS"}, headers=headers
    )
    assert first.status_code == 200
    payload = first.json()["payload"]
    assert_position_level(payload)
    by = {p["ticker"]: p for p in payload["positions"]}
    assert by["TCS.NS"]["action"] == "sell" and "TCS.NS" not in payload["suggested_instruments"]
    sold = next(t for t in payload["rebalance"]["trades"] if t["ticker"] == "TCS.NS")
    assert sold["side"] == "sell" and sold["units"] == 5 and "long-term" in sold["tax_note"]

    prompt = llm.prompts[0]
    assert "PREVIOUS SUGGESTION" in prompt
    assert "RELIANCE.NS 40, TCS.NS 30, GILT5YBEES.NS 30" in prompt  # prior weights, zero-weight ones omitted
    assert 'THE INVESTOR NOW ASKS: "remove TCS"' in prompt and "Exclusions: ['remove TCS']" in prompt

    second = client.post(
        f"/investors/{investor.id}/recommendations/{first.json()['id']}/refine",
        json={"message": "add more gold"},
        headers=headers,
    )
    assert second.status_code == 200
    assert "GOLDBEES.NS" in second.json()["payload"]["suggested_instruments"]
    assert "Exclusions: ['remove TCS']" in llm.prompts[1] and "Tilts: ['add more gold']" in llm.prompts[1]  # earlier turn kept
    assert len(llm.prompts) == 2  # one generation call per turn

    session = client.get(f"/investors/{investor.id}/recommendations/{origin.id}/refinement-session", headers=headers).json()
    assert session["active_constraints"] == {"exclusions": ["remove TCS"], "tilts": ["add more gold"], "other": []}

    stale = client.post(
        f"/investors/{investor.id}/recommendations/{origin.id}/refine", json={"message": "again"}, headers=headers
    )
    assert stale.status_code == 409


def test_refining_a_suggestion_made_before_positions_existed(client, db_session, auth_headers, use_llm):
    investor, goal = seed(db_session)
    old = _saved_recommendation(
        db_session, investor, goal,
        {"what": "60/40 split", "target_allocation": {"stocks": 60, "bonds": 40}, "suggested_instruments": ["VTI", "BND"]},
    )
    llm = use_llm(BALANCED)
    response = client.post(
        f"/investors/{investor.id}/recommendations/{old.id}/refine", json={"message": "lower risk"}, headers=auth_headers(investor.id)
    )
    assert response.status_code == 200
    assert_position_level(response.json()["payload"])
    assert "not position-level" in llm.prompts[0] and "['VTI', 'BND']" in llm.prompts[0]


def test_instruments_named_by_the_investor_become_candidates(monkeypatch):
    universe = instrument_universe.load_universe("IN")
    market_fakes.install(monkeypatch, prices={i["ticker"]: (market_fakes.series(100, seed=n), "INR") for n, i in enumerate(universe)})

    def named(text, held=frozenset()):
        return {i["ticker"] for i in instrument_universe.mentioned("IN", text, None, set(held))}

    assert named("please add Titan and some ICICIBANK. Also tcs.") == {"TITAN.NS", "ICICIBANK.NS", "TCS.NS"}
    assert named("more Bharat Bond ETF April 2030") == {"EBBETF0430.NS"}
    assert named("add tcs", held={"TCS.NS"}) == set()  # already a holding
    assert named("more bonds and less risk") == set()  # generic words name nothing
    assert named("I like Nippon funds") == set()  # 'Nippon' starts many names: ambiguous, so no match


# --------------------------------------------------------------------------- scenarios
def test_scenarios_come_from_one_llm_call_and_are_position_level(client, db_session, auth_headers, use_llm):
    investor, goal = seed(db_session)
    llm = use_llm(THREE)
    headers = auth_headers(investor.id)

    response = client.post(f"/investors/{investor.id}/goals/{goal.id}/scenarios/", headers=headers)
    assert response.status_code == 200
    body = response.json()

    assert len(llm.prompts) == 1 and llm.schemas == [ScenarioOutput]  # was three calls
    prompt = llm.prompts[0]
    assert "THREE alternative portfolios" in prompt
    assert "conservative: asset mix near stocks 40%, bonds 60%" in prompt and "aggressive: asset mix near stocks 85%, bonds 15%" in prompt

    payloads = {v: body[f"{v}_recommendation"]["payload"] for v in ("conservative", "balanced", "aggressive")}
    assert {v: p["what"] for v, p in payloads.items()} == {
        "conservative": "conservative pick", "balanced": "balanced pick", "aggressive": "aggressive pick"}
    for payload in payloads.values():
        assert_position_level(payload)
    assert [p["target_allocation"]["bonds"] for p in payloads.values()] == [70.0, 40.0, 10.0]
    assert len({body[f"{v}_recommendation"]["id"] for v in payloads}) == 3

    # probabilities are simulated per variant, not the model's identical 0.7 guesses
    assert all(p["llm_goal_probability"] == 0.7 for p in payloads.values())
    assert len({p["goal_probability"] for p in payloads.values()}) == 3
    volatilities = [p["simulation"]["volatility"] for p in payloads.values()]
    assert volatilities == sorted(volatilities)

    assert len(client.get(f"/investors/{investor.id}/goals/{goal.id}/scenarios/", headers=headers).json()) == 1
    assert client.get(f"/investors/{investor.id}/goals/{goal.id}/scenarios/{body['id']}", headers=headers).json()["id"] == body["id"]


def test_scenarios_retry_once_when_a_variant_is_unusable(client, db_session, auth_headers, use_llm):
    investor, goal = seed(db_session)
    broken = THREE.model_copy(update={"aggressive": advice("invented", ("RELIANCE.NS", 0), ("TCS.NS", 0), ("MADEUP.NS", 100))})
    llm = use_llm(broken, THREE)
    response = client.post(f"/investors/{investor.id}/goals/{goal.id}/scenarios/", headers=auth_headers(investor.id))
    assert response.status_code == 200
    assert len(llm.prompts) == 2 and "aggressive portfolio had no usable positions" in llm.prompts[1]
    assert response.json()["aggressive_recommendation"]["payload"]["what"] == "aggressive pick"


def test_pdf_export_includes_positions_and_trades(client, db_session, auth_headers, use_llm):
    import io

    import pdfplumber

    investor, goal = seed(db_session)
    use_llm(BALANCED)
    headers = auth_headers(investor.id)
    rec = client.post(f"/investors/{investor.id}/recommendations/?goal_id={goal.id}", headers=headers).json()
    pdf = client.get(f"/investors/{investor.id}/recommendations/{rec['id']}/export-pdf", headers=headers)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    with pdfplumber.open(io.BytesIO(pdf.content)) as doc:
        text = "\n".join(page.extract_text() or "" for page in doc.pages)
    assert "Positions" in text and "GILT5YBEES.NS" in text and "reason for RELIANCE.NS" in text
    assert "Trades to get there (INR" in text and "Sell TCS.NS" in text and "Buy GILT5YBEES.NS" in text
    assert "Each monthly contribution of 2,000" in text and "not licensed" in text


def test_provider_outage_is_a_clear_503_and_saves_nothing(client, db_session, auth_headers, use_llm, monkeypatch):
    from app.llm.base import ProviderError

    class Down(LLMClient):
        name = "down"

        def generate(self, prompt, schema):
            raise ProviderError("503 UNAVAILABLE", status_code=503)

    monkeypatch.setattr("app.llm.router.time.sleep", lambda s: None)
    investor, goal = seed(db_session)
    use_llm(BALANCED)
    router = LLMRouter([Down()])
    monkeypatch.setattr("app.agents.advice.nodes.get_router", lambda: router)
    monkeypatch.setattr("app.agents.common.get_router", lambda: router)
    headers = auth_headers(investor.id)
    for url in (f"/investors/{investor.id}/recommendations/?goal_id={goal.id}", f"/investors/{investor.id}/goals/{goal.id}/scenarios/"):
        response = client.post(url, headers=headers)
        assert response.status_code == 503 and "try again" in response.json()["detail"]
        assert response.headers["retry-after"] == "60"
    assert db_session.query(Recommendation).count() == 0


def test_answer_still_unusable_after_retry_is_a_clear_502(client, db_session, auth_headers, use_llm):
    investor, goal = seed(db_session)
    use_llm(advice("nonsense", ("RELIANCE.NS", 0), ("TCS.NS", 0), ("MADEUP.NS", 100)))
    response = client.post(f"/investors/{investor.id}/recommendations/?goal_id={goal.id}", headers=auth_headers(investor.id))
    assert response.status_code == 502 and "Nothing was saved" in response.json()["detail"]


def test_groq_uses_strict_schema_mode_where_possible():
    from app.agents.refinement.nodes import ConstraintSplit
    from app.llm.groq_client import strict_json_schema
    from app.schemas.self_assessment import ReflectionOutput

    for schema in (AdviceOutput, ScenarioOutput, ReflectionOutput):
        strict = strict_json_schema(schema)
        assert strict is not None, schema.__name__
        objects = [strict, *strict.get("$defs", {}).values()]
        assert all(o["additionalProperties"] is False and set(o["required"]) == set(o["properties"]) for o in objects)
    assert strict_json_schema(ConstraintSplit) is None  # optional lists: keeps JSON mode
    assert AdviceOutput.model_json_schema() != strict_json_schema(AdviceOutput)  # original schema left untouched
