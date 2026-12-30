# /workspace 项目总索引与文档地图

> 这是两个项目的**唯一顶层入口**。找"权威在哪、什么是什么"只看这里。
> 治理原则（SSOT，2026-12-27 确立）：**进度真相 = 任务清单（TaskList）**；**决策真相 = `/workspace/DECISIONS.md`**；**操作硬规则 = `/workspace/AGENT.md`**；**内容结论 = 各项目唯一主手册**。其余文档是可重建派生物，不承载实时状态。

## 一、权威载体三件套

| 事实类型 | 唯一权威位置 | 说明 |
|---|---|---|
| 当前进度 / 待办 | **任务清单（TaskList）** | 三层：ETF 观察台 / Statistical Thinking / 跨项目治理 |
| 关键决策 / 更正 | **`/workspace/DECISIONS.md`** | 跨项目 ADR 决策日志（D-001～D-028；D-027 裁决 Wind 无账号长期阻塞与 17 项 PITFALL 合并，D-028 裁决米筐 `ricequant_daily_primary_v1` 升为当前实际执行主源、18 项 PITFALL 合并、天勤暂定备选） |
| 跨会话续接契约 | `HANDOFF.json`、`ENVIRONMENT.json`、`ARTIFACTS.json`、`requirements.lock` | 五层契约（D-024）：进度/环境/产物哈希/依赖锁；开工先跑 `scripts/preflight.py` |
| 账号级运行态真相 | 资料库《ETF观察台_运行态_最新.md》（`pRLuADbxt9NuROYwKNVzLF`） | D-025 设计 / D-026 实证：自动回写未生效，当前由路径 A 人工回写兜底；`resultPaths` 仅元数据线索，会话级 `NOT_RUN` 不代表账号级未运行；12-29 主报 PARTIAL + 复检 STILL_INCOMPLETE，两 runtime 工作区分叉 |
| 操作硬规则 | **`/workspace/AGENT.md`** | 跨项目纪律（SSOT / 一致性扫描 / 术语 / 新会话环境核验，七条） |
| ETF 内容结论 | `etf-watch/`（数据 + 附录 + 量化检验） | 见下表 |
| Statistical Thinking 内容结论 | `statistical-thinking/library-suite-playbook.md` | 唯一主手册 |

## 二、ETF 观察台（`/workspace/etf-watch/`）

| 角色 | 文件 | 说明 |
|---|---|---|
| **权威内容** | `data/*.json` | 数据真相（universe/latest/provenance/backtests/market_reference 等） |
| | `quant_checks.md` | 8 条券商命题量化检验结论（由 `quant_checks.py` 从 `data/*.json` 生成，真相源为 json） |
| | `data/accessibility_audit.json` | 检查 23–24 / 21.15 无障碍自动化审计（由 `render.py` 生成：逐图 title/desc、WCAG 对比度、色觉缺陷模拟） |
| | `appendix_provenance.md` | 字段级溯源附录（由 `provenance_check.py` 从 `data/*.json` 生成，真相源为 json） |
| | `未解决问题总账.md` | 边界分析（A/B/C/D）+ 状态快照 |
| | `标的池门槛调整说明.md` | 决策说明（详见 DECISIONS.md D-004） |
| **任务单（快照）** | `P1_待执行清单.md`、`R01_稳市资金主体归因_独立任务单.md` | 状态已收归任务清单，仅作追溯 |
| **派生物（可重建）** | `index.html`、`daily_report.md`、`weekly/*.md` | 由脚本重跑生成 |
| | `FIG2_双柱图预览.png`、`搜索方式反思_汇报一页.html` | 一次性产物 |
| **脚本** | `render.py`、`quant_checks.py`、`provenance_check.py`、`completeness_check.py`、`refresh_references.py`、`trading_calendar.py`、`weekly_review.py` | 工具，唯一入口 `render.py` |
| **环境与试验清单** | `新会话环境核验与接口恢复清单.md`、`数据源稳定性试验方案.md`、`跨会话续接工程框架_调研与方案.md` | 开工第 -1 步（D-023）、数据源稳定性试验（任务 #5 已完成 E1–E6、D-028 裁决米筐升现行主源；天勤暂定备选、后续升级 D-031 起）与五层框架调研（D-024） |
| **续接门禁脚本** | `/workspace/scripts/preflight.py`、`check_consistency.py`、`refresh_artifacts.py`、`pack_handoff.sh`、`push_remote.sh` | D-024/D-025：开工只读门禁、编辑后一致性扫描、产物哈希刷新、交接打包、远端 Git 推送（私有远端 `github.com/bluecloud19/ETF-radar` 已由用户本机首推至 `98b4987`，云端沙箱凭用户上传单仓 90 天 Fine-grained PAT 单次进程直推至 `725389e`；runtime clone 与 B3 仍待验） |

## 三、Statistical Thinking（`/workspace/statistical-thinking/`）

| 角色 | 文件 | 说明 |
|---|---|---|
| **权威内容** | `library-suite-playbook.md` | **唯一主手册**（六篇 31 章，105 种图式；上篇以**八家机构为视觉风格范本**：FT / The Economist / Goldman Sachs / Morgan Stanley / J.P. Morgan / Our World in Data / Datawrapper / Flowing Data） |
| | `playbook.md` | Poldrack 原著 18 章逐案例台账 |
| | `bayesian-causal-articles-playbook.md` | 12 篇文章逐篇台账 |
| | `notes/*.md` | 6 份逐本六段笔记 |
| | 八家范本机构一致性复核报告_20261228.md | D-019 配套复核报告（八家范本口径一致性证据归档），不承载决策 |
| **派生物（可重建）** | `visualization-atlas.html`、`bayesian-causal-atlas.html`、`index.html` | 交互图谱 |
| **IMA 护栏** | `ima-upload-guard/` | 见下 |

### IMA 入库护栏（`ima-upload-guard/`）

| 角色 | 文件 | 说明 |
|---|---|---|
| **权威规则** | `AGENT.md`、`MEMORY.md`、`skill-ima-入库验收.md`、`指令-入库验收.md` | 规则文本（需粘贴进 IMA 才生效） |
| **脚本** | `ima_guard.py`（完整性线）、`kb_dedup.py`（去重线） | 工具 |
| **方案/评估（快照）** | `README.md`、`改进方案_智能化自动化评估_20261227.md` | 状态已收归 DECISIONS.md D-010～D-014 |
| **操作指南（快照）** | `IMA客户端粘贴指南_20261227.md` | 4 步粘贴手册，内嵌 4 份规则全文，以源文件为准 |
| **派生物报告** | `去重排查报告_20261227.md`、`月度全库排查清单_20261227.md`、`月度待确认提醒_20261227.md` | 由 `kb_dedup.py` 重跑生成 |
| **数据** | `snapshots/*.json` | 全库快照基线 |

## 四、其他

| 目录 | 说明 |
|---|---|
| `cangjie-pilot/` | 仓颉 Skill 试点（拆书蒸馏，独立于两个主项目） |
| `.codebuddy/` | 平台数据，勿删 |

## 五、收敛约定（任何编辑后必执行）

> 操作级硬规则权威在 **`/workspace/AGENT.md`**（SSOT 指针 / 编辑后一致性扫描 / 术语纪律）。以下为摘要，冲突以 AGENT.md 为准。

1. 改一个结论 → 用 grep 找出所有引用处，一次性同步，不"改 A 漏 B"（编辑收尾跑一致性扫描）。
2. 状态只写进任务清单或 DECISIONS.md，不写进派生物。
3. 术语禁用「P0/P1」等漂移词，改用唯一 ID 或描述性命名。
