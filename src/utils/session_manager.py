"""
会话管理 - 日志写入、会话加载/保存、文件状态检查
"""

import os
import json
from datetime import datetime
from typing import List, Tuple

from utils.file_utils import ensure_directory
from utils.types import ReActStep

# 注意：REQUIRED_FILES / DEFAULT_FILES 定义在 agent.config。
# 顶层 `from agent.config import ...` 会触发 agent 包初始化，与
# frontend_agent -> utils.session_manager 形成循环导入，
# 因此改为函数内延迟导入。


def _get_required_files():
    from agent.config import REQUIRED_FILES
    return REQUIRED_FILES


def _get_default_files():
    from agent.config import DEFAULT_FILES
    return DEFAULT_FILES


def init_log(log_dir: str, log_file: str, session_id: str,
             requirement: str, generator_model: str, history_len: int) -> None:
    """
    初始化日志文件（基于 session_id 固定，同会话追加）
    - 如果日志已存在，追加【继续会话】标记
    - 否则创建新文件并写入头部信息
    """
    ensure_directory(log_dir)
    if os.path.exists(log_file):
        with open(log_file, 'a', encoding='utf-8') as f:
            f.write("\n" + "=" * 60 + "\n")
            f.write(f"【继续会话】 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write("=" * 60 + "\n\n")
    else:
        with open(log_file, 'w', encoding='utf-8') as f:
            f.write("=" * 60 + "\n")
            f.write(f"会话开始: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"会话ID: {session_id}\n")
            f.write(f"需求: {requirement}\n")
            f.write(f"模型: {generator_model}\n")
            f.write("=" * 60 + "\n\n")


def append_log(log_file: str, message: str, level: str = "INFO",
               with_time: bool = False) -> None:
    """追加日志"""
    if with_time:
        timestamp = datetime.now().strftime("%H:%M:%S")
        log_line = f"[{timestamp}] [{level}] {message}\n"
    else:
        log_line = f"{message}\n"
    with open(log_file, 'a', encoding='utf-8') as f:
        f.write(log_line)


def save_session_to_file(session_data: dict, path: str) -> None:
    """保存会话信息到 JSON 文件"""
    with open(path, 'w') as f:
        json.dump(session_data, f, indent=2, ensure_ascii=False)


def load_session_from_file(path: str) -> dict:
    """从 JSON 文件加载会话数据"""
    with open(path, 'r') as f:
        return json.load(f)


def react_history_to_dict(history: List[ReActStep]) -> list:
    """将 ReActStep 列表转为可序列化的字典列表"""
    return [
        {"thought": s.thought, "action": s.action,
         "files": s.files_generated, "observation": s.observation}
        for s in history
    ]


def build_react_steps(data: dict) -> List[ReActStep]:
    """从字典数据恢复 ReActStep 列表"""
    history = []
    for step_data in data:
        files_data = step_data.get("files", [])
        flat_files = []
        for f in files_data:
            if isinstance(f, list):
                flat_files.extend(str(x) for x in f)
            elif isinstance(f, str):
                flat_files.append(f)
        history.append(ReActStep(
            thought=step_data.get("thought", ""),
            action=step_data.get("action", ""),
            files_generated=flat_files,
            observation=step_data.get("observation", "")
        ))
    return history


def write_history_to_log(log_file: str, history_len: int) -> None:
    """在日志中写入已加载的历史轮次"""
    if history_len > 0:
        with open(log_file, 'a', encoding='utf-8') as f:
            f.write(f"已加载 {history_len} 轮历史对话\n\n")


def get_file_status(workspace: str) -> Tuple[List[str], List[str]]:
    """获取已存在和缺失的文件"""
    existing, missing = [], []
    for fname in _get_required_files():
        fpath = os.path.join(workspace, fname)
        if os.path.exists(fpath) and os.path.getsize(fpath) > 20:
            existing.append(fname)
        else:
            missing.append(fname)

    # 检查 package.json 是否有效
    pkg_path = os.path.join(workspace, "package.json")
    if os.path.exists(pkg_path) and not _check_json_valid(pkg_path):
        missing.append("package.json (格式错误)")

    return existing, missing


def _check_json_valid(path: str) -> bool:
    """检查 JSON 是否有效"""
    try:
        with open(path, 'r') as f:
            json.load(f)
        return True
    except Exception:
        return False


def generate_default_files(workspace: str) -> None:
    """生成默认配置文件"""
    for fname, content in _get_default_files().items():
        fpath = os.path.join(workspace, fname)
        if not os.path.exists(fpath):
            os.makedirs(os.path.dirname(fpath), exist_ok=True)
            with open(fpath, 'w') as f:
                f.write(content)
