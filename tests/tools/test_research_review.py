"""Offline regression cases. No vendor connection and no private report needed."""
from copy import deepcopy
import pytest
from tools.research_review import comparable, review, revenue_issue
from tools.data_sources.financial_data import FinancialDataSource
from tests.tools.data_sources.test_financial_periods import MixedQuarters


def sample():
    src = FinancialDataSource()
    src._get_latest_quarters = lambda: [(2026, 2)]
    return src._query_stock_financials(MixedQuarters(), "000001", "样本甲")


def test_revenue_cache_roundtrip(monkeypatch, tmp_path):
    from tools.data_sources import financial_data
    monkeypatch.setattr(financial_data, "_FINANCIAL_CACHE_FILE", tmp_path / "fin.json")
    src = FinancialDataSource()
    src._save_to_cache("样本", [sample()])
    row = src._from_cache("样本")[0]
    assert row["_revenue_inputs"]["current"]["amount"] == "112"
    assert row["_revenue_inputs"]["prior"]["amount"] == "100"
    assert not revenue_issue(row)
    row["_revenue_inputs"]["prior"]["period"] = "2025Q3"
    assert revenue_issue(row)


@pytest.mark.parametrize("code,cur,base,growth", [
    ("600941", 538035, 466989, 15.21),
    ("600050", 201363902351, 178356036169, 12.90),
])
def test_same_vendor_key_does_not_prove_same_basis(code, cur, base, growth):
    row = sample()
    row.update(code=code, revenue_growth_pct=growth)
    for key, amount in (("current", cur), ("prior", base)):
        row["_revenue_inputs"][key].update(code=code, amount=str(amount))
    assert "披露" in revenue_issue(row)
    assert comparable({"公司财务": [row]})["公司财务"][0]["revenue_growth_pct"] is None


def test_unknown_basis_and_old_cache():
    row = sample()
    row["_revenue_inputs"]["current"]["field"] = "revenue"
    assert revenue_issue(row)
    del row["_revenue_inputs"]
    assert revenue_issue(row)


def test_aggregate_never_blends_periods_or_mutates_input():
    rows = [sample() for _ in range(3)]
    for i, r in enumerate(rows):
        r["code"] = str(i)
        r["_metric_periods"]["roe_pct"] = "2025Q4" if i == 2 else "2026Q2"
    rows[2]["roe_pct"] = 75
    before = deepcopy(rows)
    result = comparable({"公司财务":rows})
    assert rows == before
    assert result["公司财务"][2]["roe_pct"] is None
    assert result["可比样本"]["roe_pct"] == {"期间":"2026Q2", "有效":2, "总数":3}


def test_check_logic_and_unmarked_numbers():
    data = {"financial_data":{"公司财务":[sample()]}}
    warnings = review("样本甲营收增速99%。PEG 7意味着要7年消化估值。利润池高度集中于芯片。", data)
    for label in ("未标记", "PEG", "利润金额"):
        assert label in warnings
    assert "PEG" not in review("公司估值待核实。", data)


def test_reconciled_and_missing_values_do_not_mix():
    row = sample()
    row.update(code="600941", revenue_growth_pct=-3.07)
    for key, amount in (("current", 452663), ("prior", 466989)):
        row["_revenue_inputs"][key].update(code="600941", amount=str(amount))
    assert not revenue_issue(row)
    row["_revenue_inputs"]["prior"]["amount"] = "0"
    assert revenue_issue(row)


@pytest.mark.parametrize("case", ["duplicate", "expired", "nan", "arithmetic", "unknown_period"])
def test_fail_closed_on_bad_observations(case):
    r = sample()
    if case == "expired":
        r["_source"] = "缓存(过期7天+)"
    elif case == "nan":
        r["revenue_growth_pct"] = float("nan")
    elif case == "arithmetic":
        r["revenue_growth_pct"] = 20.0
    elif case == "unknown_period":
        del r["_metric_periods"]["revenue_growth_pct"]
    rows = [r, deepcopy(r)] if case == "duplicate" else [r]
    assert comparable({"公司财务":rows})["可比样本"]["revenue_growth_pct"]["有效"] == 0


def test_only_one_negative_roe_claim_is_challenged():
    a, b = sample(), sample()
    a["roe_pct"], b["roe_pct"], b["code"] = -0.1, -3.0, "000002"
    result = review("ROE负值仅样本乙。", {"financial_data":{"公司财务":[a,b]}})
    assert "至少两家" in result
