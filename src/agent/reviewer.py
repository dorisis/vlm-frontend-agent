"""
代码审查模块 - Reviewer LLM 调用与管理
从 frontend_agent.py 中独立出来，便于维护和测试
"""

import os
import json
from typing import Dict, List, Optional, Callable

from utils.llm import llm_generation
from .prompts import REVIEWER_SYSTEM_PROMPT, build_review_prompt
from utils.build_verifier import get_history_summary


class CodeReviewer:
    """代码审查器，使用单独的 Reviewer LLM 评估代码质量"""

    def __init__(self,
                 reviewer_model: str,
                 workspace: str,
                 requirement: str,
                 parsed: Optional[Dict] = None,
                 history: Optional[List] = None,
                 log_func: Optional[Callable] = None):
        """
        Args:
            reviewer_model: Reviewer 使用的模型名
            workspace: 项目工作目录
            requirement: 原始需求描述
            parsed: 需求解析结果
            history: ReAct 历史步骤列表
            log_func: 日志写入函数 (message, level) -> None
        """
        self.reviewer_model = reviewer_model
        self.workspace = workspace
        self.requirement = requirement
        self.parsed = parsed
        self.history = history or []
        self._log = log_func or (lambda msg, level="INFO": None)

    def review(self, stage: str = "generate") -> Optional[Dict]:
        """审查当前代码

        Args:
            stage: "generate"（ReAct 生成阶段）或 "final"（构建成功后最终审查）

        Returns:
            审查结果 dict，包含 score / summary / strengths / issues / priority_fix
            失败返回 None
        """
        current_files = {}
        for fname in ["src/App.jsx", "src/index.css", "package.json", "tailwind.config.js"]:
            fpath = os.path.join(self.workspace, fname)
            if os.path.exists(fpath):
                with open(fpath, 'r') as f:
                    current_files[fname] = f.read()

        if not current_files.get("src/App.jsx"):
            return None

        review_prompt = build_review_prompt(
            requirement=self.requirement,
            parsed=self.parsed,
            current_files=current_files,
            history_summary=get_history_summary(self.history) if stage == "final" else ""
        )

        try:
            print(f"\n[Reviewer] 正在审查代码（{stage} 阶段）...")
            response = llm_generation(
                messages=[
                    {"role": "system", "content": REVIEWER_SYSTEM_PROMPT},
                    {"role": "user", "content": review_prompt}
                ],
                model=self.reviewer_model,
                api_type="reviewer",
                temperature=0.3,
                max_tokens=4096
            )

            json_str = response.strip()
            if json_str.startswith("```"):
                lines = json_str.split("\n")
                json_str = "\n".join(lines[1:-1]) if lines[-1].strip() == "```" else "\n".join(lines[1:])

            review_result = json.loads(json_str)
            self._log(f"Reviewer 评分: {review_result.get('score', '?')}/10 - {review_result.get('summary', '')}")

            return review_result

        except Exception as e:
            print(f"[Reviewer] 审查失败: {e}")
            self._log(f"Reviewer 审查失败: {e}", level="WARN")
            return None

    @staticmethod
    def build_feedback_text(review_result: Dict) -> str:
        """将审查结果转换为 Generator 可理解的反馈文本"""
        score = review_result.get("score", 0)
        issues = review_result.get("issues", [])
        priority_fix = review_result.get("priority_fix", "")

        high_issues = [i for i in issues if i.get("severity") == "high"]
        med_issues = [i for i in issues if i.get("severity") == "medium"]

        feedback = f"[Reviewer 评分: {score}/10]\n"
        if priority_fix:
            feedback += f"优先改进: {priority_fix}\n"
        if high_issues:
            feedback += "高优先级问题:\n"
            for i, issue in enumerate(high_issues[:3], 1):
                feedback += f"  {i}. [{issue.get('dimension', '')}] {issue.get('description', '')}\n"
                feedback += f"     建议: {issue.get('suggestion', '')}\n"
        if med_issues and len(high_issues) < 3:
            feedback += "中优先级问题:\n"
            for i, issue in enumerate(med_issues[:2], 1):
                feedback += f"  {i}. [{issue.get('dimension', '')}] {issue.get('description', '')}\n"

        return feedback

    @staticmethod
    def is_high_quality(review_result: Dict) -> bool:
        """判断审查结果是否表示高质量代码"""
        score = review_result.get("score", 0)
        issues = review_result.get("issues", [])
        return score >= 8 and len(issues) == 0
