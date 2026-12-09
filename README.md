# FrontendGenAgent

基于 AI Agent 的 Web 前端交互代码生成系统：输入 **UI 截图 + 交互说明**，生成可运行的
React 项目，并通过 **Playwright 交互检测闭环**迭代修复交互缺陷。

## 架构

```
UI截图 + 交互说明
      │
      ▼ ① 多模态解析（qwen3-vl）
 结构化交互规约 interaction_spec.json
      │
      ▼ ② 一次性全量生成
 截图 + 规约 → 完整项目（布局 + 交互 + testid 锚点契约，一次产出）
      │
      ▼ ③ 闭环检测-修复（≤N 轮）
 vite build → preview → Playwright 规约驱动断言
   → 置信度复测门控（过滤 flaky 假故障）
   → 根因归因 → 结构化故障报告 → 定向修复
      │
      ▼ ③.5 视觉修复（条件触发，≤1 轮）
 首屏截图 vs 设计图相似度 < 0.65 → 双图对比改视觉
   → build + 全量交互回归 + 复算相似度 → 不达标自动回滚
      │
      ▼ ④ 评估
 交互可用率 / 假阳性故障占比 / 归因分布 / 迭代轮次（JSONL）
```

## 模型角色（VLM 主模型，coder 辅助）

| 角色 | 默认模型 | 职责 |
|---|---|---|
| VL（主） | `qwen3-vl-flash` / `qwen3-vl-plus` | 解析规约、看图一次生成（布局+交互） |
| 修复（文本） | `deepseek-v4-flash` | 闭环定向修复（故障报告 + 源码 + 修复历史），失败回退 generator |
| Coder（辅助） | `qwen3-coder-plus` / `deepseek-v4-flash` | 仅当 VLM 调用失败/空产出时兜底 |
| Reviewer | `qwen3.5-flash` | 代码质量评审（JSON 打分） |

`--primary-model coder` 可切回旧行为（coder 主写、VLM 只做感知）。

## 安装

```bash
pip install -r requirements.txt
playwright install chromium
cp .env.template .env   # 或直接编辑 .env
```

`.env` 关键项（完整说明见文件内注释）：

```bash
VL_API_KEY=sk-xxx
VL_API_BASE=https://dashscope.aliyuncs.com/compatible-mode/v1
VL_MODEL=qwen3-vl-flash
GENERATOR_API_KEY=sk-xxx          # 辅助模型（可同 key）
GENERATOR_API_BASE=https://dashscope.aliyuncs.com/compatible-mode/v1
GENERATOR_MODEL=qwen3-coder-plus
REVIEWER_MODEL=qwen3.5-flash
```

配置自检（三角色各发一次最小请求）：

```bash
python3 src/preflight.py
```

## 使用

```bash
# 新建任务（推荐）
./run.sh "$(cat benchmark/i2c/101/brief.md)" --image benchmark/i2c/101/ui.png

# 纯文本需求（无截图，自动降级）
./run.sh "做一个带弹窗登录的落地页"

# 继续会话
./run.sh -c -s <session_id> -i
```

## 实验开关（论文对照实验）

反馈表示方式 `--feedback`（同一闭环、同一预算，仅改变"反馈如何表示"）：

| 模式 | 含义 | 对应范式 |
|---|---|---|
| `raw` | 原始浏览器日志直接回灌 | 对照组（无加工） |
| `judge` | VLM 看失败截图 → 自然语言评审 + 建议 | ≈ WebGen-Agent 多级视觉反馈 |
| `diag` | 模型生成诊断脚本 → 真实执行 → 结构化观测 | ≈ WatchPoint 可执行反馈 |
| `structured`（默认） | 规约驱动结构化报告 + 置信度门控 + 根因归因 | 本课题方案 |

```bash
./run.sh "..." --image ui.png --feedback judge     # B 组
./run.sh "..." --image ui.png --feedback diag      # C 组
./run.sh "..." --image ui.png --feedback structured --interaction-iters 3
./run.sh "..." --image ui.png --primary-model coder  # 旧架构对照
```

指标写入 `Logs/experiments.jsonl`：构建结果、交互可用率、假阳性过滤数、归因分布、迭代轮次，
以及每轮耗时、实际闭环轮数、复测触发次数、早停/回滚原因（`stopped_reason`）。
视觉修复相关：`visual_fix_triggered`、`pre_visual_sim`、`post_visual_sim`、`visual_fix_accepted`、
`visual_fix_rollback_reason`，并保存 `workspace/<session>/.visual/pre_visual.png`、
`post_visual.png` 便于论文做前后对比图。

### 视觉修复（单轮，条件触发）

交互闭环结束后采集首屏截图（1280×800），用 `image_similarity()`（与离线评测
`benchmark/eval_i2c.py` 同一实现，位于 `src/utils/visual_metrics.py`）与设计图算相似度：

- 页面白屏或 `visual_sim >= 0.65`（`--visual-threshold` / `VISUAL_SIM_THRESHOLD` 可调）→ 跳过
- 否则先做**偏差定位**：`deviation_regions()` 在 8×8 网格上比对两图，取像素差异最大的
  区块并向邻近高偏差格扩散（面积下限 12%，上限 3×3 格），同时给出该区块的目标/当前平均色
- 只把**这一个区块**交给 VL 模型修：传 `[设计图, 渲染图, 区块放大-目标, 区块放大-渲染]` 四张图，
  prompt 规定仅允许改该区块的 Tailwind 类名与纯视觉排版，区块外代码必须逐字不变；
  同时禁止动 `data-testid`、`useState`、路由、事件处理函数
- 门禁：`build` 成功 **且** 交互通过数不降 **且** 相似度提升超过最小有效幅度
  （`post_sim > pre_sim + min_gain`，默认 `0.001`，`--visual-min-gain` / `VISUAL_SIM_MIN_GAIN` 可调，
  用于过滤 +0.0001 这类噪声级改动）才接受；否则回滚到修复前快照
- 落盘包含定位结果：`visual_region`（如"底部右侧"）、`visual_region_bbox`、
  `visual_region_area`、`visual_region_design_hex` / `visual_region_render_hex`

### 闭环成本控制

- **定向修复走纯文本模型**：默认 `deepseek-v4-flash`（env `INTERACTION_FIX_MODEL` 可覆盖），
  故障报告/源码/修复历史全是文本，不再消耗多模态额度；失败仅回退 generator 文本模型。
- **复测按根因触发**：仅 `env_or_timeout` / `element_absent` 复测 K=1 次（`FAULT_RETEST_K`），
  `logic_crash` / `event_unbound` / `content_mismatch` / `render_mismatch` / `routing_broken`
  等确定性故障跳过复测，直接进修复队列。
- **增量重验**：第 1 轮全量验证；之后只重验上轮失败用例，收敛或到达轮次上限时再做一次全量回归。
- **最佳快照 + 早停**：每轮通过数下降或持平即回滚到历史最佳源码并提前结束
  （`stopped_reason=no_improvement_rollback`）。

## 测试集

`benchmark/i2c/`：由 Interaction2Code（ASE 2025）sample 转换的 26 个用例 / 96 条可执行规约。

```bash
python3 benchmark/convert_i2c.py --src /path/to/Interaction2Code/sample
```

每条样例 = `ui.png`（输入截图）+ `brief.md`（交互说明）+ `expected_spec.json`（金标准规约）。

## 目录

```
src/
├── agent/
│   ├── frontend_agent.py    # 主流程（解析/一次性生成/闭环）
│   ├── prompts.py           # 全部提示词（含四种反馈表示）
│   ├── config.py            # 常量与默认模板
│   └── reviewer.py          # 代码审查智能体
├── utils/
│   ├── llm.py               # LLM 调用（多模态/JSON 稳健解析）
│   ├── interaction_verifier.py  # Playwright 检测器 + 诊断执行器
│   ├── feedback_processor.py    # 四种反馈表示（核心实验变量）
│   ├── build_verifier.py    # npm 构建验证 + 自动修复
│   ├── experiment_logger.py # JSONL 指标采集
│   └── interaction_constants.py # 零依赖常量
├── infer.py                 # 入口
└── preflight.py             # API 预检
benchmark/                   # 测试集
```

## 相关工作定位

- **单次生成**（Design2Code / Interaction2Code / Web2Code）：VLM 端到端一次生成，无运行时验证
- **视觉闭环优化**（UI2Code^N, arXiv 2511.08195）：迭代比对渲染截图，但没有交互功能检测
- **可执行反馈闭环**（WebGen-Agent, arXiv 2509.22644；WatchPoint, arXiv 2609.26204）：真实操作页面 + VLM 评分 / 诊断脚本回灌
- **本系统**：反馈信号为**交互规约派生的确定性 DOM 断言**（可复现、可逐条统计），并在反馈加工层引入
  复测置信度门控、根因归因、修复历史感知；以上述范式作为对照实验组

## License

MIT
