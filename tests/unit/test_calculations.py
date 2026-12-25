"""Pure calculations: money, dates, text, anomalies and forecasting."""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from backend.app.services.anomaly_service import robust_outliers
from backend.app.services.forecast_service import ForecastInputs, Receivable, compute_forecast, weighted_average
from backend.app.services.invoice_service import aging_bucket
from backend.app.utils.dates import DateRange, Period, add_months, month_keys, resolve_period
from backend.app.utils.money import calculate_invoice_totals, money, percent
from backend.app.utils.text import clean_text, name_similarity, spreadsheet_safe


class TestMoney:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [("1.005", "1.01"), ("2.675", "2.68"), ("-1.005", "-1.01"), (0.1 + 0.2, "0.30"), (None, "0.00")],
    )
    def test_rounds_half_up(self, value, expected):
        assert money(value) == D(expected)

    def test_percent_of_zero_is_zero(self):
        assert percent(D(5), D(0)) == 0


class TestInvoiceTotals:
    def test_total_with_discount_and_tax(self):
        totals = calculate_invoice_totals([(D(2), D("100.00")), (D(3), D("33.33"))], D("50.00"), D("8.25"))
        assert totals.line_totals == [D("200.00"), D("99.99")]
        assert totals.subtotal == D("299.99")
        assert totals.tax_amount == D("20.62")  # 249.99 * 8.25 % = 20.624...
        assert totals.total == D("270.61")

    def test_tax_is_applied_after_discount(self):
        assert calculate_invoice_totals([(D(1), D(100))], D(100), D(20)).tax_amount == 0

    def test_lines_are_rounded_before_summing(self):
        totals = calculate_invoice_totals([(D("0.5"), D("0.01")), (D("0.5"), D("0.01"))], D(0), D(0))
        assert totals.subtotal == D("0.02")

    @pytest.mark.parametrize(
        ("items", "discount", "tax", "message"),
        [
            ([], 0, 0, "at least one item"),
            ([(D(0), D(1))], 0, 0, "Quantities"),
            ([(D(1), D(-1))], 0, 0, "negative"),
            ([(D(1), D(10))], D(11), 0, "exceed the subtotal"),
            ([(D(1), D(10))], D(-1), 0, "Discount cannot be negative"),
            ([(D(1), D(10))], 0, D(101), "between 0 and 100"),
            ([(D(10), D("9999999999999.99"))], 0, 0, "too large"),
        ],
    )
    def test_rejects_invalid_input(self, items, discount, tax, message):
        with pytest.raises(ValueError, match=message):
            calculate_invoice_totals(items, D(discount), D(tax))


class TestDates:
    NOW = date(2026, 3, 15)

    @pytest.mark.parametrize(
        ("period", "expected"),
        [
            (Period.TODAY, (date(2026, 3, 15), date(2026, 3, 15))),
            (Period.LAST_7_DAYS, (date(2026, 3, 9), date(2026, 3, 15))),
            (Period.LAST_30_DAYS, (date(2026, 2, 14), date(2026, 3, 15))),
            (Period.CURRENT_MONTH, (date(2026, 3, 1), date(2026, 3, 15))),
            (Period.PREVIOUS_MONTH, (date(2026, 2, 1), date(2026, 2, 28))),
            (Period.LAST_12_MONTHS, (date(2025, 4, 1), date(2026, 3, 15))),
        ],
    )
    def test_presets(self, period, expected):
        assert resolve_period(period, now=self.NOW) == expected

    def test_financial_year_can_start_in_april(self):
        assert resolve_period(Period.CURRENT_FINANCIAL_YEAR, fiscal_start_month=4, now=self.NOW).start == date(
            2025, 4, 1
        )

    def test_custom_range_is_validated(self):
        with pytest.raises(ValueError, match="needs both"):
            resolve_period(Period.CUSTOM, self.NOW)
        with pytest.raises(ValueError, match="before"):
            resolve_period(Period.CUSTOM, self.NOW, self.NOW - timedelta(days=1))

    def test_previous_range_has_equal_length(self):
        rng = DateRange(date(2026, 3, 1), date(2026, 3, 10))
        assert rng.previous() == (date(2026, 2, 19), date(2026, 2, 28))

    def test_months_cross_the_year(self):
        assert add_months(date(2026, 1, 31), -2) == date(2025, 11, 1)
        assert month_keys(DateRange(date(2025, 12, 5), date(2026, 1, 2))) == ["2025-12", "2026-01"]


@pytest.mark.parametrize(
    ("late", "bucket"),
    [
        (-5, "Current"),
        (0, "Current"),
        (1, "1-30 days"),
        (30, "1-30 days"),
        (31, "31-60 days"),
        (60, "31-60 days"),
        (61, "61-90 days"),
        (90, "61-90 days"),
        (91, "Over 90 days"),
    ],
)
def test_aging_bucket_boundaries(late, bucket):
    as_of = date(2026, 6, 30)
    assert aging_bucket(as_of - timedelta(days=late), as_of) == bucket


class TestText:
    @pytest.mark.parametrize("value", ["=1+1", "+1", "-1", "@SUM(A1)", "\t=1", " =1"])
    def test_formulas_are_neutralised(self, value):
        assert spreadsheet_safe(value).startswith("'")

    def test_numbers_and_plain_text_are_unchanged(self):
        assert spreadsheet_safe(D("-5.00")) == D("-5.00")
        assert spreadsheet_safe("Acme") == "Acme"

    def test_control_and_bidi_characters_are_removed(self):
        assert clean_text("a\x00b\u202ec\n d") == "a b c d"

    def test_company_names_ignore_legal_suffixes(self):
        assert name_similarity("ACME Logistics, LLC", "Acme Logistics") == 1.0
        assert name_similarity("Acme Logistics", "Zenith Bakery") < 0.6
        assert name_similarity("", "Acme") == 0.0


class TestOutliers:
    def test_flags_only_high_values(self):
        values = [D(v) for v in (100, 105, 98, 102, 97, 101, 900, 1)]
        assert list(robust_outliers(values)) == [6]

    def test_small_or_constant_samples_are_not_flagged(self):
        assert robust_outliers([D(1), D(1000)]) == {}
        assert robust_outliers([D(100)] * 10) == {}


class TestForecast:
    AS_OF = date(2026, 1, 1)

    def inputs(self, **changes) -> ForecastInputs:
        base = {
            "as_of": self.AS_OF,
            "opening_balance": D(1000),
            "receivables": [],
            "average_delay_days": 5,
            "collection_lag_days": 30,
            "monthly_new_sales": D(0),
            "collection_rate": D(1),
            "monthly_expenses": D(0),
            "low_cash_threshold": D(0),
        }
        return ForecastInputs(**(base | changes))

    def test_open_invoice_arrives_once_after_the_usual_delay(self):
        item = Receivable("INV-1", self.AS_OF + timedelta(days=10), D(100))
        result = compute_forecast(self.inputs(receivables=[item]), 90)
        paid_days = [p for p in result["series"] if p["inflow"] > 0]
        assert [(p["date"], p["inflow"]) for p in paid_days] == [(self.AS_OF + timedelta(days=15), D("95.00"))]
        assert result["closing_balance"] == D("1095.00")

    def test_new_sales_start_only_after_the_lag(self):
        """This is what prevents double counting of invoices already issued."""
        result = compute_forecast(self.inputs(monthly_new_sales=D(3044)), 60)
        assert all(p["inflow"] == 0 for p in result["series"][:30])
        assert result["series"][30]["inflow"] == D("100.00")

    def test_old_debt_is_discounted_and_postponed(self):
        item = Receivable("INV-1", self.AS_OF - timedelta(days=120), D(1000))
        result = compute_forecast(self.inputs(receivables=[item]), 90)
        assert result["milestones"][1]["scheduled_receivables"] == 0
        assert result["closing_balance"] == D("1200.00")

    def test_shortage_date_and_band(self):
        result = compute_forecast(self.inputs(monthly_expenses=D(3044), low_cash_threshold=D(500)), 7)
        assert result["shortage_date"] == self.AS_OF + timedelta(days=6)
        last = result["series"][-1]
        assert last["low"] < last["balance"] < last["high"]
        assert last["balance"] == D("300.00")

    def test_horizons(self):
        days = [m["days"] for m in compute_forecast(self.inputs(), 90)["milestones"]]
        assert days == [7, 30, 60, 90]

    def test_weighted_average_favours_recent_months(self):
        assert weighted_average([D(300), D(200), D(100)]) == D("233.33")
        assert weighted_average([]) == 0
