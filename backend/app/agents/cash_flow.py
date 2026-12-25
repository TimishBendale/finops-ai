"""Agent 4: cash flow analysis and forecasting."""

from __future__ import annotations

from backend.app.agents.base import Rendered, SpecialistAgent, call, chart, day, span, table


class CashFlowAgent(SpecialistAgent):
    """Explains past cash movements and projects future balances."""

    name = "cash_flow_agent"
    title = "Cash flow"
    description = "historical cash flow, cash forecasts up to 90 days, what-if scenarios, and spending increases"
    prompt = (
        "You are the cash flow agent. Analyse inflows, outflows and spending trends, and forecast cash with "
        "forecast_cash_flow. Use simulate_scenario for what-if questions; it never changes records. "
        "Always mention key assumptions and that a forecast is not a guarantee."
    )
    tools = (
        "calculate_net_cash_flow",
        "forecast_cash_flow",
        "simulate_scenario",
        "get_expense_changes",
        "get_expense_summary",
    )

    def plan(self, intents, params):
        calls = []
        if "cash_flow" in intents:
            calls.append(call("calculate_net_cash_flow", **(params.get("period_args") or {"period": "last_12_months"})))
        if "expense_changes" in intents:
            calls.append(call("get_expense_changes"))
        if "forecast" in intents:
            calls.append(call("forecast_cash_flow", horizon_days=params.get("horizon_days", 30)))
        if "scenario" in intents:
            args = {k: params[k] for k in ("horizon_days",) if k in params}
            calls.append(call("simulate_scenario", **args, **params.get("scenario", {})))
        return calls

    def render(self, tool, data, money):
        return {
            "calculate_net_cash_flow": self._history,
            "forecast_cash_flow": self._forecast,
            "simulate_scenario": self._scenario,
            "get_expense_changes": self._changes,
        }.get(tool, lambda *_: Rendered(""))(data, money)

    @staticmethod
    def _history(data, money):
        months = data["months"]
        best, worst = max(months, key=lambda m: m["net"]), min(months, key=lambda m: m["net"])
        text = (
            f"From {span(data)}, cash in was {money(data['total_inflow'])} and cash out "
            f"{money(data['total_outflow'])}: a **net cash flow of {money(data['net_cash_flow'])}**."
        )
        if len(months) > 1:
            text += (
                f" The strongest month was {best['month']} ({money(best['net'])}) and the weakest "
                f"{worst['month']} ({money(worst['net'])})."
            )
        columns = {"month": "Month", "inflow": "Cash in", "outflow": "Cash out", "net": "Net"}
        return Rendered(
            text,
            [table("Monthly cash flow", months, columns, ["inflow", "outflow", "net"])],
            [chart("bar_grouped", "Monthly cash flow", months, "month", {"inflow": "Cash in", "outflow": "Cash out"})],
            [{"label": "Cash flow report", "report_type": "cash-flow"}],
        )

    @staticmethod
    def _forecast(data, money):
        last = data["milestones"][-1]
        text = (
            f"Starting from {money(data['opening_balance'])}, the projected cash balance in "
            f"{data['horizon_days']} days is **{money(last['projected_balance'])}** "
            f"(range {money(last['low'])} to {money(last['high'])}). Expected inflow is "
            f"{money(last['expected_inflow'])} and outflow {money(last['expected_outflow'])}."
        )
        if data["shortage_date"]:
            text += (
                f"\n\n**Possible cash shortage:** the balance may fall below your "
                f"{money(data['low_cash_threshold'])} threshold around {day(data['shortage_date'])}."
            )
        else:
            text += f" The balance stays above your {money(data['low_cash_threshold'])} threshold."
        text += "\n\nAssumptions:\n" + "\n".join(f"- {a}" for a in data["assumptions"])
        text += f"\n\n*{data['limitations'][0]}*"
        columns = {
            "days": "Days",
            "date": "Date",
            "expected_inflow": "Inflow",
            "expected_outflow": "Outflow",
            "projected_balance": "Projected balance",
            "low": "Low case",
            "high": "High case",
        }
        return Rendered(
            text,
            [
                table(
                    "Forecast milestones",
                    data["milestones"],
                    columns,
                    ["expected_inflow", "expected_outflow", "projected_balance", "low", "high"],
                )
            ],
            [
                chart(
                    "forecast",
                    "Projected cash balance",
                    data["series"],
                    "date",
                    {"balance": "Expected", "low": "Low case", "high": "High case"},
                )
            ],
        )

    @staticmethod
    def _scenario(data, money):
        last, now = data["comparison"][-1], data["cash_impact"]
        impact = f"{money(abs(now))} {'more' if now > 0 else 'less'}" if now else "the same amount of"
        text = (
            f"**Scenario: {', '.join(data['changes'])}.** In {data['horizon_days']} days you would have {impact} cash, "
            f"**{money(last['scenario'])}** instead of {money(last['current'])}."
        )
        if (shortage := data["scenario"]["shortage_date"]) and not data["current"]["shortage_date"]:
            text += (
                f"\n\n**New risk:** cash would fall below your {money(data['low_cash_threshold'])} threshold "
                f"around {day(shortage)}."
            )
        text += "\n\nAssumptions:\n" + "\n".join(f"- {a}" for a in data["assumptions"])
        text += f"\n\n*{data['notice']}*"
        columns = {"metric": "Measure", "current": "Current", "scenario": "Scenario", "difference": "Difference"}
        series = {"current": "Current forecast", "scenario": "Scenario"}
        return Rendered(
            text,
            [table("Current and scenario", data["comparison"], columns, ["current", "scenario", "difference"])],
            [chart("lines", "Cash balance: current forecast and scenario", data["series"], "date", series)],
        )

    @staticmethod
    def _changes(data, money):
        rising = [r for r in data["categories"] if r["significant"]]
        base = f"compared with the average of the {data['baseline_months']} months before"
        if rising:
            lines = [
                f"- **{r['category']}**: {money(r['latest_month'])} versus {money(r['baseline_average'])}"
                + (f" (+{r['change_pct']:.1f}%)" if r["change_pct"] is not None else " (new spending)")
                for r in rising
            ]
            text = f"In {data['month']}, these expenses rose by 25% or more {base}:\n\n" + "\n".join(lines)
        else:
            text = f"In {data['month']}, no expense category rose by 25% or more {base}."
        columns = {
            "category": "Category",
            "latest_month": "Latest month",
            "baseline_average": "Average",
            "change": "Change",
            "change_pct": "Change %",
        }
        return Rendered(
            text,
            [table("Expense changes", data["categories"], columns, ["latest_month", "baseline_average", "change"])],
        )
