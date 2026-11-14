import io
from datetime import datetime, timezone

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


HEADER_STYLE = TableStyle(
    [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2c3e50")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
    ]
)


def build_investment_target_sheet(investor: dict, goal: dict, recommendation: dict) -> bytes:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter)
    styles = getSampleStyleSheet()
    payload = recommendation["payload"]
    rebalance = payload.get("rebalance") or {}
    currency = rebalance.get("currency", "")
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=8, leading=10)

    elements = [
        Paragraph("Investment Target Sheet", styles["Title"]),
        Spacer(1, 12),
        Paragraph(f"Investor: {investor.get('full_name') or investor.get('email')}", styles["Normal"]),
        Paragraph(
            f"Goal: {goal.get('category')} — target {goal.get('target_amount'):,.2f} {currency} "
            f"by {str(goal.get('target_date'))[:10]}",
            styles["Normal"],
        ),
        Paragraph(f"Recommendation status: {recommendation['status']}", styles["Normal"]),
        Paragraph(f"Generated: {datetime.now(timezone.utc).isoformat()}", styles["Normal"]),
        Spacer(1, 12),
        Paragraph("What", styles["Heading2"]),
        Paragraph(payload["what"], styles["Normal"]),
        Spacer(1, 8),
    ]

    allocation_rows = [["Asset class", "Target %"]] + [
        [asset_class, f"{pct:.1f}%"] for asset_class, pct in payload["target_allocation"].items()
    ]
    table = Table(allocation_rows, hAlign="LEFT")
    table.setStyle(HEADER_STYLE)
    elements.append(table)
    elements.append(Spacer(1, 8))

    positions = payload.get("positions") or []
    if positions:
        elements.append(Paragraph("Positions", styles["Heading2"]))
        rows = [["Instrument", "Action", "Now", "Target", "Why this one"]] + [
            [
                Paragraph(f"<b>{p['ticker']}</b><br/>{p.get('name') or ''}", small),
                p["action"].capitalize(),
                f"{p['current_weight']:.1f}%",
                f"{p['target_weight']:.1f}%",
                Paragraph(p.get("reason") or "", small),
            ]
            for p in positions
        ]
        position_table = Table(rows, hAlign="LEFT", colWidths=[125, 45, 42, 42, 250], repeatRows=1)
        position_table.setStyle(HEADER_STYLE)
        position_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("FONTSIZE", (0, 0), (-1, -1), 8)]))
        elements.append(position_table)
    else:  # suggestions saved before positions existed
        elements.append(
            Paragraph("Suggested instruments: " + ", ".join(payload["suggested_instruments"]), styles["Normal"])
        )
    elements.append(Spacer(1, 12))

    trades = rebalance.get("trades") or []
    if trades:
        elements.append(Paragraph(f"Trades to get there ({currency}, prices when generated)", styles["Heading2"]))
        rows = [["Trade", "Units", "Price", "Amount"]] + [
            [
                Paragraph(f"<b>{t['side'].capitalize()} {t['ticker']}</b><br/>{t.get('tax_note') or t.get('name') or ''}", small),
                f"{t['units']:g}",
                f"{t['price']:,.2f}",
                f"{t['amount']:,.2f}",
            ]
            for t in trades
        ]
        trade_table = Table(rows, hAlign="LEFT", colWidths=[270, 60, 80, 94], repeatRows=1)
        trade_table.setStyle(HEADER_STYLE)
        trade_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("FONTSIZE", (0, 0), (-1, -1), 8)]))
        elements.append(trade_table)
        elements.append(
            Paragraph(
                f"Sells {rebalance['total_sells']:,.2f}, buys {rebalance['total_buys']:,.2f}, left in cash "
                f"{rebalance['cash_left']:,.2f} {currency}. Whole units, before brokerage, taxes and price moves.",
                small,
            )
        )
        elements.append(Spacer(1, 12))

    plan = payload.get("contribution_plan")
    if plan:
        split = ", ".join(f"{s['ticker']} {s['amount']:,.0f}" for s in plan["split"])
        elements.append(Paragraph(f"Each {plan['cadence']} contribution of {plan['amount']:,.0f}: {split}", styles["Normal"]))
        elements.append(Spacer(1, 12))

    elements.append(Paragraph("Why", styles["Heading2"]))
    elements.append(Paragraph(payload["why"], styles["Normal"]))
    elements.append(Spacer(1, 8))

    elements.append(Paragraph("Expected behavior", styles["Heading2"]))
    elements.append(Paragraph(payload["expected_behavior"], styles["Normal"]))
    elements.append(Spacer(1, 8))

    elements.append(Paragraph(f"Estimated goal probability: {payload['goal_probability']:.0%}", styles["Normal"]))
    elements.append(Spacer(1, 8))

    elements.append(Paragraph("Risks", styles["Heading2"]))
    for risk in payload["risks"]:
        elements.append(Paragraph(f"• {risk}", styles["Normal"]))
    elements.append(Spacer(1, 12))
    elements.append(
        Paragraph("General information for educational purposes, not licensed financial, tax or investment advice.", small)
    )

    doc.build(elements)
    return buffer.getvalue()
