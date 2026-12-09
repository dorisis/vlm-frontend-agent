"""
LLM interaction utilities.
支持多个独立 API 配置
"""

import os
import re
import json
import base64
from typing import List, Dict, Any, Optional
from openai import OpenAI

try:
    from utils.usage_tracker import record_usage
except ImportError:  # 以 src/utils 为顶层包导入时
    from .usage_tracker import record_usage


# 缓存客户端实例
_clients = {}


def parse_json_response(text):
    """稳健解析 LLM 返回的 JSON。

    模型经常不听话：会在 JSON 外包 ```json 围栏、加解释性前后缀。
    直接 json.loads 会抛异常，导致整条任务链回退默认值（静默失败）。
    这里依次尝试：原文 → 去围栏 → 截取首个 { 到最后一个 }。
    """
    if isinstance(text, (dict, list)):
        return text
    s = (text or "").strip()
    if not s:
        raise ValueError("LLM 返回内容为空，无法解析 JSON")

    # 1. 原文直接解析
    try:
        return json.loads(s)
    except Exception:
        pass

    # 2. 去掉 ```json ... ``` 围栏
    fence = re.search(r"```(?:json|JSON)?\s*(.*?)```", s, re.S)
    if fence:
        candidate = fence.group(1).strip()
        try:
            return json.loads(candidate)
        except Exception:
            s = candidate

    # 3. 截取首个 { 到最后一个 }
    start, end = s.find("{"), s.rfind("}")
    if start >= 0 and end > start:
        return json.loads(s[start:end + 1])

    raise ValueError(f"无法从 LLM 输出中解析 JSON（前 200 字符）: {s[:200]}")


def encode_image_to_data_url(image_path: str) -> str:
    """将本地图片编码为 data URL（base64），供多模态消息使用。

    支持 png/jpg/jpeg/webp/gif；不支持的扩展名抛出 ValueError。
    """
    ext = os.path.splitext(image_path)[1].lower().lstrip('.')
    mime_map = {"png": "png", "jpg": "jpeg", "jpeg": "jpeg",
                "webp": "webp", "gif": "gif"}
    if ext not in mime_map:
        raise ValueError(f"不支持的图片格式: {image_path}")
    with open(image_path, 'rb') as f:
        b64 = base64.b64encode(f.read()).decode('utf-8')
    return f"data:image/{mime_map[ext]};base64,{b64}"


def _build_api_messages(messages: List[Dict[str, Any]],
                        images: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """把内部消息格式转换为 API 消息格式。

    - content 为 list 的消息（多模态格式）直接透传
    - 提供 images 时，将其以 image_url 形式附加到最后一条 user 消息
      （本地路径会自动编码为 base64 data URL）
    """
    api_messages = [{"role": msg.get("role", "user"),
                     "content": msg.get("content", "")} for msg in messages]

    if images:
        # 找最后一条 user 消息，把文本 content 改造为多模态数组
        for i in range(len(api_messages) - 1, -1, -1):
            if api_messages[i]["role"] == "user":
                content = api_messages[i]["content"]
                if isinstance(content, str):
                    parts = [{"type": "text", "text": content}]
                    for img in images:
                        url = img if img.startswith(("http://", "https://", "data:")) \
                            else encode_image_to_data_url(img)
                        parts.append({"type": "image_url", "image_url": {"url": url}})
                    api_messages[i]["content"] = parts
                break
    return api_messages


def get_client(api_type: str = "generator") -> OpenAI:
    """
    获取指定类型的 OpenAI 客户端
    
    Args:
        api_type: "generator"（代码生成）、"reviewer"（代码审查）
                  或 "vl"（多模态视觉模型，如 qwen-vl，走 DashScope）
    """
    if api_type in _clients:
        return _clients[api_type]
    
    if api_type == "generator":
        api_key = os.getenv("GENERATOR_API_KEY") or os.getenv("OPENAI_API_KEY") or os.getenv("OPENAILIKE_API_KEY")
        base_url = os.getenv("GENERATOR_API_BASE") or os.getenv("OPENAI_API_BASE") or os.getenv("OPENAILIKE_BASE_URL")
    elif api_type == "reviewer":
        api_key = os.getenv("REVIEWER_API_KEY") or os.getenv("OPENAI_API_KEY") or os.getenv("OPENAILIKE_API_KEY")
        base_url = os.getenv("REVIEWER_API_BASE") or os.getenv("OPENAI_API_BASE") or os.getenv("OPENAILIKE_BASE_URL")
    elif api_type == "vl":
        # 多模态模型（qwen-vl 系）。独立配置，缺省回退 generator 的 key，
        # base 缺省为 DashScope OpenAI 兼容端点。
        api_key = (os.getenv("VL_API_KEY") or os.getenv("DASHSCOPE_API_KEY")
                   or os.getenv("GENERATOR_API_KEY")
                   or os.getenv("OPENAI_API_KEY") or os.getenv("OPENAILIKE_API_KEY"))
        base_url = (os.getenv("VL_API_BASE") or os.getenv("DASHSCOPE_API_BASE")
                    or os.getenv("GENERATOR_API_BASE")
                    or os.getenv("OPENAI_API_BASE") or os.getenv("OPENAILIKE_BASE_URL"))
        if not base_url:
            base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    else:
        api_key = os.getenv("OPENAI_API_KEY")
        base_url = os.getenv("OPENAI_API_BASE")
    
    if not base_url:
        base_url = "https://api.deepseek.com/v1"
    
    # 显式超时：SDK 默认 600s 且自动重试 2 次，单次卡住可拖住整个闭环 30 分钟。
    # 实测一次 qwen3-vl-plus 修复调用在 16:11 挂起超过 9 分钟仍未返回。
    client = OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=float(os.getenv("LLM_TIMEOUT", "240")),
        max_retries=int(os.getenv("LLM_MAX_RETRIES", "1")),
    )
    _clients[api_type] = client
    return client


def _extract_reasoning_content(response) -> str:
    """提取推理型模型返回的隐藏思考内容 (reasoning_content)。

    DeepSeek 系推理模型在输出正文前会先内部推理，正文通常不随
    message.content 返回。不同网关/版本返回位置不一，这里兼容两种：
    - message.reasoning_content（部分网关直接带该字段）
    - message.model_extra["reasoning_content"]（OpenAI SDK 会丢弃未知
      字段，存放到 model_extra）
    取不到则返回空串，不影响正常流程。
    """
    try:
        msg = response.choices[0].message
    except Exception:
        return ""
    reasoning = getattr(msg, "reasoning_content", None)
    if not reasoning:
        extra = getattr(msg, "model_extra", None) or {}
        reasoning = extra.get("reasoning_content")
    return reasoning or ""


def _print_reasoning(response, api_type: str, model: str) -> None:
    """打印模型隐藏思考内容（若网关返回），便于观察 Agent 推理过程"""
    reasoning = _extract_reasoning_content(response)
    if not reasoning:
        return
    # 隐藏思考通常很长，只打印开头摘要，避免刷屏
    head = reasoning[:600].replace("\n", "\n  ")
    print(f"🧠 [{api_type}/{model}] 模型思考（共 {len(reasoning)} 字，前 600 字）:\n  {head}")


def _thinking_enabled() -> bool:
    """是否启用模型思考模式。

    默认关闭 thinking 模式（可省下大量 token、避免 max_tokens 截断、加快响应）。
    如需开启：设置环境变量 LLM_THINKING=on（或在 .env 中加 LLM_THINKING=on）。
    """
    val = os.getenv("LLM_THINKING", "").strip().lower()
    return val in ("1", "true", "on", "yes", "enabled", "y")


def _resolve_extra_body(api_type: str, disable_thinking: bool,
                        extra_body: Optional[dict]) -> Optional[dict]:
    """按网关类型构造"关闭思考"的 extra_body 参数。

    - DeepSeek 系模型（generator 默认开启 Thinking Mode）：
        extra_body={"thinking": {"type": "disabled"}}
    - DashScope Qwen3（reviewer，OpenAI 兼容模式）：
        extra_body={"enable_thinking": False}
    - vl（qwen-vl 多模态）：不支持 thinking 参数，附加会报 400，直接返回原样
    """
    body = dict(extra_body or {})
    if api_type == "vl":
        return body or None
    if not disable_thinking:
        return body or None
    if api_type == "reviewer":
        body.setdefault("enable_thinking", False)
    else:
        body.setdefault("thinking", {"type": "disabled"})
    return body or None


def llm_generation(
    messages: List[Dict[str, str]],
    model: str,
    api_type: str = "generator",
    temperature: float = 0.7,
    max_tokens: int = 8192,
    max_continuations: int = 2,
    disable_thinking: Optional[bool] = None,
    images: Optional[List[str]] = None,
    **kwargs
) -> str:
    """
    Generate a response from the LLM.

    Args:
        messages: 对话消息（content 可为 str 或多模态 list）
        model: 模型名称
        api_type: API 类型 ("generator" 或 "reviewer")
        temperature: 温度参数
        max_tokens: 最大 token 数
        max_continuations: 输出被 max_tokens 截断时的自动续写次数
        disable_thinking: 是否关闭模型思考模式；默认读取环境变量 LLM_THINKING
        images: 附加到最后一条 user 消息的图片列表（本地路径或 URL）
    """
    client = get_client(api_type)
    if disable_thinking is None:
        disable_thinking = not _thinking_enabled()

    api_messages = _build_api_messages(messages, images)

    full_content = ""
    current_messages = api_messages

    for attempt in range(max_continuations + 1):
        try:
            call_kwargs = dict(kwargs)
            extra_body = _resolve_extra_body(
                api_type, disable_thinking, call_kwargs.pop("extra_body", None))
            create_args = dict(model=model, messages=current_messages,
                               temperature=temperature, max_tokens=max_tokens,
                               **call_kwargs)
            if extra_body:
                create_args["extra_body"] = extra_body
            response = client.chat.completions.create(**create_args)
        except Exception as e:
            # 续写轮失败时，已获取的内容比整体丢弃更有价值
            if full_content:
                print(f"LLM API error during continuation ({api_type}/{model}): {e}")
                return full_content
            print(f"LLM API error ({api_type}/{model}): {e}")
            raise

        record_usage(api_type, model, getattr(response, "usage", None),
                     extra={"call": "generate"})

        content = response.choices[0].message.content or ""
        full_content += content
        finish_reason = response.choices[0].finish_reason

        # 打印模型隐藏思考内容（若有），便于观察推理过程
        _print_reasoning(response, api_type, model)

        # 未截断，直接返回
        if finish_reason != "length":
            return full_content

        # 推理型模型（如 deepseek-*）思考过程会消耗大量 token，
        # 若 max_tokens 被推理耗尽会导致代码输出被截断
        usage = getattr(response, "usage", None)
        reasoning_tokens = 0
        if usage and getattr(usage, "completion_tokens_details", None):
            reasoning_tokens = getattr(
                usage.completion_tokens_details, "reasoning_tokens", 0
            ) or 0
        print(
            f"⚠️ [llm] 输出被 max_tokens({max_tokens}) 截断 "
            f"(finish_reason=length, reasoning_tokens={reasoning_tokens}, "
            f"content_len={len(content or '')})"
        )

        # 已用完续写次数，返回当前拼接结果
        if attempt >= max_continuations:
            break

        # 构造续写上下文：以上一轮输出末尾为锚点，让模型接着写
        tail = full_content[-3000:]
        current_messages = [
            {"role": "system", "content": "你是一个文本续写器，只负责继续输出。"},
            {"role": "user", "content": (
                "你上一段的输出因为 token 上限被截断，下面是它末尾的内容：\n\n"
                f"```\n{tail}\n```\n\n"
                "请紧接上面末尾的最后一个字符继续输出剩余内容，直到完整结束。要求：\n"
                "1. 不要重复已经输出的任何文字\n"
                "2. 不要输出思考过程、解释或开场白\n"
                "3. 保持原有格式（如 <file path=\"...\"> 标签）完整闭合"
            )}
        ]

    return full_content


def structured_llm_generation(
    messages: List[Dict[str, str]],
    model: str,
    schema: Dict[str, Any],
    api_type: str = "generator",
    temperature: float = 0.3,
    max_tokens: int = 2048,
    disable_thinking: Optional[bool] = None,
    images: Optional[List[str]] = None,
) -> str:
    """
    Generate a structured response from the LLM.
    """
    client = get_client(api_type)
    if disable_thinking is None:
        disable_thinking = not _thinking_enabled()

    # 构建 schema 描述
    schema_desc = json.dumps(schema, ensure_ascii=False, indent=2)
    
    # 添加格式要求
    enhanced_messages = list(messages)
    enhanced_messages.append({
        "role": "user", 
        "content": f"\n\n请以上述信息为基础，直接输出符合以下 JSON Schema 的结果（只输出 JSON，不要有其他内容）:\n{schema_desc}"
    })
    
    api_messages = _build_api_messages(enhanced_messages, images)
    
    try:
        create_args = dict(model=model, messages=api_messages,
                           temperature=temperature, max_tokens=max_tokens)
        extra_body = _resolve_extra_body(api_type, disable_thinking, None)
        if extra_body:
            create_args["extra_body"] = extra_body
        response = client.chat.completions.create(**create_args)
        record_usage(api_type, model, getattr(response, "usage", None),
                     extra={"call": "structured"})
        return response.choices[0].message.content
    except Exception as e:
        print(f"LLM API error ({api_type}/{model}): {e}")
        raise
