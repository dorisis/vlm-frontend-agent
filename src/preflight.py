#!/usr/bin/env python3
"""
API 配置预检：分别验证 generator / reviewer / vl 三个角色的连通性。
用法：
    python3 src/preflight.py            # 使用 .env
    VL_MODEL=qwen3-vl-flash python3 src/preflight.py

每个角色只发一次最小请求（几个 token），花费可忽略。
"""

import os
import sys
import base64

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def load_env(path: str = ".env") -> None:
    """简易 .env 加载（支持引号与注释）"""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            val = val.strip().strip('"').strip("'")
            os.environ.setdefault(key.strip(), val)


# 32x32 纯红 PNG（用于视觉模型连通性测试）
# 注意：qwen3-vl 系列要求图片宽高均 > 10，1x1 像素图会被 400 拒绝
_PIXEL_PNG = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAKklEQVR4nGO4o6FBU8QwasGoBaMW"
    "jFowasGoBaMWjFowasGoBaMWDBULAIahsD2ItTF0AAAAAElFTkSuQmCC"
)


def _check(role: str, model: str, prompt: str, images=None) -> bool:
    from utils.llm import llm_generation

    print(f"\n[{role}] model={model}")
    try:
        out = llm_generation(
            messages=[{"role": "user", "content": prompt}],
            model=model,
            api_type=role,
            temperature=0.0,
            max_tokens=32,
            images=images,
            disable_thinking=True,
        )
        text = (out or "").strip().replace("\n", " ")[:60]
        print(f"  ✅ 连通，返回: {text!r}")
        return True
    except Exception as e:
        msg = str(e)
        print(f"  ❌ 失败: {msg[:300]}")
        low = msg.lower()
        if "401" in msg or "invalid" in low and "key" in low:
            print("     诊断: API Key 无效或未生效（检查是否复制完整、是否已开通该模型）")
        elif "404" in msg or "model" in low and "not" in low:
            print("     诊断: 模型名不存在或无权限（控制台确认真实 model id）")
        elif "403" in msg:
            print("     诊断: 无权限（可能未实名认证 / 未开通该模型 / 地域不对）")
        elif "429" in msg:
            print("     诊断: 限流或额度耗尽（检查免费额度是否到期）")
        elif "connect" in low or "timeout" in low:
            print("     诊断: 网络不通（检查 VL_API_BASE / 代理）")
        return False


def main() -> int:
    load_env(".env")

    gen = os.getenv("GENERATOR_MODEL", "qwen3-coder-plus")
    rev = os.getenv("REVIEWER_MODEL", "qwen3.5-flash")
    vl = os.getenv("VL_MODEL", "qwen3-vl-flash")

    print("=" * 56)
    print("API 配置预检")
    print("=" * 56)
    print(f"GENERATOR_API_BASE = {os.getenv('GENERATOR_API_BASE', '(未设置)')}")
    print(f"REVIEWER_API_BASE  = {os.getenv('REVIEWER_API_BASE', '(未设置)')}")
    print(f"VL_API_BASE        = {os.getenv('VL_API_BASE') or os.getenv('DASHSCOPE_API_BASE') or '(未设置，回退 generator)'}")
    print(f"GENERATOR_MODEL    = {gen}")
    print(f"REVIEWER_MODEL     = {rev}")
    print(f"VL_MODEL           = {vl}")

    results = [
        ("generator", gen, "只回复两个字：正常"),
        ("reviewer", rev, "只回复两个字：正常"),
    ]
    ok_all = True
    for role, model, prompt in results:
        ok_all &= _check(role, model, prompt)

    # 视觉模型：必须能吃图
    ok_all &= _check(
        "vl", vl,
        "这张图片是什么颜色？一个词回答",
        images=[_PIXEL_PNG],
    )

    print("\n" + "=" * 56)
    if ok_all:
        print("✅ 三个角色全部连通，可以开始跑任务")
        print("   试跑: ./run.sh \"$(cat benchmark/i2c/101/brief.md)\" --image benchmark/i2c/101/ui.png")
    else:
        print("❌ 存在失败的配置，请按上方诊断修正 .env 后重试")
    print("=" * 56)
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
