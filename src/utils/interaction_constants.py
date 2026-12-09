"""
交互检测常量（零依赖模块）
拆出来的目的：interaction_verifier / experiment_logger 等底层模块
需要这些常量，但不能 import agent 包（会触发 agent.__init__ 循环导入）。
agent.config 从本模块 re-export，对外 API 不变。
"""

import os

# ============================================
# Playwright 检测超时配置（秒）
# ============================================
INTERACTION_PAGE_TIMEOUT = 30
INTERACTION_ACTION_TIMEOUT = 10

# preview 服务器端口范围（随机分配避免冲突）
PREVIEW_PORT_RANGE = (14100, 14200)

# ============================================
# 创新点：置信度门控的故障甄别与根因归因
# ============================================

# 复测次数：失败用例用全新 browser context 复测 N 次
# K 次全失败 → 高置信真故障；有一次通过 → flaky（低置信，不回灌）
# 复测是主要的检测耗时来源（失败用例要跑 1+K 次），调试时可设 0 跳过
FAULT_CONFIDENCE_RETEST = int(os.getenv("FAULT_CONFIDENCE_RETEST", "2"))

# 根因归因类别（比 fault_type 更进一步，回答"为什么坏"）
ATTRIBUTION_TYPES = [
    "element_absent",     # 触发元素未渲染（前端没画出来）
    "event_unbound",      # 元素在但点击无任何 DOM 变化（事件未绑定）
    "render_mismatch",    # 状态变了但渲染结果与预期不符
    "content_mismatch",   # 交互生效但文案/内容与规约不符
    "logic_crash",        # 交互触发 JS 异常
    "routing_broken",     # 页面跳转逻辑损坏
    "env_or_timeout",     # 环境/超时类（低置信）
]

# 归因 → 修复策略提示（注入修复 prompt）
ATTRIBUTION_FIX_STRATEGY = {
    "element_absent": "触发元素未在 DOM 中渲染。检查该元素是否被条件渲染逻辑错误隐藏，"
                      "或可见文本与交互规约的触发描述不一致",
    "event_unbound": "元素存在但触发后 DOM 无任何变化，事件处理函数未绑定或未生效。"
                     "检查 onClick/onSubmit 是否遗漏，state 更新是否触发重渲染",
    "render_mismatch": "交互逻辑已生效（state/DOM 有变化）但渲染结果与规约预期不符。"
                       "检查条件渲染分支与可见性逻辑",
    "content_mismatch": "交互已生效但提示文案与规约 expected.value 不一致，对齐文案即可",
    "logic_crash": "交互触发未捕获的 JS 异常，根据错误堆栈定位修复（通常是未定义变量/Hook 误用）",
    "routing_broken": "页面跳转逻辑损坏。必须让 URL 真正变化（hash 或 history.pushState），"
                      "并渲染目标页内容；只切换 React state 不算跳转",
    "env_or_timeout": "环境噪声或超时（占位图片加载慢、动画时序等），优先核实是否真故障",
}
