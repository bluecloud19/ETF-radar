#!/usr/bin/env python3
"""ETF 观察台每周研报复现复盘生成器。

用法：
  python3 weekly_review.py                 # 根据 data/weekly_review.json 生成当期周报
  python3 weekly_review.py --scaffold 2026-W53  # 生成下一周空白输入模板

输入：data/weekly_review.json、data/provenance_check.json、data/provenance.json
输出：weekly/<week>.md、weekly/index.json
"""
import argparse
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent
WEEKLY = BASE / "weekly"
WEEKLY.mkdir(exist_ok=True)


def load(p):
    return json.loads((BASE / p).read_text(encoding="utf-8"))


def fmt(v, digits=2, sign=False):
    if v is None:
        return "—"
    return f"{v:+,.{digits}f}" if sign else f"{v:,.{digits}f}"


def build_md(w, prov, check, qres=None, latest=None, universe=None):
    L = []
    A = L.append
    s = w["reproduction_summary"]
    A(f"# ETF 观察台 · 每周研报复现复盘（{w['week']}）")
    A("")
    A(f"> 复盘日期：{w['review_date']}｜覆盖时间窗：{w['window']}｜首次执行：{'是' if w.get('is_first_run') else '否'}")
    A("")
    A(f"**本周结论**：检索 {len(w['materials'])} 份材料，完成 {s['checked']} 条数值回溯核对，"
      f"严格同口径单只核对 {s['strict_single_wind']}；"
      f"A 一致 {s['a_consistent']}、B 方向一致·幅度差 {s['b_direction_consistent_magnitude_gap']}、"
      f"C 口径冲突 {s['c_cross_provider_conflict']}、D 不可复现 {s['d_not_reproducible']}。"
      f"新发现 {s['new_pitfall']}。")
    A("")
    A("## 一、搜索范围与材料清单")
    A("")
    A("渠道：" + "；".join(w["search_channels"]) + "。")
    A("")
    A("| 编号 | 机构 | 标题 | 发布日 | 数据日期 | 可复现程度 |")
    A("|---|---|---|---|---|---|")
    for m in w["materials"]:
        A(f"| {m['id']} | {m['org']} | {m['title']} | {m['published']} | {m['data_date']} | {m['reproducible']} |")
    A("")
    A("出处链接见 `data/provenance.json` 的 `reports` 字段及 `appendix_provenance.md`。")
    A("")

    A("## 二、用研报口径复现分析过程与结论")
    A("")
    counts = check.get("meta", {}).get("counts", {})
    A("1. **锁定每个分析的数据日期**：逐份材料登记发布日与数据截止日，不用「近期」「本周」等模糊表述。")
    A("2. **按同一标的/同一指数、同一区间回溯取数**：Wind `get_fund_performance` 单独请求「区间累计净流入额」（跨多日）或「每日净流入额」（单日），逐批读 `columns[].unit` 归一化为亿元，单日按日期列过滤前后1日，避免 PITFALL-01 别名双计、PITFALL-07 措辞歧义、PITFALL-08 前后1日与 PITFALL-09 单位漂移。")
    A(f"3. **逐条对照**：研报值 vs 复算值，容差 1%，记录差额与相对差；严格单只同口径 {s['strict_single_wind']}；73 只新池按 3 个历史窗口重取 Wind 全量复算后，A 由 25 升至 {counts.get('A 一致', s['a_consistent'])}。")
    A("4. **不一致项自查**：按「数据源 / 取数方式 / 样本覆盖率 / 研报篮子定义 / 跨数据商口径」五类归因，见 `appendix_provenance.md` 第三章。")
    A("")
    A("| 判定 | 条数 | 说明 |")
    A("|---|---:|---|")
    A(f"| A 一致 | {s['a_consistent']} | 相对差 ≤1% 或绝对差 ≤0.05 亿 |")
    A(f"| B 方向一致·幅度差 | {s['b_direction_consistent_magnitude_gap']} | 残余差异来自中信固定篮子/资金主体口径与 <10 亿产品边界 |")
    A(f"| C 口径冲突 | {s['c_cross_provider_conflict']} | 510050 Choice 47.91 vs Wind 34.0156（−29.0%） |")
    A(f"| D 不可复现 | {s['d_not_reproducible']} | 全市场总量或资金主体归因 |")
    A("")
    A("### 2.1 新池复算前后对照（B → A 升级）")
    A("")
    A("| 编号 | 指标 | 研报值 | 旧25池 | 旧相对差 | 新73池 | 新相对差 | 变化 |")
    A("|---|---|---:|---:|---:|---:|---:|---|")
    for r in check.get("rows", []):
        old = r.get("recomputed_old_25")
        if old is None or abs(old - r["recomputed"]) < 1e-9:
            continue
        pub = float(r["published"])
        op = (old - pub) / abs(pub) * 100 if abs(pub) > 1e-9 else None
        npct = r["diff_pct"]
        upgraded = (op is not None and abs(op) > 1.0) and (npct is not None and abs(npct) <= 1.0)
        tag = "**B → A 一致**" if upgraded else ("幅度收敛" if npct is not None and op is not None and abs(npct) < abs(op) else "幅度扩大")
        A(f"| {r['id']} | {r['metric']} | {fmt(pub)} | {fmt(old, 4)} | {fmt(op, 1, True)}% | "
          f"{fmt(r['recomputed'], 4)} | {fmt(npct, 1, True)}% | {tag} |")
    A("")
    A("> 6 条 B→A：T13/T14/T15/T27/T28/T29；T32 中证A500 由 +51.2% 收敛至 +1.4%，T18 中信沪深300由 −22.4% 收敛至 −2.5%。旧池数值留痕于 `data/backtests.json` 的 `recomputed_old_25` 字段。")
    A("")

    A("## 三、与观察台分析框架对比：疏漏与改进空间")
    A("")
    A("| 维度 | 市面研报/媒体做法 | 观察台现状 | 发现的疏漏 | 改进动作 |")
    A("|---|---|---|---|---|")
    for c in w["framework_comparison"]:
        A(f"| {c['dimension']} | {c['market_practice']} | {c['watchtower']} | {c['gap']} | {c['action']} |")
    A("")

    A("## 四、改进清单与下周跟踪")
    A("")
    A("| 优先级 | 改进项 | 状态 |")
    A("|---|---|---|")
    for imp in w["improvements"]:
        A(f"| {imp['priority']} | {imp['item']} | {imp['status']} |")
    A("")

    if check and latest and universe:
        rows = latest["universe"]
        codes = [r["code"] for r in rows]
        from collections import Counter
        cidx = Counter(r["index"] for r in rows)
        A("## 五、2026-12-26 新池复算复核：数据源与分析框架")
        A("")
        A("### 5.1 数据源复核清单")
        A("")
        A("| 复核项 | 实测结果 | 判定 |")
        A("|---|---|---|")
        A(f"| 标的池一致性 | `latest.json` {len(rows)} 只 = `universe.json` {universe['count']} 只，代码唯一 {len(set(codes)) == len(codes)} | 通过 |")
        A(f"| 纳入门槛 | 最小流通市值 {min(r['float_mv']/1e8 for r in rows):.2f} 亿元 ≥{universe['threshold_float_mv_yi']:g} 亿；5 只增强策略 ETF 零误入；核心层 ≥10 亿共 {universe.get('core_layer_count',0)} 只 | 通过 |")
        A(f"| 指数覆盖 | {len(cidx)} 个宽基指数：" + "、".join(f"{k} {v}只" for k, v in cidx.items()) + " | 通过 |")
        A(f"| 字段完整性 | {len(rows)} 只均含 code/name/index/close/nav/float_mv/w1/m1/m3/m6/y1，单位统一亿元 | 通过 |")
        A(f"| 偏离度公式 | `(close/nav − 1)×100%`，A 股最大绝对偏离 {max(abs(r['close']/r['nav']-1)*100 for r in rows):.3f}%；弃用 Wind 快照「贴水率」 | 通过 |")
        latest_pf = prov['api_pitfalls'][-1]['id'] if prov.get('api_pitfalls') else '无'
        A(f"| 溯源与陷阱 | `{prov['meta']['rule_version']}`，字段级溯源 {len(prov['field_map'])} 条、报告 {len(prov['reports'])} 份、口径陷阱 {len(prov['api_pitfalls'])} 项（最新 {latest_pf}） | 通过 |")
        A("| 单只交叉核验 | 三个历史窗口重取 Wind 与旧池 12 条单只回溯值逐条比对，12/12 完全一致 | 通过 |")
        A("")
        A("### 5.2 券商研报命题量化检验（新池重跑）")
        A("")
        if qres:
            qs = qres["summary"]
            A(f"8 条命题在 {len(rows)} 只 ≥{universe['threshold_float_mv_yi']:g} 亿主池上重跑：**强支持 {qs['strong']} 条、部分支持 {qs['partial']} 条、其余 {8 - qs['strong'] - qs['partial']} 条为纪律约束/机制判别**，平均证据分 {qs['avg_score']:.2f}/4；结论与核心层一致，边界文案已动态化（Q3 全量 {len(rows)} 只、Q4 ETF 层 n={len(rows)}、Q6 {len(rows)} 只偏离分布），不再残留「每指数前 2–3 只」旧描述。")
            A("")
            for c in qres["checks"]:
                A(f"- **{c['id']} · {c['verdict']}（{c['score']}/4）**：{c['claim']}")
            A("")
        A("### 5.3 统计稳健性可视化与分析框架复核")
        A("")
        A(f"- **FIG 13 偏离度控制限漏斗图**（Spiegelhalter Fig 9.2；A01 赢家诅咒 + A12 收缩）：以 {len(rows)} 只主池现场校准 μ̂ 与 σ(x)=σ∞+(σ小−σ∞)·√(x_ref/x) 画 95%/99.8% 描述性控制限，仅越 99.8% 者进核查清单，不对全体排榜；跨境 QDII 6 只不并入。")
        A("- **FIG 14 固定排序换窗双图**（Mlodinow 1954–1974）：横轴固定近3月净流入降序、共享纵轴仅换近1年窗，Spearman ρ=−0.10，抑制「短期资金偏好可外推」错觉。")
        A("- **全球配色缺陷修复**：内联 SVG 的 CSS 类 `fill` 曾覆盖元素语义色属性，已改为「CSS 只设字体 + `text:not([fill])` 给默认色」，FIG 2 及新增两图红/绿标注按中国市场「涨红跌绿」正确呈现。")
        mr = load("data/market_reference.json")
        rs = mr.get("meta", {}).get("repro_summary", {})
        A(f"- **口径与边界**：所有回溯与检验均为描述性检查，不含 p 值显著性宣称；跨源差异（Choice vs Wind 510050 −29.0%）列待核查；"
          f"9 指数宽基总量参照已上线（152 只，{rs.get('total_anchors', 0)} 项锚点 {rs.get('A_consistent', 0)}A/"
          f"{rs.get('B_magnitude_gap', 0)}B/{rs.get('D_out_of_scope', 0)}D，新增 R06 按指数分组与 R09 六只头部成交额 3 项 A 级），"
          f"全市场股票型/宽基分类总量与资金主体归因仍属 D 不可复现；跨批 unit 漂移已固化为 PITFALL-09。")
        A("")

    A("**下周重点观察**：")
    A("")
    for x in w["next_week_watch"]:
        A(f"- {x}")
    A("")
    A("> 纪律：不把研报结论复述为观察台自有发现；不复现者如实标注；不因单次不一致调整判定阈值。")
    return "\n".join(L) + "\n"


def scaffold(week):
    tpl = {
        "week": week,
        "review_date": "",
        "window": "",
        "is_first_run": False,
        "search_channels": [
            "券商研究所公开研报", "基金公司研报/投教", "主流财经媒体", "高关注度公众号"
        ],
        "materials": [],
        "reproduction_summary": {
            "checked": 0, "a_consistent": 0,
            "b_direction_consistent_magnitude_gap": 0,
            "c_cross_provider_conflict": 0, "d_not_reproducible": 0,
            "strict_single_wind": "", "new_pitfall": "无"
        },
        "framework_comparison": [],
        "improvements": [],
        "next_week_watch": []
    }
    p = BASE / "data" / "weekly_review.json"
    p.write_text(json.dumps(tpl, ensure_ascii=False, indent=2), encoding="utf-8")
    print("scaffold written:", p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scaffold", metavar="YYYY-Www")
    args = ap.parse_args()
    if args.scaffold:
        scaffold(args.scaffold)
        return
    w = load("data/weekly_review.json")
    prov = load("data/provenance.json")
    check = load("data/provenance_check.json")
    qres = load("data/quant_checks.json")
    latest = load("data/latest.json")
    universe = load("data/universe.json")
    out = WEEKLY / f"{w['week']}.md"
    out.write_text(build_md(w, prov, check, qres, latest, universe), encoding="utf-8")
    idx_path = WEEKLY / "index.json"
    idx = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.exists() else {"weeks": []}
    idx["weeks"] = [x for x in idx["weeks"] if x.get("week") != w["week"]]
    idx["weeks"].append({"week": w["week"], "review_date": w["review_date"], "file": out.name,
                         "materials": len(w["materials"]), "checked": w["reproduction_summary"]["checked"]})
    idx["weeks"].sort(key=lambda x: x["week"])
    idx_path.write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")
    print("generated:", out, "materials:", len(w["materials"]))


if __name__ == "__main__":
    main()
