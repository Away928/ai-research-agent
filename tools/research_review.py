"""Offline controls. Keep original vendor data separate from the model input."""
from collections import Counter
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import math
import re
from tools.claim_audit import audit_financial_markers

LABELS = {"roe_pct":"ROE", "gross_margin_pct":"毛利率",
          "revenue_growth_pct":"MBRevenue 同比", "net_profit_growth_pct":"净利同比",
          "debt_ratio_pct":"资产负债率"}
GROWTH = "revenue_growth_pct"
# Main-business revenue, same reporting window, as published. China Mobile:
# CNY millions, China Unicom: CNY. Compare growth only (no assumed vendor units).
FILINGS = {
    ("600941", "2026Q2"): (452663, 466989,
        "https://static.cninfo.com.cn/finalpage/2026-08-14/1225472195.PDF#page=11"),
    ("600050", "2026Q2"): (177955592892, 178356036169,
        "https://static.cninfo.com.cn/finalpage/2026-08-19/1225480058.PDF#page=111"),
}
RULES = """
研究约束（优先于模板示例）：
只使用本阶段提供的可比数字，标明指标期间、样本量及排除原因。缺值不得用前序分析补回。
营收增速字段仅代表供应商 MBRevenue 同比，未核对原表时不得当作营业收入或已核实的主营收入。
不同财报期、业务口径的数据不得混排或合并。单家公司不能代表行业。所有公司财务百分比紧跟对应 FIN 引用。
高毛利率不能证明利润金额集中。PEG 不是回本年限；资产负债率不是有息债务率。
区分事实、假设、反证。归因须提供机制和证据，缺少成本拆分不得断言算力投资导致利润下降。
"""


def _valid(value):
    return type(value) in (int, float) and abs(value) < 1e300 and math.isfinite(value)


def revenue_issue(row):
    """Return the exclusion reason. A numerical match is not evidence of scope."""
    growth = row.get(GROWTH)
    if growth is None:
        return "缺失"
    period = (row.get("_metric_periods") or {}).get(GROWTH)
    if not re.fullmatch(r"[0-9]{4}Q[1-4]", str(period)):
        return "期间不明"
    ref = FILINGS.get((str(row.get("code")), period))
    if not _valid(growth):
        return "无效增速"
    if ref and abs((ref[0] / ref[1] - 1) * 100 - growth) > 0.01:
        return "与披露的主营业务收入同比不符"
    pair = row.get("_revenue_inputs") or {}
    if not isinstance(pair, dict):
        return "两期原值无效"
    amounts = []
    for key, year in (("current", int(period[:4])), ("prior", int(period[:4])-1)):
        item = pair.get(key)
        if not isinstance(item, dict):
            return "缺两期原值"
        if (item.get("period") != f"{year}{period[4:]}" or not row.get("code")
                or item.get("code") != row.get("code")
                or item.get("field") != "profit.MBRevenue"):
            return "代码、字段或期间冲突"
        try:
            amount = Decimal(str(item.get("amount")))
        except InvalidOperation:
            return "原值无效"
        if not amount.is_finite() or abs(amount.adjusted()) > 300 or amount < 0 or (key == "prior" and not amount):
            return "原值或基数无效"
        amounts.append(amount)
    if abs((amounts[0] / amounts[1] - 1) * 100 - Decimal(str(growth))) > Decimal("0.005001"):
        return "同比复算不符"
    return ""


def comparable(fin):
    """For each metric choose the most covered period, latest on ties."""
    out = deepcopy(fin or {})
    rows = out.get("公司财务") or []
    for row in rows:
        row.pop("_excluded", None)
    counts = Counter(r.get("code") for r in rows)
    cohorts = {}
    for field in LABELS:
        periods = Counter()
        for r in rows:
            period = (r.get("_metric_periods") or {}).get(field)
            value = r.get(field)
            reason = ""
            if not r.get("code") or counts[r["code"]] != 1:
                reason = "代码缺失或重复"
            elif not _valid(value):
                reason = "缺失或非数值"
            elif not re.fullmatch(r"[0-9]{4}Q[1-4]", str(period)):
                reason = "期间不明"
            elif "过期" in str(r.get("_source")):
                reason = "缓存过期"
            elif field == GROWTH:
                reason = revenue_issue(r)
            if reason:
                r.setdefault("_excluded", {})[field] = reason
                r[field] = None
            else:
                periods[period] += 1
        chosen = max(periods, key=lambda p: (periods[p], p), default=None)
        for r in rows:
            if r.get(field) is not None and r["_metric_periods"][field] != chosen:
                r.setdefault("_excluded", {})[field] = "与比较期不同"
                r[field] = None
        cohorts[field] = {"期间": chosen, "有效": periods[chosen], "总数": len(rows)}
    out["可比样本"] = cohorts
    return out


def _plain(value):
    return re.sub(r"[^a-zA-Z0-9一-鿿.+_-]", " ", str(value)[:64])


def review(text, raw):
    """Heuristic editorial prompts plus reproducible internal consistency tests."""
    findings = []
    markers = audit_financial_markers(text, raw)
    if any(m["status"] != "record_value_match" for m in markers):
        findings.append("存在未通过采集快照核对的 FIN 引用，详见附录。")
    rules = [
        (r"PEG[^。；\n]{0,60}\d+\s*年", "PEG 无法直接换算为回本或估值消化年限。"),
        (r"利润(池|分布|份额)?[^。；\n]{0,10}集中|贡献了.*大部分.*利润",
         "请用同口径利润金额和样本合计验证利润集中度，不能只比较毛利率。"),
        (r"算力投资[^。；\n]{0,30}(侵蚀|恶化|拖累|导致)", "算力投资的利润影响需核对折旧、成本及业务结构。"),
    ]
    for pattern, explanation in rules:
        if re.search(pattern, text, re.I):
            findings.append(explanation)
    unmarked = []
    for number, line in enumerate(text.splitlines(), 1):
        if len(re.findall(r"\d\s*[%％]", line)) > line.count("[[FIN-"):
            unmarked.append(str(number))
    if unmarked:
        findings.append(f"含未标记百分比的原稿行（{len(unmarked)} 行，最多列 10 行）："
                        + "、".join(unmarked[:10]) + "。请核对来源与分母。")
    fin = comparable(raw.get("financial_data"))
    rows = fin.get("公司财务") or []
    if sum(1 for r in rows if (r.get("roe_pct") or 0) < 0) > 1 and re.search(
            r"负值仅|仅有?一家.{0,8}ROE.{0,5}负", text, re.I):
        findings.append("同一报告期内至少两家公司的 ROE 为负，请复核唯一性判断。")
    skipped = {r.get("code") for r in rows if GROWTH in r.get("_excluded", {})}
    if any(m.get("field") == GROWTH and m.get("code") in skipped for m in markers):
        findings.append("正文引用了不纳入比较的收入增速，即使与缓存一致也需复核。")
    excluded = {(str(r.get("code")), key) for r in rows for key in r.get("_excluded", {})}
    if any((m.get("code"), m.get("field")) in excluded and m.get("field") != GROWTH
           for m in markers):
        findings.append("存在被排除的其他财务指标引用，请核对来源和指标报告期。")
    if not findings and not rows:
        return ""
    lines = ["### 研究复核｜待人工确认", "规则仅提示疑点，不能代替原表核验。"]
    lines.extend("- " + msg for msg in findings)
    if rows:
        lines += ["", "按指标选覆盖最多的报告期，同数取较新期。样本为财务记录，非全部行情成分股。"]
        for key, info in fin["可比样本"].items():
            lines.append(f"- {LABELS[key]}：{info['期间'] or '无可比期间'}，"
                         f"{info['有效']}/{info['总数']} 条可比。")
        lines.append("\n**收入增速复核**（供应商 MBRevenue，不等于营业收入；未收录披露数据时仅核算术和期间）")
        for r in rows:
            period = (r.get("_metric_periods") or {}).get(GROWTH)
            ref = FILINGS.get((str(r.get("code")), period))
            note = (r.get("_excluded") or {}).get(GROWTH)
            status = "排除：" + note if note else "纳入比较"
            if ref:
                status += f"；[披露主营同比]({ref[2]}) {(ref[0] / ref[1]-1)*100:.2f}%"
            pair = r.get("_revenue_inputs")
            if isinstance(pair, dict) and all(isinstance(pair.get(k), dict) for k in ("current", "prior")):
                a, b = pair["current"], pair["prior"]
                status += f"；本期 {_plain(a.get('period'))} 原值 {_plain(a.get('amount'))}，同期 {_plain(b.get('period'))} 原值 {_plain(b.get('amount'))}"
            lines.append(f"- {_plain(r.get('name'))}（{_plain(r.get('code'))}）：{status}")
    return "\n".join(lines) + "\n\n---"
