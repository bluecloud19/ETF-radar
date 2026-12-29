#!/usr/bin/env python3
"""ETF 观察台溯源与研报回溯核对（可复算）。

输入：data/provenance.json（字段级溯源 + 研报清单 + API陷阱）
      data/backtests.json（逐条回溯记录 + 不可复现项）
输出：data/provenance_check.json（结构化结论，供看板/周度复盘引用）
      appendix_provenance.md（如实记录核对过程、不一致归因与解决方案）
"""
import json
from collections import Counter, defaultdict
from pathlib import Path

BASE = Path(__file__).resolve().parent
PROV = json.loads((BASE / "data" / "provenance.json").read_text(encoding="utf-8"))
UNI = json.loads((BASE / "data" / "universe.json").read_text(encoding="utf-8"))
LATEST = json.loads((BASE / "data" / "latest.json").read_text(encoding="utf-8"))
BACK = json.loads((BASE / "data" / "backtests.json").read_text(encoding="utf-8"))
BASKET = json.loads((BASE / "data" / "r01_basket.json").read_text(encoding="utf-8"))
MR = json.loads((BASE / "data" / "market_reference.json").read_text(encoding="utf-8")) if (BASE / "data" / "market_reference.json").exists() else {}
EV = json.loads((BASE / "data" / "event_windows_metrics.json").read_text(encoding="utf-8")) if (BASE / "data" / "event_windows_metrics.json").exists() else {}
REPORTS = {r["id"]: r for r in PROV["reports"]}


def classify(item, diff, pct):
    if abs(diff) <= 0.05 or (pct is not None and abs(pct) <= 1.0):
        return "A 一致"
    cause = item.get("cause", "")
    if pct is not None and abs(pct) >= 10.0 and ("数据商" in cause or "Choice" in cause):
        return "C 口径冲突"
    return "B 方向一致·幅度差"


def compute():
    rows = []
    for it in BACK["items"]:
        pub, rec = float(it["published"]), float(it["recomputed"])
        diff = rec - pub
        pct = (diff / abs(pub) * 100.0) if abs(pub) > 1e-9 else None
        verdict = classify(it, diff, pct)
        rows.append({**it, "diff": round(diff, 4), "diff_pct": round(pct, 2) if pct is not None else None,
                     "verdict": verdict})
    return rows


def fmt(v, digits=2, sign=False):
    if v is None:
        return "—"
    s = f"{v:+,.{digits}f}" if sign else f"{v:,.{digits}f}"
    return s


def build_md(rows, counts, pitfall_rows):
    L = []
    A = L.append
    A("# ETF 观察台附录 · 数据来源溯源与券商研报回溯核对")
    A("")
    A(f"> 规则版本：{PROV['meta']['rule_version']}｜生成时间：{PROV['meta']['recomputed_at']}｜主数据源：{PROV['meta']['primary_provider']}｜宽表数据日期：2026-12-25｜回溯复算池：{PROV['meta']['recomputed_pool']}")
    A("")
    A(f"> 核对结果：可复算项 **{len(rows)}** 条，其中 **A 一致 {counts['A 一致']}**、**B 方向一致·幅度差 {counts['B 方向一致·幅度差']}**、**C 口径冲突 {counts['C 口径冲突']}**；另有 **{len(BACK['non_reproducible'])}** 项超出观察台样本/归因能力，如实列为「D 不可复现」。")
    A("")
    A(f"> **2026-12-26 新池复算说明**：标的池由 25 只扩至 73 只后，已按三个研报历史窗口（{'、'.join(PROV['meta']['recomputed_windows'])}）重取 Wind 区间累计/每日净流入额（3 窗口 × 73 只），对全部 18 条指数归并/结构比例条目全量重算，单只条目与新池取数逐条交叉核验一致（12/12 完全吻合）；旧 25 只池数值保留在 `recomputed_old_25` 字段供审计。核对结果由旧池 A 25 / B 17 / C 1 改善为 **A 29 / B 13 / C 1**。")
    A("")
    A("本附录如实记录：① 每个数据的来源与口径；② 按研报数据日期回溯复算的结果；③ 不一致项是「数据源问题」还是「分析方法/样本口径问题」的自查与解决方案；④ 观察台框架的疏漏与改进清单。凡未能一致之处均不掩盖、不调阈值凑结论。")
    A("")

    A("## 一、数据来源与出处台账")
    A("")
    A("### 1.1 数据接口与出处")
    A("")
    A("| 来源 ID | 提供方 | 调用接口 | 数据内容 | 单位 | 已知陷阱 |")
    A("|---|---|---|---|---|---|")
    for s in PROV["sources"]:
        pit = "；".join(s.get("known_pitfalls", [])) or "—"
        A(f"| `{s['id']}` | {s['provider']} | `{s['tool']}` | {'、'.join(s['datasets'])} | {s['unit']} | {pit} |")
    A("")
    A("### 1.2 字段级溯源")
    A("")
    A("| 观察台字段 | 含义 | 来源 | 原始字段 | 计算/处理规则 | 单位 |")
    A("|---|---|---|---|---|---|")
    for f in PROV["field_map"]:
        A(f"| `{f['field']}` | {f['label']} | `{f['source']}` | {f['raw_field']} | {f['rule']} | {f['unit']} |")
    A("")
    vb = PROV.get("valuation_basis")
    if vb:
        A(f"**存量规模口径锚点**：主口径为 **{vb['primary']}**——{vb['primary_note']}；"
          f"对照口径为 **{vb['control']}**，当前 {len(LATEST['universe'])} 只主池（≥1 亿）两口径合计 ¥{vb['primary_total_yi']} 亿 vs ¥{vb['control_total_yi']} 亿，"
          f"差 {vb['gap_yi']} 亿（**{vb['gap_pct']}%**），A 股宽基池内近似等价。"
          f"{vb.get('core_layer_anchor', '')}。"
          f"**拒绝口径**：{vb['rejected']}。{vb['cross_border_caveat']}。"
          f"{vb['p1_anchor']}。")
        A("")

    A("### 1.3 已发现并防御的口径陷阱")
    A("")
    for p in PROV["api_pitfalls"]:
        A(f"**{p['id']} · {p['name']}**")
        A("")
        A(f"- 现象：{p['symptom']}")
        if "evidence" in p:
            A(f"- 实测证据：{p['evidence']}")
        A(f"- 防御规则：{p['defense']}")
        A("")
    A("> 其中 PITFALL-01 是首次按研报数据日期回溯时**新发现**的 Wind 别名双计陷阱：若未在取数阶段规避，会导致部分 ETF 区间资金量被系统性高估 2 倍；PITFALL-07 是 73 只新池复算时发现的单日措辞歧义陷阱（「X日的区间累计净流入额」在单日查询下返回非当日值）；PITFALL-08 是 R01 路径 A 发现的「单日每日净流入额返回前后 1 日」陷阱（须按日期列过滤，否则两日相加）；PITFALL-09 是跨批单位漂移；PITFALL-10 是 10 亿→1 亿扩容取数时发现的**同一响应内跨列单位混用**（元/万元/百万元/亿元，须逐列读 `columns[].unit`）。五者共同说明「与研报逐项比照」不是形式审查，而是能抓出真实数据缺陷的必要环节。")
    A("")

    A("## 二、券商研报回溯核对（按数据日期）")
    A("")
    A("### 2.1 核对总览")
    A("")
    A("| 判定 | 条数 | 定义 |")
    A("|---|---:|---|")
    A(f"| A 一致 | {counts['A 一致']} | 相对差 ≤1% 或绝对差 ≤0.05 亿元 |")
    A(f"| B 方向一致·幅度差 | {counts['B 方向一致·幅度差']} | 同号但幅度差 >1%，已归因于标的池/样本覆盖率/研报篮子定义 |")
    A(f"| C 口径冲突 | {counts['C 口径冲突']} | 跨数据商或跨指标口径的显著差异（≥10%） |")
    A(f"| D 不可复现 | {len(BACK['non_reproducible'])} | 全市场总量或资金主体归因，超出观察台样本能力 |")
    A("")
    strict_single = sum(1 for r in rows if r["scope"] == "单只" and r["verdict"] == "A 一致")
    strict_single_total = sum(1 for r in rows if r["scope"] == "单只")
    A("**核心结论**：所有**单只 ETF、同数据商（Wind）、同口径**的回溯核对全部一致（" +
      f"{strict_single}/{strict_single_total} 条 A 级）；扩容至 73 只后，**按指数归并**的 18 条中已有 11 条达 A 级（旧池 7 条），方向 100% 一致，残余幅度差集中在中信 18 只固定篮子/资金主体口径（R01）与 <10 亿产品覆盖边界。唯一显著跨源冲突来自 Choice 与 Wind 在 510050 上的 29% 差异。")
    A("")
    A("### 2.1.1 新池复算前后对照（B → A 升级与残余差异）")
    A("")
    A("| 编号 | 研报值 | 旧25池复算 | 旧相对差 | 新73池复算 | 新相对差 | 变化 |")
    A("|---|---:|---:|---:|---:|---:|---|")
    for r in rows:
        old = r.get("recomputed_old_25")
        if old is None or abs(old - r["recomputed"]) < 1e-9:
            continue
        pub = float(r["published"])
        op = (old - pub) / abs(pub) * 100 if abs(pub) > 1e-9 else None
        npct = r["diff_pct"]
        upgraded = (op is not None and abs(op) > 1.0) and (npct is not None and abs(npct) <= 1.0)
        tag = "**B → A 一致**" if upgraded else ("幅度收敛" if npct is not None and op is not None and abs(npct) < abs(op) else "幅度扩大")
        A(f"| {r['id']} {r['metric']} | {fmt(pub)} | {fmt(old, 4)} | {fmt(op, 1, True)}% | {fmt(r['recomputed'], 4)} | {fmt(npct, 1, True)}% | {tag} |")
    A("")
    A("> 上表 6 条由 B 升级为 A（T13/T14/T15/T27/T28/T29），其中 T15 沪深300 由 +2.5% 收敛至 +0.1%，T28 沪深300 由 −8.8% 收敛至 +0.8%，T29 科创50 由 −19.5% 收敛至 ±0.0%，T32 中证A500 由 +51.2% 收敛至 +1.4%；说明此前 B 类偏差的主因确为样本池覆盖率而非计算错误。")
    A("")

    A("### 2.2 逐条回溯明细（按研报与数据日期分组）")
    A("")
    by_rep = defaultdict(list)
    for r in rows:
        by_rep[r["report_id"]].append(r)
    for rid in sorted(by_rep):
        rep = REPORTS[rid]
        A(f"#### {rid} · {rep['org']}《{rep['title']}》")
        A("")
        A(f"- 发布：{rep['published']}｜数据日期：{rep['data_date']}｜口径：{rep['scope']}")
        A(f"- 出处：[原文链接]({rep['url']})")
        A("")
        A("| 编号 | 数据日期 | 指标 | 研报值 | Wind回溯(73池) | 旧池(25只) | 差额 | 相对差 | 判定 |")
        A("|---|---|---|---:|---:|---:|---:|---:|---|")
        for r in by_rep[rid]:
            old = r.get("recomputed_old_25")
            A(f"| {r['id']} | {r['data_date']} | {r['metric']} | {fmt(r['published'])} | {fmt(r['recomputed'], 4)} | "
              f"{fmt(old, 4) if old is not None else '—'} | {fmt(r['diff'], 4, True)} | {fmt(r['diff_pct'], 2, True)}% | {r['verdict']} |")
        A("")
        diag = [r for r in by_rep[rid] if r["verdict"] != "A 一致"]
        if diag:
            A("**不一致项自查与解决方案**：")
            A("")
            for r in diag:
                A(f"- **{r['id']} {r['metric']}**：{r['cause'] or '样本覆盖率差异'} → {r['solution'] or '标注口径差，不改主口径'}")
            A("")

    A("### 2.3 定性结论核对")
    A("")
    A("| 编号 | 研报 | 数据日期 | 原结论 | 观察台复现 | 判定 |")
    A("|---|---|---|---|---|---|")
    for q in BACK["qualitative_checks"]:
        A(f"| {q['id']} | {REPORTS[q['report_id']]['org']} | {q['data_date']} | {q['published']} | {q['recomputed']} | {q['verdict']} |")
    A("")

    bk = BASKET
    rec = bk["reconciliation_1014_1215"]
    st = bk["reconciliation_stages"]
    A("### 2.3.1 R01 路径 A：候选 18 只篮子复算（2026-12-26）")
    A("")
    A(f"> 清单状态：**{bk['meta']['status']}**（`data/r01_basket.json`，`confirmed={str(bk['meta']['confirmed']).lower()}`）。" +
      "中信 R01 的 7 个公开转载均未披露 18 只名称/代码，故按 73 池流通市值头部推定（沪深300 4 + 上证50 2 + 中证500 3 + 中证1000 3 + 创业板 3 + 科创50 3 = 18 只）；**不得冒称研报原文清单**。")
    A("")
    A("| 阶段/窗口 | 候选18只复算(亿) | 研报值(亿) | 差额 | 相对差 |")
    A("|---|---:|---:|---:|---:|")
    for x in st["stages"]:
        A(f"| {x['stage']} 日均（{x['trading_days']} 交易日） | {fmt(x['daily_avg_yi'],2)} | {fmt(x['published_daily_avg_yi'],1)} | " +
          f"{fmt(x['daily_avg_yi']-x['published_daily_avg_yi'],2,True)} | {fmt(x['diff_pct'],2,True)}% |")
    d1120 = st["single_day_1120"]
    A(f"| 11/20 单日最大增持 | {fmt(d1120['total_yi'],3)} | {fmt(d1120['published_yi'],1)} | " +
      f"{fmt(d1120['diff_yi'],3,True)} | {fmt(d1120['diff_pct'],2,True)}% |")
    A(f"| 10/14–12/15 候选18只合计 | {fmt(rec['candidate18_total_yi'],4)} | {fmt(rec['published_basket18_total_yi'],1)} | " +
      f"{fmt(rec['candidate18_vs_7485_diff_yi'],4,True)} | {fmt(rec['candidate18_vs_7485_diff_pct'],2,True)}% |")
    A("")
    A(f"- **分段自洽**：{st['consistency_with_full_window']}；11/20 单日按日期列过滤后（PITFALL-08）落在 A 级容差内，证明「934 亿」单日极值口径与 Wind 净流入额一致。")
    A(f"- **数学不可达边界**：{rec['mathematical_bound']}")
    A(f"- **R01 内部口径差**：{rec['internal_consistency']}")
    q3 = st["q03_s4_structure"]
    A(f"- **Q03 近似复现**：S4（11/27–12/15）候选 18 只口径下中小成长占比 **{fmt(q3['small_mid_growth_share_pct'],2)}%**（研报 74%）、科创50 占比 **{fmt(q3['star50_share_pct'],2)}%**（研报 25%），方向一致；因篮子为推定，仍待 P1-2 在 73 只池上独立复核。")
    A("")

    A("### 2.4 API 别名双计陷阱的专项验证")
    A("")
    A("| 编号 | 标的与区间 | 双请求区间累计（错误值） | 单独请求区间累计 | 逐日求和 | 权威报道值 | 结论 |")
    A("|---|---|---:|---:|---:|---:|---|")
    for p in pitfall_rows:
        A(f"| {p['id']} | {p['metric']} | {fmt(p['recomputed'],4)} | {fmt(p['control_single'],4)} | "
          f"{fmt(p['control_sum'],4)} | {fmt(p['published'],2)} | {p['cause']} |")
    A("")

    A("## 三、不一致项归因：数据源还是分析方法？")
    A("")
    A("按「多份研报比对」逐类自查，结论分为四类：")
    A("")
    A("1. **数据源本身正确，查询方式有误（已修复）**：PITFALL-01。Wind 在同一请求同时返回每日与区间累计字段时，对含 `.OF` 别名的 ETF 会双计。对照中国证券报（Wind）、东吴证券（Wind）、观点网（Wind）、国际金融报（Wind）四家独立转载，逐日求和与单独区间查询全部吻合 → 证明**不是数据源错，是取数方式错**。解决方案已固化进每日取数规则与 `PITFALL-01` 防御条款。")
    A("2. **数据源正确，样本池/覆盖率不同（已扩容并完成全量复算）**：中信证券 18 只主要宽基 ETF、银河证券全市场股票 ETF 按跟踪指数汇总、东吴证券主要宽基，均大于观察台当时的 25 只样本（每指数前 2–3 只）。**2026-12-26 已执行扩容**：以「最新流通市值 ≥10 亿元、纯被动、锁定 9 个宽基指数」为统一规则，标的池从 25 只扩至 73 只（中证 A500 3→18 只、沪深300 3→16 只），剔除 1 只低于阈值的 562660.SH，5 只增强策略 ETF 单列排除；随后按研报三个历史窗口重取 Wind 全池数据并全量重算，核对结果由 A 25 / B 17 / C 1 改善为 **A 29 / B 13 / C 1**，6 条 B 类升级为 A（详见 2.1.1）。残余 B 类集中在中信 18 只固定篮子/资金主体口径（R01）与流通市值 <10 亿产品边界。")
    A("3. **研报自身口径边界（不强行调和）**：东吴证券「沪深300 主要宽基 149.0 亿」略低于其单只 510300 的 151.2 亿，旧池 3 只复算为 152.76 亿（+2.5%），新池 16 只复算为 149.18 亿（+0.1%），说明其指数篮子接近全市场 ≥10 亿产品的合计，而单只榜单与指数篮子存在轻微口径/时点差；中信证券「稳市资金净买入」含资金主体识别，观察台只观测全市场净流入，无法也不应复现。")
    A("4. **跨数据商口径冲突（标记待核查）**：上海证券报引 Choice 测算 510050 在 12/22–12/24 净流入 47.91 亿，Wind 逐日与区间自洽为 34.0156 亿（−29.0%），而同文 510310/510300 与 Wind 差仅 0.59%/2.12%。同期 Wind 系四家报道高度一致 → 判定为 **Choice 与 Wind 在该标的上的口径冲突**（净申购额 vs 净流入额、或申赎确认时点差），列为待核查项，不纳入核心结论。")
    A("")
    A("### 3.1 不可复现项与证据边界")
    A("")
    A("| 研报 | 数据日期 | 不可复现指标 | 原因 |")
    A("|---|---|---|---|")
    for n in BACK["non_reproducible"]:
        A(f"| {REPORTS[n['report_id']]['org']} | {n['data_date']} | {n['metric']} | {n['reason']} |")
    A("")
    A("## 四、观察台框架的疏漏与改进清单")
    A("")
    A("| 优先级 | 疏漏 | 依据 | 改进动作 | 状态 |")
    A("|---|---|---|---|---|")
    A("| P0 | 区间资金取数存在别名双计风险 | PITFALL-01 实测 2× | 固化「仅单独请求区间累计 + 逐日求和抽检」 | 已固化并同步每日 08:55 / 09:05 任务 |")
    A("| P0 | 中证A500 等管理人分散指数样本覆盖率不足（49%–75%） | T16 / T32 | 按「流通市值 ≥10 亿、纯被动、9 指数」扩容标的池 | 已完成（2026-12-26：25→73 只，A500 3→18 只） |")
    A("| P0 | 扩容后按研报历史窗口全量回溯复算、复核单只口径一致性 | 旧池 B 类 17 条 | 3 窗口 × 73 只重取 Wind 并全量重算，旧值保留供审计 | 已完成（2026-12-26：A 25→29、B 17→13，发现 PITFALL-07） |")
    rs = MR.get("meta", {}).get("repro_summary", {}) if MR else {}
    a_n, b_n, d_n = rs.get("A_consistent", 0), rs.get("B_magnitude_gap", 0), rs.get("D_out_of_scope", 0)
    A(f"| P1 | 缺少「全市场宽基ETF」总量对照列 | R04/R09 不可复现项 | 新增全市场总量参照（标注数据商与口径），与样本归并并行展示 | **已完成（2026-12-26：152 只参照，存量 ¥16,664.04 亿，主池覆盖 98.60%，{rs.get('total_anchors', 0)} 项锚点 {a_n}A/{b_n}B/{d_n}D）** |")
    A("| P1 | 缺少政策节点分阶段窗口（如 11/27 国常会后） | Q03 近似复现 | 新增事件切片窗口统计，复现中信四阶段节奏 | **已完成（2026-12-26：S1–S4 73 池全量复算，Q03 6 指数口径 76.31% / 25.99% vs 74% / 25%）** |")
    A("| P1 | R01「稳市资金」主体归因与固定 18 只篮子 | T18–T24 / Q02 / D-R01 | 路径 A：公开转载无 18 只明细，按流通市值头部推定候选 18 只并复算；路径 B 主体代理另列 | 路径 A 已完成（候选篮子落盘 `data/r01_basket.json`，11/20 单日 928.882 vs 934 亿 A 级；确认版清单待取得研报附表，D 类仍保留） |")
    A("| P1 | 「净流入额」「净申购额」「规模变化」混用未单列 | T36 / T43 | 字段级溯源中强制标注指标名与数据商 | 已写入 provenance.json |")
    A("| P2 | 无跨数据商自动告警 | T43 | 每周复盘对 >10% 跨源差异自动列入待核查清单 | 已写入周度复盘模板 |")
    A("")
    if MR and EV:
        A("### 4.1 P1 完成对照（全市场总量参照与政策节点窗口）")
        A("")
        st = MR["stock_reference"]
        cur_mv = sum(r["float_mv"] for r in LATEST["universe"]) / 1e8
        lt1_mv = st["all152"] - cur_mv
        A(f"**全市场参照（P1-1）**：定义＝9 个 A 股宽基指数、被动指数型、不含增强与跨境、不限规模，共 152 只＝{len(LATEST['universe'])} 只 ≥1 亿当前主池 + 28 只 <1 亿差集；"
          f"存量口径 `{st['metric_name']}`（{st['data_date']}）当前主池 ¥{cur_mv:,.2f} 亿 + 差集 ¥{lt1_mv:,.2f} 亿 = ¥{st['all152']:,.2f} 亿，主池覆盖率 **{cur_mv/st['all152']*100:.2f}%**，"
          f"差集最大流通市值 0.9744 亿；"
          f"P1-1 历史锚点沿用 ≥10 亿核心层 73 只 ¥{st['pool73']:,.2f} 亿 + 79 只差集 ¥{st['diff79']:,.2f} 亿（覆盖率 {st['pool73_coverage_pct']}%），两口径并行展示、不混入主表，每行标注数据商/指标名/分类口径/数据截止日。")
        A("")
        A("| 编号 | 报告 · 数据商 | 指标名 | 分类口径 | 数据日期 | 研报值(亿) | 参照复算(亿) | 相对差 | 判定 | 分子/分母与归因 |")
        A("|---|---|---|---|---|---:|---:|---:|---|---|")
        for a in MR["anchors"]:
            A(f"| {a['id']} | {a['report']} · {a['org'].split('（')[0]} | {a['metric_name']} | {a['scope']} | {a['data_date']} | "
              f"{a['published']:,.2f} | {a['value']:,.2f} | {a['diff_pct']:+.2f}% | {a['verdict']} | {a['note']} |")
        A("")
        A(f"> {MR['meta']['repro_summary']['criterion_note']} {MR['meta']['cross_source_alert']}")
        ff = MR.get("framework_findings", {})
        if ff:
            t = ff["turnover_2026_12_22"]
            f7 = ff["flow_2026_07_01_to_12_22"]
            f12 = ff["flow_2026_12_07"]
            bi = ff["flow_2026_12_24_by_index"]
            A("")
            A("**框架补强（验收 3A → 6A，2026-12-26 13:05）**：" + ff["finding"] + "。")
            A("")
            A("| 复核维度 | 区间/日期 | 研报值(亿) | 参照复算(亿) | 相对差 | 结论 |")
            A("|---|---|---:|---:|---:|---|")
            A(f"| R09 六只头部宽基成交额合计 | 2026-12-22 | {t['top6_published_yi']:,.2f} | {t['top6_calc_yi']:,.4f} | {t['top6_diff_pct']:+.4f}% | A 一致（单只误差均 ≤0.004%） |")
            A(f"| 9 指数 152 只成交额合计 | 2026-12-22 | {t['published_yi']:,.2f} | {t['pool152_yi']:,.4f} | {(t['pool152_yi']/t['published_yi']-1)*100:+.2f}% | B 分类边界差 |")
            A(f"| 扩展 84 只其他宽基至 236 只成交额 | 2026-12-22 | {t['published_yi']:,.2f} | {t['all236_yi']:,.4f} | {t['all236_diff_pct']:+.2f}% | B 分类边界仍未完全覆盖 |")
            A(f"| R06 科创50 按指数净流入（17 只） | 2026-12-24 | {bi['star50']['published_yi']:,.2f} | {bi['star50']['calc_yi']:,.4f} | {bi['star50']['diff_pct']:+.2f}% | A 一致 |")
            A(f"| R06 沪深300 按指数净流入（25 只） | 2026-12-24 | {bi['csi300']['published_yi']:,.2f} | {bi['csi300']['calc_yi']:,.4f} | {bi['csi300']['diff_pct']:+.2f}% | A 一致 |")
            A(f"| R06 中证1000 按指数净流入（7 只） | 2026-12-24 | {bi['csi1000']['published_yi']:,.2f} | {bi['csi1000']['calc_yi']:,.4f} | {bi['csi1000']['diff_pct']:+.2f}% | B 略超 A 阈值 |")
            A(f"| R09 7 月以来净流入（73 池 + 84 其他宽基 = 157 只） | 2026-07-01~12-22 | {f7['published_yi']:,.2f}（约） | {f7['sum157_yi']:,.4f} | {f7['sum157_diff_pct']:+.2f}% | B 分类边界差 |")
            A(f"| R05 银河宽基型（152 只 + 84 其他宽基 = 236 只） | 2026-12-07 | {f12['published_yi']:,.2f} | {f12['sum236_yi']:,.4f} | {f12['sum236_diff_pct']:+.2f}% | B 收敛但未达 A |")
            A("")
            A("> 新增 **PITFALL-09**：Wind MCP 同一指标跨批 unit 在「亿元/百万元/元」间漂移，必须逐批读取 `columns[].unit` 换算；已以 510300 12/22 成交额与 `get_fund_kline` 交叉验证。所有 B/D 级差额均如实保留，未调整 ≤1% 判定阈值、未反推起点或分类凑数。")
        A("")
        A("**政策节点事件窗口（P1-2）**：配置见 `data/event_windows.json`（新增政策节点只需追加一行，不改取数与渲染代码）；"
          f"{EV['meta']['consistency']}。")
        A("")
        A("| 阶段 | 区间 | 交易日 | 73 池日均(亿) | 18 候选日均(亿) | 中信研报(亿) | 73 池中小成长% | 科创50% | 扩散度 |")
        A("|---|---|---:|---:|---:|---:|---:|---:|---|")
        for s in EV["stages"]:
            A(f"| {s['stage']} · {s['label']} | {s['range']} | {s['trading_days']} | {s['daily_avg_yi']:.2f} | "
              f"{s['candidate18_daily_avg_yi']:.2f} | {s['published_daily_avg_yi']} | {s['small_mid_growth_share_pct']:.2f} | "
              f"{s['star50_share_pct']:.2f} | {s['style_diffusion_index']} / {s['style_diffusion_bucket']} |")
        A("")
        q = EV["q03"]
        s73, c18 = q["pool73_six_index"], q["candidate18_six_index"]
        A(f"**Q03 口径归因**：{q['source']}；73 池 6 指数口径中小成长 **{s73['small_mid_growth_share_pct']}%**"
          f"（分子 ¥{s73['numerator_yi']:.2f} 亿 / 分母 ¥{s73['denominator_yi']:.2f} 亿）、科创50 **{s73['star50_share_pct']}%**；"
          f"18 候选 {c18['small_mid_growth_share_pct']}% / {c18['star50_share_pct']}%；{q['verdict']}。")
        A("")
        A("**脚本化刷新（B4）**：`python3 refresh_references.py --plan` 生成 Wind 串行取数分批清单（每批≤10只、含问句与防御规则）→ 按清单逐批取数归一化落盘 `data/raw_refs/*.json` → `python3 refresh_references.py --apply --write` 确定性复算锚点、事件窗口与 Q03（缺底稿项标 RAW_MISSING、保留现值，不猜数）→ 重跑 `provenance_check.py` / `weekly_review.py` / `render.py`。")
        A("")
        wl = MR.get("watchlist", [])
        if wl:
            A("### 4.2 待核查与到期提醒（B5）")
            A("")
            A("| ID | 类型 | 关联 | 状态/到期 | 差异或边界 | 下一步 |")
            A("|---|---|---|---|---|---|")
            due_map = {"DUE": "已到期", "DUE_SOON": "即将到期", "TRACKING": "跟踪中"}
            for it in wl:
                A(f"| {it['id']} | {it['kind']} | {it['ref']} | {it['status']} / {due_map.get(it['due_state'], '-')}（{it['review_after']}） | "
                  f"{it['published_vs_wind']} | {it['next_action']} |")
            A("")

    A("## 五、每周复盘机制")
    A("")
    A("- **频率**：每周六 09:00（自动化任务「ETF 观察台 · 每周券商/媒体研报复现复盘」）。")
    A("- **流程**：搜索近 7 日券商研报 / 基金公司研报 / 主流财经媒体 / 高关注度公众号 → 按「机构、发布日期、数据日期、口径、可核对数值」登记 → 用 Wind 回溯到同一数据日期复算 → 对比观察台框架 → 记录疏漏与改进项 → 追加到 `weekly/YYYY-Www.md` 与 `data/weekly_index.json`。")
    A("- **首次执行**：`weekly/2026-W52.md`（覆盖 2026-12-18 至 12-26 共 11 份材料、43 条可复算项）；**2026-12-26 新池复算复核**：`weekly/2026-W52.md` 追加复算章节，按 73 只池重做研报结论复现与数据源/分析框架复核。")
    A("- **纪律**：不复述研报结论当作自己的发现；不能复现者如实标「不可复现」并说明原因；不因单次不一致调整观察台阈值。")
    A("")
    A("<footer>ETF 观察台附录 · 所有数据来源可追溯；不构成投资建议。</footer>")
    return "\n".join(L) + "\n"


def main():
    rows = compute()
    counts = Counter(r["verdict"] for r in rows)
    pitfall_rows = BACK["pitfall_checks"]
    out = {
        "meta": {**PROV["meta"], "items": len(rows), "counts": dict(counts),
                 "non_reproducible": len(BACK["non_reproducible"])},
        "rows": rows,
        "qualitative_checks": BACK["qualitative_checks"],
        "non_reproducible": BACK["non_reproducible"],
        "pitfall_checks": pitfall_rows,
    }
    (BASE / "data" / "provenance_check.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    (BASE / "appendix_provenance.md").write_text(build_md(rows, counts, pitfall_rows), encoding="utf-8")
    print("provenance_check:", dict(counts), "non_reproducible:", len(BACK["non_reproducible"]))


if __name__ == "__main__":
    main()
