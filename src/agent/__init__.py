"""
FrontAgent - ReAct 架构前端代码生成 Agent
"""

from .frontend_agent import FrontAgent
from .reviewer import CodeReviewer
from .config import (
    DEFAULT_FILES,
    REQUIRED_FILES,
    OPTIONAL_FILES,
    COLOR_SCHEMES,
)
from .prompts import (
    REACT_SYSTEM_PROMPT,
    requirement_parser_prompt,
    build_react_generate_prompt,
    build_react_modify_prompt,
    SPEC_PARSER_SYSTEM_PROMPT,
    build_spec_parse_prompt,
    LAYOUT_SYSTEM_PROMPT,
    build_layout_generate_prompt,
    INTERACTION_INJECT_SYSTEM_PROMPT,
    build_interaction_inject_prompt,
    INTERACTION_FIX_SYSTEM_PROMPT,
    build_interaction_fix_prompt,
)

__all__ = [
    "FrontAgent",
    "CodeReviewer",
    "DEFAULT_FILES",
    "REQUIRED_FILES",
    "OPTIONAL_FILES",
    "COLOR_SCHEMES",
    "REACT_SYSTEM_PROMPT",
    "requirement_parser_prompt",
    "build_react_generate_prompt",
    "build_react_modify_prompt",
    "SPEC_PARSER_SYSTEM_PROMPT",
    "build_spec_parse_prompt",
    "LAYOUT_SYSTEM_PROMPT",
    "build_layout_generate_prompt",
    "INTERACTION_INJECT_SYSTEM_PROMPT",
    "build_interaction_inject_prompt",
    "INTERACTION_FIX_SYSTEM_PROMPT",
    "build_interaction_fix_prompt",
]
