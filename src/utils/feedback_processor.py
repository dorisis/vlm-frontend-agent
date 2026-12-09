"""
故障反馈表示处理器（本课题核心实验变量）

同一个闭环、同一套检测结果，仅改变"反馈如何表示"再回灌给修复模型：

    A  raw        原始浏览器日志（对照组，不加工）
    B  judge      VLM 看故障截图给自然语言评审 + 建议（≈ WebGen-Agent 的多级视觉反馈）
    C  diag       模型生成诊断脚本 → 真实执行 → 结构化观测（≈ WatchPoint 的可执行反馈）
    D  structured 规约驱动的结构化故障报告 + 置信度门控 + 根因归因（本课题方案）

统一接口：processor.process(...) -> dict
    {"mode", "label", "text", "payload", "meta"}
    - text 非空：用通用修复 prompt（A/B/C）
    - payload 非空：用结构化修复 prompt（D）
"""

import os
import json
from typing import Dict, Any, List, Optional

from utils.llm import llm_generation, parse_json_response
from utils.interaction_verifier import (
    run_diagnostic_steps, InteractionVerifyResult,
)

FEEDBACK_MODES = {
    "raw": "A 原始浏览器日志",
    "judge": "B VLM 视觉评审",
    "diag": "C 可执行诊断脚本",
    "structured": "D 结构化故障报告",
}


class BaseFeedbackProcessor:
    mode = "structured"
    max_items = 3          # 单轮反馈涉及的故障上限（控制成本）

    def process(self, result: InteractionVerifyResult, spec: dict,
                workspace: str, vl_model: str, coder_model: str,
                log_func=None) -> Dict[str, Any]:
        raise NotImplementedError


class RawFeedbackProcessor(BaseFeedbackProcessor):
    """A 组：直接把浏览器原始日志回灌，不做结构化/归因/门控加工。"""

    mode = "raw"

    def process(self, result, spec, workspace, vl_model, coder_model, log_func=None):
        blocks = []
        for r in result.reports[: self.max_items]:
            logs = r.get("raw_evidence") or r.get("evidence") or []
            log_text = "\n".join(f"  {line}" for line in logs[:15]) or "  (无 console 输出)"
            blocks.append(
                f"### 用例 {r.get('interaction_id')}\n"
                f"- 触发: `{r.get('trigger_selector', '')}`\n"
                f"- 预期: {(r.get('expected') or {}).get('description', '')}\n"
                f"- 浏览器日志:\n{log_text}\n"
                f"- 页面加载后报错: {r.get('actual', '')[:300]}"
            )
        text = "\n\n".join(blocks) if blocks else "(无故障)"
        return {"mode": self.mode, "label": FEEDBACK_MODES[self.mode],
                "text": text, "payload": None,
                "meta": {"faults": len(result.reports[: self.max_items])}}


class VLMJudgeProcessor(BaseFeedbackProcessor):
    """B 组：VLM 看失败截图 → 自然语言观察/原因/建议（多级视觉反馈范式）。"""

    mode = "judge"

    def process(self, result, spec, workspace, vl_model, coder_model, log_func=None):
        from agent.prompts import VLM_JUDGE_SYSTEM_PROMPT, build_vlm_judge_prompt

        blocks, used = [], 0
        for r in result.reports[: self.max_items]:
            img = r.get("screenshot_path")
            images = [img] if img and os.path.exists(img) else None
            try:
                resp = llm_generation(
                    messages=[
                        {"role": "system", "content": VLM_JUDGE_SYSTEM_PROMPT},
                        {"role": "user", "content": build_vlm_judge_prompt(r)},
                    ],
                    model=vl_model,
                    api_type="vl",
                    temperature=0.2,
                    max_tokens=800,
                    images=images,
                )
                try:
                    judge = parse_json_response(resp)
                except Exception:
                    judge = {"observation": (resp or "")[:400],
                             "likely_cause": "", "suggestion": ""}
            except Exception as e:
                judge = {"observation": f"(VLM 评审调用失败: {str(e)[:120]})",
                         "likely_cause": "", "suggestion": ""}

            used += 1
            blocks.append(
                f"### 用例 {r.get('interaction_id')}"
                + ("" if images else "（无截图，仅文本）") + "\n"
                f"- 规约预期: {(r.get('expected') or {}).get('description', '')}\n"
                f"- 视觉观察: {judge.get('observation', '')}\n"
                f"- 可能原因: {judge.get('likely_cause', '')}\n"
                f"- 修改建议: {judge.get('suggestion', '')}"
                + (f"\n- 严重程度: {judge.get('severity')}" if judge.get("severity") else "")
            )

        text = "\n\n".join(blocks) if blocks else "(无故障)"
        return {"mode": self.mode, "label": FEEDBACK_MODES[self.mode],
                "text": text, "payload": None, "meta": {"faults": used}}


class DiagScriptFeedbackProcessor(BaseFeedbackProcessor):
    """C 组：模型生成诊断脚本 → 真实执行 → 结构化观测（可执行反馈范式）。"""

    mode = "diag"
    max_items = 2

    def process(self, result, spec, workspace, vl_model, coder_model, log_func=None):
        from agent.prompts import DIAG_SCRIPT_SYSTEM_PROMPT, build_diag_script_prompt

        blocks, used = [], 0
        for r in result.reports[: self.max_items]:
            try:
                resp = llm_generation(
                    messages=[
                        {"role": "system", "content": DIAG_SCRIPT_SYSTEM_PROMPT},
                        {"role": "user", "content": build_diag_script_prompt(
                            r, spec.get("interactions", []))},
                    ],
                    model=vl_model,
                    api_type="vl",
                    temperature=0.2,
                    max_tokens=900,
                )
                steps = parse_json_response(resp)
                if isinstance(steps, dict):
                    steps = steps.get("steps", [])
                steps = [s for s in (steps or []) if isinstance(s, dict)][:8]
            except Exception as e:
                blocks.append(f"### 用例 {r.get('interaction_id')}\n"
                              f"- 诊断脚本生成失败: {str(e)[:150]}")
                continue

            observations = run_diagnostic_steps(workspace, steps, log_func)
            used += 1
            blocks.append(
                f"### 用例 {r.get('interaction_id')}\n"
                f"- 规约预期: {(r.get('expected') or {}).get('description', '')}\n"
                f"- 诊断脚本执行观测:\n"
                + "\n".join(f"  {o}" for o in observations[:12])
            )

        text = "\n\n".join(blocks) if blocks else "(无故障)"
        return {"mode": self.mode, "label": FEEDBACK_MODES[self.mode],
                "text": text, "payload": None, "meta": {"faults": used}}


class StructuredFeedbackProcessor(BaseFeedbackProcessor):
    """D 组（本课题方案）：结构化故障报告（置信度门控 + 根因归因 + fix_hint）。"""

    mode = "structured"

    def process(self, result, spec, workspace, vl_model, coder_model, log_func=None):
        reports = result.reports[: self.max_items]
        attrs = {}
        for r in reports:
            a = r.get("attribution") or "unknown"
            attrs[a] = attrs.get(a, 0) + 1
        return {"mode": self.mode, "label": FEEDBACK_MODES[self.mode],
                "text": "", "payload": reports,
                "meta": {"faults": len(reports), "attributions": attrs,
                         "flaky_filtered": len(result.flaky_cases)}}


_PROCESSORS = {
    "raw": RawFeedbackProcessor,
    "judge": VLMJudgeProcessor,
    "diag": DiagScriptFeedbackProcessor,
    "structured": StructuredFeedbackProcessor,
}


def get_feedback_processor(mode: str) -> BaseFeedbackProcessor:
    """按模式取处理器；未知模式回退到 D（本课题方案）"""
    cls = _PROCESSORS.get((mode or "structured").lower(),
                          StructuredFeedbackProcessor)
    return cls()
