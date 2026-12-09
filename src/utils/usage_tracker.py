"""LLM token 用量采集。

每次调用 LLM 后把 (api_type, model, prompt/completion tokens, 会话ID) 追加一行
JSONL，便于按会话核算成本。路径默认 <项目根>/Logs/token_usage.jsonl，
可用环境变量 FRONTAGENT_USAGE_LOG 覆盖；会话标签取自 FRONTAGENT_SESSION_ID。
"""

import os
import json
import time
import threading

_LOCK = threading.Lock()
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def usage_log_path() -> str:
    return os.getenv("FRONTAGENT_USAGE_LOG") or os.path.join(
        _ROOT, "Logs", "token_usage.jsonl")


def _num(obj, name: str) -> int:
    try:
        return int(getattr(obj, name, 0) or 0)
    except Exception:
        return 0


def record_usage(api_type: str, model: str, usage, ok: bool = True,
                 extra: dict = None) -> None:
    """记录一次调用的 token 用量（usage 为 OpenAI SDK 的 usage 对象）"""
    if usage is None:
        return

    cached = reasoning = 0
    prompt_details = getattr(usage, "prompt_tokens_details", None)
    if prompt_details is not None:
        cached = _num(prompt_details, "cached_tokens")
    completion_details = getattr(usage, "completion_tokens_details", None)
    if completion_details is not None:
        reasoning = _num(completion_details, "reasoning_tokens")

    rec = {
        "t": round(time.time(), 3),
        "session_id": os.getenv("FRONTAGENT_SESSION_ID", "unknown"),
        "api_type": api_type,
        "model": model,
        "prompt_tokens": _num(usage, "prompt_tokens"),
        "completion_tokens": _num(usage, "completion_tokens"),
        "cached_tokens": cached,
        "reasoning_tokens": reasoning,
        "ok": ok,
    }
    if extra:
        rec.update(extra)

    path = usage_log_path()
    try:
        with _LOCK:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
