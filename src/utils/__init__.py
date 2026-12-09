"""
Utility functions for the frontend generation agent.
"""

from .llm import llm_generation, structured_llm_generation
from .file_utils import extract_and_write_files, directory_to_dict
from .types import ReActStep
from .session_manager import (
    init_log, append_log, save_session_to_file, load_session_from_file,
    react_history_to_dict, build_react_steps, write_history_to_log,
    get_file_status, generate_default_files,
)
from .build_verifier import (
    BuildVerifier, verify_npm, auto_fix, get_history_summary,
)
from .image_utils import (
    get_image_url, get_images_for_page, build_image_suggestions,
)

__all__ = [
    "llm_generation", "structured_llm_generation",
    "extract_and_write_files", "directory_to_dict",
    "ReActStep",
    "init_log", "append_log", "save_session_to_file", "load_session_from_file",
    "react_history_to_dict", "build_react_steps", "write_history_to_log",
    "get_file_status", "generate_default_files",
    "BuildVerifier", "verify_npm", "auto_fix", "get_history_summary",
    "get_image_url", "get_images_for_page", "build_image_suggestions",
]
