#!/bin/bash

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# 加载环境变量（source 方式，支持值中含空格/引号，xargs 方式会截断）
if [ -f .env ]; then
    set -a
    # shellcheck disable=SC1091
    . ./.env
    set +a
fi

PYTHON="${PYTHON:-python3}"
mkdir -p Logs workspace

DATE=$(date +"%Y-%m-%d_%H-%M-%S")
LOG_FILE="Logs/frontend_${DATE}.log"

# 默认模型
# 注意: 默认走 .env 中的 API 配置。
# - Generator: 代码生成模型
# - Reviewer: 代码审查模型
# - VL 模型: 多模态模型（解析 UI 截图 / 看图还原布局），默认同 generator
GENERATOR_MODEL="${GENERATOR_MODEL:-qwen3-coder-plus}"
REVIEWER_MODEL="${REVIEWER_MODEL:-qwen3.8-flash}"
VL_MODEL="${VL_MODEL:-qwen-vl-max}"
# 主模型策略：vlm=多模态模型主写代码（默认，coder 仅兜底）；coder=旧行为
PRIMARY_MODEL="${PRIMARY_MODEL:-vlm}"
# 反馈表示方式（对照实验变量）：structured|judge|diag|raw
FEEDBACK_MODE="${FEEDBACK_MODE:-structured}"

# 解析参数
REQUIREMENT=""
INTERACTIVE=0
SESSION_ID=""
RESUME=0
IMAGE=""

while [[ $# -gt 0 ]]; do
    case $1 in
        -i|--interactive)
            INTERACTIVE=1
            shift
            ;;
        -c|--continue)
            RESUME=1
            shift
            ;;
        -g|--generator)
            GENERATOR_MODEL="$2"
            shift 2
            ;;
        -r|--reviewer)
            REVIEWER_MODEL="$2"
            shift 2
            ;;
        --vl-model)
            VL_MODEL="$2"
            shift 2
            ;;
        --image)
            IMAGE="$2"
            shift 2
            ;;
        --raw-feedback)
            RAW_FEEDBACK=1
            FEEDBACK_MODE="raw"
            shift
            ;;
        --feedback)
            FEEDBACK_MODE="$2"
            shift 2
            ;;
        --primary-model)
            PRIMARY_MODEL="$2"
            shift 2
            ;;
        -s|--session)
            SESSION_ID="$2"
            shift 2
            ;;
        -m|--modify)
            MODIFY="$2"
            shift 2
            ;;
        *)
            REQUIREMENT="$1"
            shift
            ;;
    esac
done

# 继续已有会话
if [ $RESUME -eq 1 ]; then
    if [ -z "$SESSION_ID" ]; then
        echo "继续会话需要指定 -s <session_id>"
        echo ""
        echo "已有会话:"
        ls -1 workspace/*.json 2>/dev/null | xargs -I {} basename {} .json | sed 's/^/  /'
        exit 1
    fi
    echo "继续会话: $SESSION_ID"
    "$PYTHON" -u src/infer.py \
        --generator "$GENERATOR_MODEL" \
        --reviewer "$REVIEWER_MODEL" \
        --vl-model "$VL_MODEL" \
        --primary-model "$PRIMARY_MODEL" \
        --feedback "$FEEDBACK_MODE" \
        --workspace ./workspace \
        --continue \
        --session "$SESSION_ID" \
        --interactive \
        2>&1 | tee "$LOG_FILE"
    exit "${PIPESTATUS[0]}"
fi

# 新建会话
if [ -z "$REQUIREMENT" ] && [ -z "$IMAGE" ]; then
    echo "用法:"
    echo "  新建会话: ./run.sh \"交互说明\" --image UI截图.png"
    echo "  继续对话: ./run.sh -c -s <session_id> [-i]"
    echo ""
    echo "已有会话:"
    ls -1 workspace/*.json 2>/dev/null | xargs -I {} basename {} .json | sed 's/^/  /'
    exit 1
fi

echo "需求: $REQUIREMENT"
echo "UI截图: $IMAGE"
echo "Generator: $GENERATOR_MODEL @ $GENERATOR_API_BASE"
echo "Reviewer: $REVIEWER_MODEL @ $REVIEWER_API_BASE"
echo "VL 模型: $VL_MODEL"
echo ""

# 用数组传参，避免 eval 在需求文本含引号/反引号/空格时拼坏命令
ARGS=("$PYTHON" -u src/infer.py
    --generator "$GENERATOR_MODEL"
    --reviewer "$REVIEWER_MODEL"
    --vl-model "$VL_MODEL"
    --primary-model "$PRIMARY_MODEL"
    --feedback "$FEEDBACK_MODE"
    --workspace ./workspace)

if [ -n "$SESSION_ID" ]; then
    ARGS+=(--session "$SESSION_ID")
fi

if [ -n "$REQUIREMENT" ]; then
    ARGS+=(--instruction "$REQUIREMENT")
fi

if [ -n "$IMAGE" ]; then
    ARGS+=(--image "$IMAGE")
fi

if [ -n "${RAW_FEEDBACK:-}" ]; then
    ARGS+=(--raw-feedback)
fi

if [ -n "${INTERACTION_ITERS:-}" ]; then
    ARGS+=(--interaction-iters "$INTERACTION_ITERS")
fi

if [ $INTERACTIVE -eq 1 ]; then
    ARGS+=(--interactive)
fi

if [ -n "$MODIFY" ]; then
    ARGS+=(--modify "$MODIFY")
fi

"${ARGS[@]}" 2>&1 | tee "$LOG_FILE"
exit "${PIPESTATUS[0]}"
