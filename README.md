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
      ▼ ② 两阶段生成
 阶段A 静态布局（VLM 看图还原，禁止交互逻辑）
 阶段B 交互注入（按规约实现事件/路由/表单校验）
      │
      ▼ ③ 闭环检测-修复（≤N 轮）
 vite build → preview → Playwright 规约驱动断言
   → 置信度复测门控（过滤 flaky 假故障）
   → 根因归因 → 结构化故障报告 → 定向修复
      │
      ▼ ④ 评估
 交互可用率 / 假阳性故障占比 / 归因分布 / 迭代轮次（JSONL）
```

## 模型角色（VLM 主模型，coder 辅助）

| 角色 | 默认模型 | 职责 |
|---|---|---|
| VL（主） | `qwen3-vl-flash` / `qwen3-vl-plus` | 解析规约、看图生成、注入交互、修复（带目标截图） |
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

指标写入 `Logs/experiments.jsonl`：构建结果、交互可用率、假阳性过滤数、归因分布、迭代轮次。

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
│   ├── frontend_agent.py    # 主流程（解析/两阶段生成/闭环）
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
