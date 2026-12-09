#!/usr/bin/env python3
"""FrontendGenAgent 推理脚本"""

import argparse
import sys
import os

# 添加 src 目录到路径
sys.path.insert(0, os.path.join(os.path.dirname(__file__)))

from agent import FrontAgent
from agent.config import VISUAL_SIM_THRESHOLD, VISUAL_SIM_MIN_GAIN


def main():
    parser = argparse.ArgumentParser(
        description="FrontAgent - 前端代码生成（多模态 + 交互闭环 + 条件视觉修复）")
    parser.add_argument("--generator", "-g", default="qwen3-coder-plus", help="Generator 代码模型")
    parser.add_argument("--reviewer", "-r", default="qwen3.8-flash", help="Reviewer 模型")
    parser.add_argument("--vl-model", default=None,
                        help="多模态模型（解析UI截图/看图生成，默认同 generator）")
    parser.add_argument("--image", help="UI 设计截图路径（多模态输入）")
    parser.add_argument("--instruction", "-i", "--requirement", help="交互辅助说明文字")
    parser.add_argument("--workspace", "-w", default="./workspace", help="工作目录")
    parser.add_argument("--interactive", action="store_true", help="交互模式")
    parser.add_argument("--session", "-s", help="会话ID")
    parser.add_argument("--modify", "-m", help="一次性修改指令")
    parser.add_argument("--continue", "-c", dest="resume", action="store_true",
                        help="从已有会话继续（只用于交互）")
    parser.add_argument("--raw-feedback", action="store_true",
                        help="[兼容] 等价于 --feedback raw")
    parser.add_argument("--feedback", default="structured",
                        choices=["raw", "judge", "diag", "structured"],
                        help="反馈表示方式（对照实验变量）："
                             "raw=原始日志 judge=VLM视觉评审 diag=可执行诊断脚本 "
                             "structured=结构化报告+门控+归因（默认）")
    parser.add_argument("--primary-model", default="vlm",
                        choices=["vlm", "coder"],
                        help="代码生成主模型：vlm=多模态模型主写代码、coder 仅兜底（默认）；"
                             "coder=旧行为")
    parser.add_argument("--interaction-iters", type=int, default=None,
                        help="交互闭环迭代上限（默认取配置）")
    parser.add_argument("--visual-threshold", type=float, default=VISUAL_SIM_THRESHOLD,
                        help=f"视觉修复触发阈值：首屏视觉相似度低于该值才触发"
                             f"一次视觉修复（默认 {VISUAL_SIM_THRESHOLD}，"
                             f"也可用 VISUAL_SIM_THRESHOLD 环境变量设置）")
    parser.add_argument("--visual-min-gain", type=float, default=VISUAL_SIM_MIN_GAIN,
                        help=f"视觉修复被接受所需的最小相似度提升（默认 {VISUAL_SIM_MIN_GAIN}，"
                             f"用于过滤噪声级改动；也可用 VISUAL_SIM_MIN_GAIN 环境变量设置）")

    args = parser.parse_args()

    # 恢复已有会话
    if args.resume and args.session:
        session_file = os.path.join(args.workspace, f"{args.session}.json")
        if os.path.exists(session_file):
            agent = FrontAgent.load_session(
                session_file=session_file,
                generator_model=args.generator,
                reviewer_model=args.reviewer,
                workspace_base=args.workspace,
                feedback_mode=args.feedback,
                primary_model=args.primary_model,
                interaction_max_iterations=(args.interaction_iters
                                            if args.interaction_iters is not None else 3),
                visual_sim_threshold=args.visual_threshold,
                visual_sim_min_gain=args.visual_min_gain,
            )
            print(f"已恢复会话: {args.session}")
            print(f"原始需求: {agent.requirement}")
            agent.interactive()
            return
        else:
            print(f"会话文件不存在: {session_file}")
            sys.exit(1)

    # 新建会话
    if not args.instruction and not args.image:
        print("错误: 新建会话需要 --instruction（交互说明）和/或 --image（UI截图）参数")
        print("或使用 -c -s <session_id> 继续已有会话")
        sys.exit(1)

    print(f"Generator: {args.generator}")
    print(f"Reviewer: {args.reviewer}")
    print(f"VL 模型: {args.vl_model or args.generator}")
    print(f"主模型策略: {args.primary_model}")
    print(f"反馈表示: {args.feedback}")
    print(f"UI 截图: {args.image or '无'}")
    print(f"交互说明: {args.instruction or '无'}")
    print()

    # 创建 Agent（前置校验失败时友好退出，而不是中途崩溃）
    try:
        agent = FrontAgent(
            generator_model=args.generator,
            reviewer_model=args.reviewer,
            workspace_base=args.workspace,
            requirement=args.instruction or "",
            session_id=args.session,
            max_steps=6,
            ui_image=args.image,
            vl_model=args.vl_model,
            interaction_max_iterations=(args.interaction_iters
                                        if args.interaction_iters is not None else 3),
            raw_feedback=args.raw_feedback,
            feedback_mode=args.feedback,
            primary_model=args.primary_model,
            visual_sim_threshold=args.visual_threshold,
            visual_sim_min_gain=args.visual_min_gain,
        )
    except ValueError as e:
        print(f"\n❌ 参数校验失败: {e}")
        sys.exit(1)

    # token 用量按会话归集（供成本核算）
    os.environ["FRONTAGENT_SESSION_ID"] = agent.session_id

    # 运行
    result = agent.run()
    
    # 输出结果
    print("\n" + "="*50)
    print("生成结果")
    print("="*50)
    print(f"会话ID: {result['session_id']}")
    print(f"工作目录: {result['workspace']}")
    print(f"文件数: {result['files_count']}")
    print(f"构建成功: {result.get('build_success', '?')}")
    inter = result.get("interaction") or {}
    if inter.get("availability_rate") is not None:
        rate = inter["availability_rate"]
        print(f"交互可用率: {rate:.0%} ({inter.get('passed', 0)}/{inter.get('total', 0)})")
    vis = result.get("visual") or {}
    if vis.get("visual_fix_triggered"):
        pre_sim, post_sim = vis.get("pre_visual_sim"), vis.get("post_visual_sim")
        print(f"视觉修复: 触发=是 接受={vis.get('visual_fix_accepted')} "
              f"相似度 {('%.3f' % pre_sim) if pre_sim is not None else 'N/A'}"
              f" → {('%.3f' % post_sim) if post_sim is not None else 'N/A'}")
    elif vis.get("visual_fix_skip_reason"):
        print(f"视觉修复: 跳过（{vis['visual_fix_skip_reason']}）")
    print("\n生成的文件:")
    for f in result['files']:
        print(f"  - {f}")
    print()
    
    # 保存会话
    session_file = os.path.join(args.workspace, f"{result['session_id']}.json")
    agent.save_session(session_file)
    print(f"会话已保存: {session_file}")
    print("\n查看效果: cd {0} && npm install && npm run dev".format(result['workspace']))
    print("继续对话: ./run.sh -c -s {0} -i".format(result['session_id']))
    
    # 交互模式
    if args.interactive:
        agent.interactive()
    elif args.modify:
        agent.modify(args.modify)
        print("\n修改完成！")


if __name__ == "__main__":
    main()
