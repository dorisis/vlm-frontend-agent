"""
FrontAgent - 多模态前端生成 Agent（v4：一次性全量生成 + 交互检测闭环）
"""

from .frontend_agent import FrontAgent
from .reviewer import CodeReviewer
from .config import (
    DEFAULT_FILES,
    REQUIRED_FILES,
)
from .prompts import (
    REACT_SYSTEM_PROMPT,
    requirement_parser_prompt,
    build_react_modify_prompt,
    SPEC_PARSER_SYSTEM_PROMPT,
    build_spec_parse_prompt,
    ONE_SHOT_SYSTEM_PROMPT,
    build_one_shot_prompt,
    INTERACTION_FIX_SYSTEM_PROMPT,
    build_interaction_fix_prompt,
    build_feedback_repair_prompt,
    VISUAL_REFINE_SYSTEM_PROMPT,
    build_visual_refine_prompt,
)

__all__ = [
    "FrontAgent",
    "CodeReviewer",
    "DEFAULT_FILES",
    "REQUIRED_FILES",
    "REACT_SYSTEM_PROMPT",
    "requirement_parser_prompt",
    "build_react_modify_prompt",
    "SPEC_PARSER_SYSTEM_PROMPT",
    "build_spec_parse_prompt",
    "ONE_SHOT_SYSTEM_PROMPT",
    "build_one_shot_prompt",
    "INTERACTION_FIX_SYSTEM_PROMPT",
    "build_interaction_fix_prompt",
    "build_feedback_repair_prompt",
    "VISUAL_REFINE_SYSTEM_PROMPT",
    "build_visual_refine_prompt",
]
