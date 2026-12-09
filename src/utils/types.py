"""
数据类型定义
"""

from dataclasses import dataclass, field
from typing import List


@dataclass
class ReActStep:
    """ReAct 单步记录"""
    thought: str = ""
    action: str = ""
    files_generated: List[str] = field(default_factory=list)
    observation: str = ""
