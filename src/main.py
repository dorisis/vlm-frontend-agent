"""
Main entry point for the FrontendGenAgent.
"""

import os
import sys
import argparse
from pathlib import Path

# Add src to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__)))

from agent import FrontendGenAgent


def build_parser() -> argparse.ArgumentParser:
    """Create and return an ArgumentParser."""
    parser = argparse.ArgumentParser(
        description="FrontendGenAgent - Generate frontend projects from natural language"
    )

    parser.add_argument(
        "--model",
        type=str,
        default="gpt-4",
        help="LLM model to use (default: gpt-4)"
    )

    parser.add_argument(
        "--instruction",
        type=str,
        required=True,
        help="Natural language description of the frontend to generate"
    )

    parser.add_argument(
        "--workspace",
        type=str,
        default="workspace",
        help="Directory to save generated code (default: workspace)"
    )

    parser.add_argument(
        "--log-dir",
        type=str,
        default=None,
        help="Directory for logs (default: workspace/logs)"
    )

    parser.add_argument(
        "--max-iter",
        type=int,
        default=5,
        help="Maximum generation iterations (default: 5)"
    )

    parser.add_argument(
        "--temperature",
        type=float,
        default=0.7,
        help="LLM temperature (default: 0.7)"
    )

    parser.add_argument(
        "--max-tokens",
        type=int,
        default=4096,
        help="Maximum tokens for generation (default: 4096)"
    )

    return parser


def main() -> None:
    """Main function."""
    parser = build_parser()
    args = parser.parse_args()

    # Set up log directory
    if args.log_dir is None:
        args.log_dir = os.path.join(args.workspace, "logs")

    # Make paths absolute
    workspace = os.path.abspath(args.workspace)
    log_dir = os.path.abspath(args.log_dir)

    print(f"Initializing FrontendGenAgent...")
    print(f"Model: {args.model}")
    print(f"Instruction: {args.instruction[:100]}...")
    print(f"Workspace: {workspace}")

    # Create agent
    agent = FrontendGenAgent(
        model=args.model,
        workspace_dir=workspace,
        instruction=args.instruction,
        max_iter=args.max_iter,
        log_dir=log_dir,
        temperature=args.temperature,
        max_tokens=args.max_tokens
    )

    # Run agent
    result = agent.run()

    # Print results
    print("\n" + "=" * 50)
    print("Generation Result:")
    print("=" * 50)
    print(f"Success: {result['success']}")
    print(f"Message: {result['message']}")
    print(f"Iterations: {result['iterations']}")
    print(f"Workspace: {result['workspace']}")

    if result['success']:
        print("\nTo run the generated project:")
        print(f"  cd {result['workspace']}")
        print("  npm install")
        print("  npm run dev")


if __name__ == "__main__":
    main()
