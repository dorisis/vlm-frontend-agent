"""
FrontAgent - 多模态前端生成 Agent (核心)
v4: 多模态输入（UI 截图 + 交互说明）、一次性全量生成（布局+交互）、
    Playwright 交互检测闭环、结构化故障反馈、实验数据采集

整体流程：
  UI截图+说明 → ①多模态解析(交互规约) → ②一次性生成(截图+规约→完整项目)
  → ③构建自愈 → ④闭环: build+Playwright检测+故障反馈修复(≤N轮)
  → ⑤实验指标记录
"""

import os
import re
import json
import time
import uuid
from contextlib import contextmanager
from typing import List, Dict, Any, Tuple, Optional

from utils.llm import (llm_generation, structured_llm_generation,
                       parse_json_response, encode_image_to_data_url)
from utils.file_utils import extract_and_write_files, directory_to_dict, ensure_directory

from .config import (DEFAULT_FILES, INTERACTION_MAX_ITERATIONS,
                     INTERACTION_FIX_MODEL, VISUAL_SIM_THRESHOLD,
                     VISUAL_SIM_MIN_GAIN, VISUAL_FIX_SOURCE_FILES,
                     ENABLE_REVIEWER)
from .prompts import (
    REACT_SYSTEM_PROMPT,
    requirement_parser_prompt,
    build_react_modify_prompt,
    # 多模态 + 交互闭环
    SPEC_PARSER_SYSTEM_PROMPT,
    build_spec_parse_prompt,
    ONE_SHOT_SYSTEM_PROMPT,
    build_one_shot_prompt,
    INTERACTION_FIX_SYSTEM_PROMPT,
    build_interaction_fix_prompt,
    build_feedback_repair_prompt,
    VISUAL_REFINE_SYSTEM_PROMPT,
    build_visual_refine_prompt,
)
from .reviewer import CodeReviewer
from utils.types import ReActStep
from utils.session_manager import (
    init_log, append_log, save_session_to_file, load_session_from_file,
    react_history_to_dict, build_react_steps, write_history_to_log,
    get_file_status, generate_default_files,
)
from utils.build_verifier import (
    BuildVerifier, get_history_summary,
)
from utils.interaction_verifier import (
    InteractionVerifier, PreviewServer, build_fault_feedback_text,
)
from utils.visual_metrics import (
    ScreenshotSession, image_similarity, deviation_regions, crop_region,
)
from utils.experiment_logger import ExperimentLogger
from utils.feedback_processor import get_feedback_processor, FEEDBACK_MODES


# 交互闭环修复时读取的相关源码文件
_INTERACTION_SOURCE_FILES = [
    "src/App.jsx", "src/index.css", "package.json",
    "tailwind.config.js", "src/main.jsx",
]

# —— 最佳快照回滚的覆盖范围：根配置文件 + src/** ——
_SNAPSHOT_ROOT_FILES = [
    "package.json", "vite.config.js", "index.html",
    "tailwind.config.js", "postcss.config.js",
]
_SNAPSHOT_EXTS = {".js", ".jsx", ".ts", ".tsx", ".css", ".json", ".mjs"}
_SNAPSHOT_SKIP_DIRS = {"node_modules", "dist", ".git", ".faults"}
# 回滚时不能删的根目录文件（非产物，属于系统/实验数据）
_SNAPSHOT_PROTECTED_ROOT = {
    "interaction_spec.json", "package-lock.json", ".env", ".env.local",
    "README.md", "run.sh",
}


class FrontAgent:
    """ReAct 架构前端生成 Agent（多模态输入 + 交互闭环版）"""

    def __init__(self,
                 generator_model: str,
                 reviewer_model: str,
                 workspace_base: str,
                 requirement: str,
                 session_id: Optional[str] = None,
                 max_steps: int = 6,
                 ui_image: Optional[str] = None,
                 vl_model: Optional[str] = None,
                 interaction_max_iterations: int = INTERACTION_MAX_ITERATIONS,
                 raw_feedback: bool = False,
                 feedback_mode: str = "structured",
                 primary_model: str = "vlm",
                 enable_reviewer: bool = ENABLE_REVIEWER,
                 visual_sim_threshold: float = VISUAL_SIM_THRESHOLD,
                 visual_sim_min_gain: float = VISUAL_SIM_MIN_GAIN):
        """
        Args:
            requirement: 交互辅助说明（多模态输入的文字部分）
            ui_image: UI 设计截图路径（多模态输入的图片部分，None 时降级纯文本）
            vl_model: 多模态模型名（默认同 generator_model）
            interaction_max_iterations: 交互闭环迭代上限
            raw_feedback: 旧版对照开关（等价 feedback_mode="raw"，保留兼容）
            feedback_mode: 反馈表示方式 raw|judge|diag|structured（对照实验变量）
            primary_model: 代码生成主模型 vlm|coder。vlm=多模态模型主写代码、
                           coder 仅作失败回退；coder=旧行为（coder 主、vlm 仅感知）
        """
        self.generator_model = generator_model
        self.reviewer_model = reviewer_model
        self.workspace_base = workspace_base
        self.requirement = requirement
        self.max_steps = max_steps
        self.ui_image = os.path.abspath(ui_image) if ui_image else None
        self.vl_model = vl_model or generator_model
        self.interaction_max_iterations = interaction_max_iterations
        self.raw_feedback = raw_feedback
        # 兼容旧开关：--raw-feedback 等价于 raw 反馈模式
        self.feedback_mode = "raw" if raw_feedback else (feedback_mode or "structured")
        self.primary_model = (primary_model or "vlm").lower()
        # 定向修复用的纯文本模型（故障报告/源码/修复历史全是文本，
        # 用 qwen3-vl-plus 属于纯浪费；可通过 INTERACTION_FIX_MODEL 覆盖）
        self.fix_model = INTERACTION_FIX_MODEL
        # 视觉修复阈值（低于该相似度才触发单轮视觉修复）
        self.visual_sim_threshold = float(visual_sim_threshold)
        # 接受修复所需的最小相似度提升（过滤噪声级"改进"）
        self.visual_sim_min_gain = float(visual_sim_min_gain)
        # Reviewer 默认关闭：每轮都调独立模型打分，收益低、成本高
        self.enable_reviewer = bool(enable_reviewer)

        # —— 启动前置校验：尽早失败，避免跑了几分钟才发现必挂的问题 ——
        if self.ui_image:
            self._preflight_image(self.ui_image)

        self.session_id = session_id or str(uuid.uuid4())[:8]
        self.workspace = os.path.join(self.workspace_base, self.session_id)
        self.parsed = None          # 结构化交互规约（含 interactions）
        self.history: List[ReActStep] = []

        # 实例化依赖（消除全局状态）
        self.verifier = BuildVerifier()
        self.reviewer = None             # 延迟初始化（需要 parsed 结果）
        # 只有 VLM 评审（judge）需要失败截图；structured 模式截图纯属浪费 I/O
        self.interaction_verifier = InteractionVerifier(
            raw_feedback=raw_feedback,
            capture_screenshots=(self.feedback_mode == "judge"))   # 交互校验智能体
        self._fix_history: List[Dict] = []  # 修复历史感知（第③子机制）
        # 文件是否有未构建的改动：避免闭环每轮重复 vite build（约 3-5s/次）
        self._needs_build = True

        # 初始化日志
        self.log_dir = os.path.join(os.path.dirname(self.workspace_base), "Logs")
        self.log_file = os.path.join(self.log_dir, f"{self.session_id}.log")
        init_log(self.log_dir, self.log_file, self.session_id,
                 self.requirement, self.generator_model, len(self.history))

        # 实验数据采集（对照实验的两组指标都从这出）
        self.exp = ExperimentLogger(
            self.log_dir, self.session_id,
            meta={
                "generator_model": generator_model,
                "reviewer_model": reviewer_model,
                "fix_model": self.fix_model,
                "visual_sim_threshold": self.visual_sim_threshold,
                "visual_sim_min_gain": self.visual_sim_min_gain,
                "primary_model": self.primary_model,
                "feedback_mode": self.feedback_mode,
                "vl_model": self.vl_model,
                "ui_image": bool(self.ui_image),
                "raw_feedback": raw_feedback,
                "interaction_iterations": interaction_max_iterations,
                "requirement": requirement[:200],
            })

    def _log(self, message: str, level: str = "INFO", with_time: bool = False) -> None:
        append_log(self.log_file, message, level, with_time)

    # ============================================
    # 启动前置校验（尽早失败，避免中途崩溃）
    # ============================================

    @staticmethod
    def _preflight_image(image_path: str) -> None:
        """校验 UI 截图：存在性 + 可编码格式。失败抛 ValueError（infer 会友好退出）"""
        if not os.path.exists(image_path):
            raise ValueError(f"UI 截图不存在: {image_path}")
        if not os.path.isfile(image_path):
            raise ValueError(f"UI 截图路径不是文件: {image_path}")
        try:
            encode_image_to_data_url(image_path)   # 顺带校验格式与可读性
        except Exception as e:
            raise ValueError(f"UI 截图无法读取（支持 png/jpg/jpeg/webp/gif）: {e}")

    def _preflight_vl_config(self) -> None:
        """视觉配置自检：截图模式下 VL 网关缺失只告警不阻断（可能是多模态 generator）。"""
        if not self.ui_image:
            return
        has_vl_endpoint = any(os.getenv(k) for k in
                              ("VL_API_BASE", "DASHSCOPE_API_BASE"))
        has_vl_key = any(os.getenv(k) for k in
                         ("VL_API_KEY", "DASHSCOPE_API_KEY"))
        if not (has_vl_endpoint or has_vl_key):
            print("  ⚠️ 未配置 VL_API_BASE / DASHSCOPE_API_BASE，"
                  "视觉调用将回退到 generator 网关。")
            print("     若 generator 不是多模态模型，请先配置：")
            print("     VL_API_KEY=...  VL_API_BASE=https://dashscope.aliyuncs.com/compatible-mode/v1")
        vl_name = (self.vl_model or "").lower()
        if not any(tag in vl_name for tag in ("vl", "vision", "gpt-4o", "gemini", "claude")):
            print(f"  ⚠️ VL 模型名 '{self.vl_model}' 看起来不像视觉模型，"
                  f"如遇图片输入报错请改用 qwen-vl-max 等多模态模型。")

    # ============================================
    # 代码生成（主模型优先，辅助模型兜底）
    # ============================================

    def _gen_code(self, system: str, user: str,
                  images: Optional[List[str]] = None,
                  temperature: float = 0.5,
                  max_tokens: int = 32768) -> str:
        """生成代码：主模型优先，失败/空产出时回退辅助模型。

        primary_model="vlm"（默认）：qwen3-vl 带截图主写代码，coder 仅作兜底
        primary_model="coder"      ：旧行为（coder 主写，vlm 只负责感知）
        """
        if self.primary_model == "vlm":
            primary = ("vl", self.vl_model,
                       images if images is not None
                       else ([self.ui_image] if self.ui_image else None))
            fallback = ("generator", self.generator_model, None)
        else:
            primary = ("generator", self.generator_model, None)
            fallback = ("vl", self.vl_model, images)

        last_err = ""
        for tag, (api_type, model, imgs) in (("主模型", primary), ("辅助模型", fallback)):
            try:
                resp = llm_generation(
                    messages=[{"role": "system", "content": system},
                              {"role": "user", "content": user}],
                    model=model, api_type=api_type,
                    temperature=temperature, max_tokens=max_tokens,
                    images=imgs,
                )
                if resp and "<file" in resp:
                    return resp
                last_err = f"{tag} ({model}) 未产出文件块"
                print(f"  ⚠️ {last_err}，尝试下一模型")
            except Exception as e:
                last_err = f"{tag} ({model}) 调用失败: {str(e)[:150]}"
                print(f"  ⚠️ {last_err}，尝试下一模型")
        print(f"  ❌ 代码生成失败: {last_err}")
        self._log(f"代码生成失败: {last_err}", "WARN")
        return ""

    def _fix_code(self, system: str, user: str,
                  temperature: float = 0.2,
                  max_tokens: int = 32768) -> str:
        """交互闭环的定向修复：默认纯文本模型（deepseek-v4-flash）。

        修复输入是结构化故障报告 + 源码 + 修复历史，全是文本，
        没必要付多模态模型的价钱。调用失败时只回退 generator 文本模型，
        不会回落 VLM（保持"修复环节纯文本"这一成本假设成立）。
        """
        candidates: List[str] = []
        for m in (self.fix_model, self.generator_model):
            if m and m not in candidates:
                candidates.append(m)

        last_err = ""
        for model in candidates:
            try:
                resp = llm_generation(
                    messages=[{"role": "system", "content": system},
                              {"role": "user", "content": user}],
                    model=model, api_type="generator",
                    temperature=temperature, max_tokens=max_tokens,
                    images=None,
                )
                if resp and "<file" in resp:
                    return resp
                last_err = f"{model} 未产出文件块"
                print(f"  ⚠️ 修复模型 {last_err}，尝试下一模型")
            except Exception as e:
                last_err = f"{model} 调用失败: {str(e)[:150]}"
                print(f"  ⚠️ 修复模型 {last_err}，尝试下一模型")
        print(f"  ❌ 定向修复失败: {last_err}")
        self._log(f"定向修复失败: {last_err}", "WARN")
        return ""

    # ============================================
    # 源码快照 / 回滚（最佳快照早停用）
    # ============================================

    def _snapshot_sources(self) -> Dict[str, str]:
        """记录可回滚的最小源码快照（根配置 + src/**，不含 node_modules/dist）"""
        snap: Dict[str, str] = {}
        for name in _SNAPSHOT_ROOT_FILES:
            path = os.path.join(self.workspace, name)
            if os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        snap[name] = f.read()
                except (OSError, UnicodeDecodeError):
                    pass

        src_dir = os.path.join(self.workspace, "src")
        for root, dirs, files in os.walk(src_dir):
            dirs[:] = [d for d in dirs if d not in _SNAPSHOT_SKIP_DIRS]
            for fn in files:
                if os.path.splitext(fn)[1].lower() not in _SNAPSHOT_EXTS:
                    continue
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, self.workspace).replace(os.sep, "/")
                try:
                    with open(full, "r", encoding="utf-8") as f:
                        snap[rel] = f.read()
                except (OSError, UnicodeDecodeError):
                    pass
        return snap

    def _restore_sources(self, snapshot: Dict[str, str]) -> None:
        """回滚到快照：写回快照内容，并删除修复过程中新增的 src 源文件"""
        src_dir = os.path.join(self.workspace, "src")
        for root, dirs, files in os.walk(src_dir):
            dirs[:] = [d for d in dirs if d not in _SNAPSHOT_SKIP_DIRS]
            for fn in files:
                if os.path.splitext(fn)[1].lower() not in _SNAPSHOT_EXTS:
                    continue
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, self.workspace).replace(os.sep, "/")
                if rel not in snapshot:
                    try:
                        os.remove(full)
                    except OSError:
                        pass

        for rel, content in snapshot.items():
            target = os.path.join(self.workspace, rel)
            parent = os.path.dirname(target)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(target, "w", encoding="utf-8") as f:
                f.write(content)

        # 根目录新增的源码/配置文件也属于"修复副作用"，一并清掉
        # （只删快照里没有的源码类文件，规范文件与截图/日志不受影响）
        for name in os.listdir(self.workspace):
            full = os.path.join(self.workspace, name)
            if not os.path.isfile(full):
                continue
            if name in snapshot or name in _SNAPSHOT_PROTECTED_ROOT:
                continue
            if os.path.splitext(name)[1].lower() not in _SNAPSHOT_EXTS:
                continue
            try:
                os.remove(full)
            except OSError:
                pass
        self._needs_build = True

    def _snapshot_spec(self) -> Dict[str, Any]:
        """规约深拷贝（检测器会把接地后的选择器回写进 parsed，回滚时需一并还原）"""
        try:
            return json.loads(json.dumps(self.parsed or {}, ensure_ascii=False))
        except (TypeError, ValueError):
            return dict(self.parsed or {})

    def _restore_spec(self, spec: Dict[str, Any]) -> None:
        """回滚规约：内存与 interaction_spec.json 同步还原"""
        if not spec:
            return
        self.parsed = spec
        path = os.path.join(self.workspace, "interaction_spec.json")
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(spec, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # ============================================
    # 会话管理
    # ============================================

    @classmethod
    def load_session(cls, session_file: str, generator_model: str,
                     reviewer_model: str, workspace_base: str,
                     feedback_mode: str = "structured",
                     primary_model: str = "vlm",
                     enable_reviewer: bool = ENABLE_REVIEWER,
                     interaction_max_iterations: int = INTERACTION_MAX_ITERATIONS,
                     visual_sim_threshold: float = VISUAL_SIM_THRESHOLD,
                     visual_sim_min_gain: float = VISUAL_SIM_MIN_GAIN) -> "FrontAgent":
        """从会话文件恢复 Agent"""
        data = load_session_from_file(session_file)

        agent = cls(
            generator_model=generator_model,
            reviewer_model=reviewer_model,
            workspace_base=workspace_base,
            requirement=data["requirement"],
            session_id=data["session_id"],
            max_steps=6,
            ui_image=data.get("ui_image"),
            vl_model=data.get("vl_model"),
            feedback_mode=feedback_mode,
            primary_model=primary_model,
            enable_reviewer=enable_reviewer,
            interaction_max_iterations=interaction_max_iterations,
            visual_sim_threshold=visual_sim_threshold,
            visual_sim_min_gain=visual_sim_min_gain,
        )
        agent.parsed = data.get("parsed")

        if agent.enable_reviewer:
            agent.reviewer = CodeReviewer(
                reviewer_model=agent.reviewer_model,
                workspace=agent.workspace,
                requirement=agent.requirement,
                parsed=agent.parsed,
                history=agent.history,
                log_func=agent._log,
            )

        if "react_history" in data:
            agent.history = build_react_steps(data["react_history"])

        write_history_to_log(agent.log_file, len(agent.history))
        return agent

    def save_session(self, path: str) -> None:
        """保存会话信息"""
        session_data = {
            "session_id": self.session_id,
            "requirement": self.requirement,
            "parsed": self.parsed,
            "workspace": self.workspace,
            "ui_image": self.ui_image,
            "vl_model": self.vl_model,
            "react_history": react_history_to_dict(self.history),
        }
        save_session_to_file(session_data, path)

    # ============================================
    # ① 多模态需求解析 → 结构化交互规约
    # ============================================

    def parse_requirement(self) -> Dict:
        """解析需求（多模态：UI 截图 + 交互说明 → 结构化交互规约）"""
        mode = "多模态(UI截图+说明)" if self.ui_image else "纯文本"
        print(f"\n[解析需求:{mode}] {self.requirement[:50]}...")

        try:
            if self.ui_image:
                self.parsed = self._parse_with_image()
            else:
                self.parsed = self._parse_text_only()

            # 规约关键字段缺失 → 触发二次解析（开题 3.2.1 的格式校验）
            if not self._spec_valid(self.parsed):
                print("  规约关键字段缺失，触发二次解析...")
                retry = (self._parse_with_image() if self.ui_image
                         else self._parse_text_only())
                if self._spec_valid(retry):
                    self.parsed = retry
                elif not self._spec_valid(self.parsed):
                    self.parsed = self._merge_default_spec(self.parsed)
        except Exception as e:
            print(f"  解析失败，使用默认配置: {e}")
            self.parsed = self._merge_default_spec({})

        # 给每条交互分配固定锚点（生成 prompt 与检测器共用同一契约，避免选择器各写各的）
        self._apply_contract_anchors()

        # 规约落盘（后续检测/评估的统一依据）
        spec_path = os.path.join(self.workspace, "interaction_spec.json")
        os.makedirs(self.workspace, exist_ok=True)
        with open(spec_path, "w", encoding="utf-8") as f:
            json.dump(self.parsed, f, ensure_ascii=False, indent=2)

        interactions = self.parsed.get("interactions", [])
        cs = self.parsed.get('color_scheme', 'slate')
        cs_name = cs.get('tailwind_class', cs) if isinstance(cs, dict) else cs
        print(f"  类型: {self.parsed.get('page_type')}, "
              f"风格: {self.parsed.get('style')}, "
              f"配色: {cs_name}, 交互数: {len(interactions)}")
        self._log(f"交互规约解析完成: {len(interactions)} 条交互")

        # 初始化 CodeReviewer（默认关闭，仅消融实验时开启）
        if self.enable_reviewer:
            self.reviewer = CodeReviewer(
                reviewer_model=self.reviewer_model,
                workspace=self.workspace,
                requirement=self.requirement,
                parsed=self.parsed,
                history=self.history,
                log_func=self._log,
            )
        return self.parsed

    def _spec_schema(self) -> Dict:
        return {
            "page_type": "页面类型",
            "style": "设计风格",
            "color_scheme": "主色调名称",
            "primary_color": "主色 HSL 值",
            "primary_fg": "主色前景 HSL 值",
            "layout_summary": "一句话布局结构描述",
            "components": ["组件列表"],
            "interactions": [{
                "id": "唯一标识", "type": "交互类型",
                "description": "描述",
                "trigger_selector": "触发元素选择器",
                "trigger_action": "click/fill/submit",
                "input": {},
                "expected": {"check": "断言类型", "selector": "目标选择器",
                             "value": "预期值", "description": "预期表现"},
            }],
        }

    def _parse_with_image(self) -> Dict:
        """多模态解析：截图 + 说明 → 交互规约"""
        response = structured_llm_generation(
            messages=[
                {"role": "system", "content": SPEC_PARSER_SYSTEM_PROMPT},
                {"role": "user", "content": build_spec_parse_prompt(self.requirement)},
            ],
            model=self.vl_model,
            api_type="vl",
            schema=self._spec_schema(),
            images=[self.ui_image],
            max_tokens=4096,
        )
        return parse_json_response(response)

    def _parse_text_only(self) -> Dict:
        """纯文本降级解析（无截图时）"""
        response = structured_llm_generation(
            messages=[
                {"role": "system", "content": "你是一个前端需求分析师，擅长理解页面需求并提取关键设计参数。"},
                {"role": "user", "content": requirement_parser_prompt.format(requirement=self.requirement)},
            ],
            model=self.generator_model,
            api_type="generator",
            schema=self._spec_schema(),
        )
        return parse_json_response(response)

    @staticmethod
    def _spec_valid(spec: Optional[Dict]) -> bool:
        """规约关键字段校验"""
        if not isinstance(spec, dict):
            return False
        for key in ("page_type", "style", "primary_color"):
            if not spec.get(key):
                return False
        interactions = spec.get("interactions")
        if not isinstance(interactions, list):
            return False
        for it in interactions:
            if not (it.get("id") and it.get("trigger_selector") and it.get("expected")):
                return False
        return True

    @staticmethod
    def _merge_default_spec(spec: Dict) -> Dict:
        """补齐缺失字段（不让解析失败阻塞主流程）"""
        base = {
            "page_type": "landing", "style": "modern",
            "color_scheme": "slate",
            "primary_color": "222.2 47.4% 11.2%",
            "primary_fg": "210 40% 98%",
            "layout_summary": "",
            "components": ["hero", "features", "navbar", "footer"],
            "interactions": [],
        }
        merged = dict(base)
        if isinstance(spec, dict):
            for k, v in spec.items():
                if v not in (None, "", [], {}):
                    merged[k] = v
        # 清理不完整的交互条目（缺 trigger_selector/expected 的无法检测）
        if isinstance(merged.get("interactions"), list):
            merged["interactions"] = [
                it for it in merged["interactions"]
                if isinstance(it, dict) and it.get("id")
                and it.get("trigger_selector") and it.get("expected")
            ]
        return merged

    # ============================================
    # 完成判定 / 观察 / 解析
    # ============================================

    def _is_complete(self) -> bool:
        """检查是否完成"""
        existing, missing = get_file_status(self.workspace)
        if missing:
            return False

        main_path = os.path.join(self.workspace, "src/main.jsx")
        if os.path.exists(main_path):
            with open(main_path, 'r') as f:
                if "createRoot" not in f.read():
                    return False

        app_path = os.path.join(self.workspace, "src/App.jsx")
        if os.path.exists(app_path):
            with open(app_path, 'r') as f:
                content = f.read()
                if len(content) < 200 or "return" not in content:
                    return False
                if "className=" not in content and "function " not in content.lower():
                    return False

        return True

    def _parse_react_output(self, output: str) -> Tuple[str, str, List[str]]:
        """解析 ReAct 输出"""
        thought = action = ""
        files = []

        if "<thought>" in output:
            start = output.find("<thought>") + len("<thought>")
            end = output.find("</thought>")
            if end > start:
                thought = output[start:end].strip()

        if "<action>" in output:
            start = output.find("<action>") + len("<action>")
            end = output.find("</action>")
            if end > start:
                action = output[start:end].strip()

        files = extract_and_write_files(output, self.workspace)
        return thought, action, files

    def generate_initial_code(self) -> List[str]:
        """一次性全量生成：截图 + 交互规约 → 完整项目（静态布局 + 交互逻辑）"""
        interactions = (self.parsed or {}).get("interactions", [])
        print(f"\n{'='*20} 一次性生成: 静态布局 + {len(interactions)} 条交互 {'='*20}")

        prompt = build_one_shot_prompt(self.parsed or {}, self.requirement)
        response = self._gen_code(
            ONE_SHOT_SYSTEM_PROMPT, prompt,
            images=[self.ui_image] if self.ui_image else None,
            temperature=0.5, max_tokens=32768)
        if not response:
            print("  [生成] 主/辅模型均未产出代码，使用默认模板兜底")
            self._log("一次性生成未产出代码，使用默认模板", "WARN")
            generate_default_files(self.workspace)
            self._needs_build = True
            return []

        thought, action, files = self._parse_react_output(response)
        print(f"[Thought] {thought[:200]}")
        print(f"[Action] {action}")
        if not files:
            print("  [生成] ⚠️ 未解析到文件块（可能被 max_tokens 截断），使用默认模板兜底")
            generate_default_files(self.workspace)
        self._needs_build = True
        self.history.append(ReActStep(
            thought=thought, action=action or "一次性生成",
            files_generated=files,
            observation=f"一次性生成: {len(interactions)} 条交互规约，"
                        f"修改 {len(files)} 个文件",
        ))
        self.exp.log_iteration(0, files)
        return files

    def _ensure_router_wrapper(self) -> None:
        """保证 Router 上下文唯一：main.jsx 包一层，App.jsx 不再自带 Router。

        历史问题：生成代码用 useNavigate 但入口没有 Router → 首屏白屏；
        另一种情况是 App 自己渲染 <Router>，若 main 再包一层会嵌套 Router 直接崩。
        """
        main_path = os.path.join(self.workspace, "src/main.jsx")
        app_path = os.path.join(self.workspace, "src/App.jsx")
        if not os.path.exists(main_path):
            return
        try:
            with open(main_path, encoding="utf-8") as f:
                main = f.read()
            app = ""
            if os.path.exists(app_path):
                with open(app_path, encoding="utf-8") as f:
                    app = f.read()
        except OSError:
            return

        app_has_router = bool(re.search(
            r"<(BrowserRouter|HashRouter|MemoryRouter|Router|RouterProvider)\b", app))
        wrapped_re = re.compile(
            r"<BrowserRouter>\s*(<App\b[^>]*/>)\s*</BrowserRouter>", re.S)
        app_tag = re.search(r"<App\b[^>]*/>", main)

        if app_has_router and wrapped_re.search(main):
            # App 自带 Router → 去掉 main 的包裹，避免嵌套 Router 崩溃
            main = wrapped_re.sub(r"\1", main)
            self._log("检测到 App 自带 Router，已移除 main.jsx 的 BrowserRouter 包裹", "WARN")
        elif not app_has_router and app_tag and not wrapped_re.search(main):
            # App 没有 Router → 在 main 里包一层，保证 useNavigate 等 Hook 有上下文
            needs_import = "from 'react-router-dom'" not in main
            main = main.replace(app_tag.group(0),
                                f"<BrowserRouter>{app_tag.group(0)}</BrowserRouter>", 1)
            if needs_import:
                main = main.replace(
                    "import App from",
                    "import { BrowserRouter } from 'react-router-dom'\nimport App from", 1)
            self._log("已在 main.jsx 中用 BrowserRouter 包裹 App")
        else:
            return

        try:
            with open(main_path, "w", encoding="utf-8") as f:
                f.write(main)
            self._needs_build = True
        except OSError as e:
            self._log(f"main.jsx 路由包裹写入失败: {e}", "WARN")

    # ============================================
    # 契约锚点 / 文件读取
    # ============================================

    def _apply_contract_anchors(self) -> None:
        """为每条交互分配固定的 data-testid 锚点。

        一次性生成按这批锚点写代码，检测器按同一批锚点定位，避免"规约写一套
        选择器、代码实现另一套"造成的 element_absent 假故障。
        """
        for it in (self.parsed or {}).get("interactions", []):
            it_id = str(it.get("id") or "").strip()
            if not it_id:
                continue
            safe = re.sub(r"[^a-zA-Z0-9_-]", "-", it_id)
            it["data_testid"] = f"act-{safe}"
            it["panel_testid"] = f"panel-{safe}"

    def _read_current_files(self, names: List[str]) -> Dict[str, str]:
        current = {}
        for fname in names:
            fpath = os.path.join(self.workspace, fname)
            if os.path.exists(fpath):
                with open(fpath, 'r', encoding='utf-8') as f:
                    current[fname] = f.read()
        return current

    # ============================================
    # ④ 交互闭环：build → Playwright 检测 → 故障修复
    # ============================================

    def _ensure_package_scripts(self) -> None:
        """补齐 package.json 必要脚本与依赖（防止 LLM 生成遗漏导致后续必挂）。

        - 缺 preview 脚本 → InteractionVerifier 的 vite preview 无法启动，
          所有交互用例会被误判为 timeout 故障（污染实验数据）
        - 缺 react-router-dom → 生成代码一旦使用路由就构建失败
        """
        pkg_path = os.path.join(self.workspace, "package.json")
        if not os.path.exists(pkg_path):
            return
        try:
            with open(pkg_path, 'r', encoding='utf-8') as f:
                pkg = json.load(f)
            if not isinstance(pkg, dict):
                return
        except Exception:
            return   # JSON 非法交给 verify_npm 用默认模板覆盖

        changed = False
        scripts = pkg.setdefault("scripts", {})
        for name, cmd in (("dev", "vite"), ("build", "vite build"),
                          ("preview", "vite preview")):
            if name not in scripts:
                scripts[name] = cmd
                changed = True

        deps = pkg.setdefault("dependencies", {})
        dev_deps = pkg.setdefault("devDependencies", {})
        if "react-router-dom" not in deps and "react-router-dom" not in dev_deps:
            deps["react-router-dom"] = "^6.22.0"
            changed = True

        # 构建工具链必须存在：LLM 重写 package.json 时经常整段删掉 devDependencies，
        # npm install 仍会"成功"，但 vite 不存在，后续 build/preview 全挂
        # （bench-104 实测：package.json 只剩 dependencies，npm run build 报 vite: not found）
        for name, version in (("vite", "^5.1.0"),
                              ("@vitejs/plugin-react", "^4.2.1"),
                              ("tailwindcss", "^3.4.1"),
                              ("postcss", "^8.4.33"),
                              ("autoprefixer", "^10.4.17"),
                              ("clsx", "^2.1.0"),
                              ("tailwind-merge", "^2.2.0")):
            if name not in deps and name not in dev_deps:
                dev_deps[name] = version
                changed = True

        # 图标库/路由在生成代码里几乎必用，缺了会在构建期才报 unresolved import
        for name, version in (("lucide-react", "^0.379.0"),):
            if name not in deps and name not in dev_deps:
                deps[name] = version
                changed = True

        if changed:
            try:
                with open(pkg_path, 'w', encoding='utf-8') as f:
                    json.dump(pkg, f, ensure_ascii=False, indent=2)
                print("  [补丁] package.json 已补齐缺失的 scripts/依赖")
            except Exception as e:
                print(f"  [补丁] package.json 写入失败: {e}")

    def _build_and_fix(self, max_fix_attempts: int = 3) -> bool:
        """npm build 验证 + 编译级自动修复（复用 BuildVerifier）

        Args:
            max_fix_attempts: 构建自愈次数上限。视觉修复阶段只允许 1 次，
                              避免一次视觉实验烧掉多次 LLM 修复调用。
        """
        self._ensure_package_scripts()
        self._needs_build = False
        success, error_msg = self.verifier.verify_npm(self.workspace)
        if not success:
            self._needs_build = True
        fix_attempts = 0
        while not success and fix_attempts < max(1, int(max_fix_attempts)):
            fix_attempts += 1
            fix_success, fix_error = self.verifier.auto_fix(
                self.workspace, self.requirement, error_msg,
                self.history, self.generator_model, attempt=fix_attempts)
            self._needs_build = True
            if fix_success:
                success = True
                self._needs_build = False
            elif fix_error.startswith("[GIVE_UP]"):
                break
            else:
                error_msg = fix_error
        return success

    def interaction_loop(self) -> Dict[str, Any]:
        """交互闭环：全量基准验证 → 增量重验 → 最佳快照回滚 + 无进展早停

        轮次语义（上限 interaction_max_iterations，默认 3）：
          第 1 轮  全量验证，作为第 0 轮基准（记录 best_pass / best_snapshot）
          第 N 轮  先只重验上一轮失败用例（增量重验）；
                   若这些用例全过或已到最后一轮，再跑一次全量回归并以其为准。
        每轮比对最佳通过数：
          全部通过 → 更新快照并结束
          有改善   → 更新快照与基准，继续下一轮
          无改善/回归 → 回滚到最佳快照，记录 no_improvement_rollback 并早停
        """
        interactions = (self.parsed or {}).get("interactions", [])
        if not interactions:
            return {"skipped": True, "availability_rate": None}

        total_count = len(interactions)
        max_rounds = max(1, int(self.interaction_max_iterations))
        loop_t0 = time.time()

        outcomes: Dict[str, bool] = {}          # 用例 id → 是否通过（增量轮只更新子集）
        failed_ids: List[str] = []
        best_pass = -1
        best_snapshot: Dict[str, str] = {}
        best_spec: Dict[str, Any] = {}
        best_outcomes: Dict[str, bool] = {}
        best_metrics: Dict[str, Any] = {}
        round_durations: List[float] = []
        retest_total = 0
        flaky_total = 0
        last_result = None
        stopped_reason = ""
        rolled_back = False
        rounds_used = 0

        for it in range(1, max_rounds + 1):
            rounds_used = it
            round_t0 = time.time()
            print(f"\n{'='*20} 交互闭环 第 {it}/{max_rounds} 轮 {'='*20}")

            # 1. 构建保证 dist 最新（源码没改动时复用上次产物，省一次 build）
            if self._needs_build:
                build_ok = self._build_and_fix()
            else:
                build_ok = True
                print("  [1/2] 源码无改动，复用上次构建产物")
            self.exp.log_build(it, build_ok)
            if not build_ok:
                print("  ⚠️ 编译未通过，闭环无法继续")
                stopped_reason = "build_failed"
                if best_snapshot:
                    self._restore_sources(best_snapshot)
                    self._restore_spec(best_spec)
                    outcomes = dict(best_outcomes)
                    rolled_back = True
                    stopped_reason = "build_failed_rollback"
                    print("  ↩️ 已回滚到最佳快照")
                self.exp.log("loop_stop", reason=stopped_reason, round=it,
                             rolled_back=rolled_back)
                break

            # 2. 检测：第 1 轮全量，后续只重验上一轮失败的用例
            full_run = (it == 1)
            result = self.interaction_verifier.verify(
                self.workspace, self.parsed,
                only_ids=None if full_run else list(failed_ids))
            last_result = result
            retest_total += getattr(result, "retest_triggered", 0)
            flaky_total += len(result.flaky_cases)
            self._flush_grounded_spec()

            verify_duration = time.time() - round_t0
            self.exp.log_interaction(it, result.to_dict(),
                                     duration=verify_duration, full=full_run)
            print("  " + build_fault_feedback_text(result).replace("\n", "\n  "))

            if result.skipped:
                stopped_reason = result.skip_reason or "skipped"
                break

            outcomes.update(result.case_outcomes)
            tentative = sum(1 for ok in outcomes.values() if ok)

            # 增量轮必须全量回归确认的三种情况：
            #   ① 上轮失败用例全过（要确认没引入无关回归）
            #   ② 已到最后一轮（要给最终指标一个全量口径）
            #   ③ 增量结果会刷新历史最佳（否则增量只重验失败用例，
            #      可能掩盖"原本通过的用例被改坏了"，把虚高通过数写进最佳快照）
            need_full = (not full_run) and (
                result.failed == 0 or it == max_rounds or tentative > best_pass)
            if need_full:
                if tentative > best_pass:
                    why = "增量结果将成为新最佳"
                elif result.failed == 0:
                    why = "增量重验已收敛"
                else:
                    why = "已到最后一轮"
                print(f"  [回归] {why}，执行全量回归确认无无关回归")
                reg_t0 = time.time()
                full = self.interaction_verifier.verify(self.workspace, self.parsed)
                last_result = full
                result = full
                retest_total += getattr(full, "retest_triggered", 0)
                flaky_total += len(full.flaky_cases)
                outcomes.update(full.case_outcomes)
                reg_duration = time.time() - reg_t0
                verify_duration += reg_duration
                self.exp.log_interaction(it, full.to_dict(),
                                         duration=reg_duration, full=True,
                                         phase="regression")
                print("  " + build_fault_feedback_text(full).replace("\n", "\n  "))
                if full.skipped:
                    print("  ⚠️ 全量回归被跳过（环境问题），闭环终止")
                    stopped_reason = full.skip_reason or "skipped"
                    break

            round_durations.append(round(verify_duration, 1))
            current_pass = sum(1 for ok in outcomes.values() if ok)
            if len(outcomes) < total_count:
                print(f"  ⚠️ 结果只覆盖 {len(outcomes)}/{total_count} 条用例，"
                      f"未执行部分按失败计")
            print(f"  📊 本轮通过 {current_pass}/{total_count}"
                  f"（历史最佳 {max(best_pass, 0)}）")

            # 3. 收敛 / 刷新最佳快照 / 无进展早停
            if current_pass >= total_count:
                best_pass = current_pass
                best_snapshot = self._snapshot_sources()
                best_spec = self._snapshot_spec()
                best_outcomes = dict(outcomes)
                best_metrics = self._round_metrics(result)
                stopped_reason = "all_passed"
                print("  ✅ 全部交互用例通过，闭环收敛")
                break

            if current_pass > best_pass:
                best_pass = current_pass
                best_snapshot = self._snapshot_sources()
                best_spec = self._snapshot_spec()
                best_outcomes = dict(outcomes)
                best_metrics = self._round_metrics(result)
                failed_ids = [k for k, ok in outcomes.items() if not ok]
                if it == max_rounds:
                    stopped_reason = "max_rounds"
                    print("  ⚠️ 达到迭代上限，停止修复")
                    break
            else:
                print(f"  ⛔ 通过数 {current_pass} 未超过历史最佳 {best_pass}，"
                      f"判定无进展，提前停止闭环")
                if best_snapshot:
                    self._restore_sources(best_snapshot)
                    self._restore_spec(best_spec)
                    outcomes = dict(best_outcomes)
                    rolled_back = True
                    print("  ↩️ 已回滚到最佳快照源码")
                stopped_reason = "no_improvement_rollback"
                self.exp.log("loop_stop", reason=stopped_reason, round=it,
                             pass_count=current_pass, best_pass=best_pass,
                             rolled_back=rolled_back)
                break

            # 4. 故障报告回灌 → 定向修复（纯文本模型）
            fixed = self._fix_interactions(result, iteration=it)
            self.exp.log_iteration(it, fixed)
            if not fixed:
                print("  ⚠️ 修复未产出文件变更，提前终止闭环")
                stopped_reason = "fix_no_output"
                break
            self._needs_build = True

        self.interaction_verifier.close()
        loop_duration = round(time.time() - loop_t0, 1)
        if last_result is None:
            return {"skipped": True, "availability_rate": None}

        if best_pass < 0:
            # 一轮验证都没完成（如 Playwright 不可用），按最后一次结果如实上报
            best_pass = 0 if last_result.skipped else last_result.passed
            best_metrics = self._round_metrics(last_result)

        summary = {
            "skipped": last_result.skipped,
            "availability_rate": (best_pass / total_count) if total_count else 0.0,
            "passed": best_pass,
            "total": total_count,
            "faults": max(total_count - best_pass, 0),
            # 选择器断言不成立、但观测到真实效果的用例（软通过，可审计）
            "soft_passed": best_metrics.get("soft_passed", 0),
            # —— 创新点指标：假阳性故障占比的分母数据 ——
            "false_positives_dropped": flaky_total,
            "attribution_distribution": best_metrics.get(
                "attribution_distribution", {}),
            # —— 成本 / 收敛指标 ——
            "rounds_used": rounds_used,
            "round_durations": round_durations,
            "loop_duration": loop_duration,
            "stopped_reason": stopped_reason or "max_rounds",
            "rolled_back": rolled_back,
            "retest_triggered": retest_total,
        }
        self.exp.log("loop_finish", iteration=rounds_used, **summary)
        print(f"\n[闭环] 轮次 {rounds_used}/{max_rounds} | 停止原因 {summary['stopped_reason']}"
              f" | 回滚 {'是' if rolled_back else '否'} | 复测 {retest_total} 次"
              f" | 耗时 {loop_duration}s")
        return summary

    def _flush_grounded_spec(self) -> None:
        """接地后的选择器回写规约：下一轮检测/修复都基于真实存在的入口，
        避免每轮都在追一个"从来没存在过"的选择器"""
        grounded = [x for x in self.parsed.get("interactions", [])
                    if x.get("grounded_by")]
        if not grounded:
            return
        spec_path = os.path.join(self.workspace, "interaction_spec.json")
        try:
            with open(spec_path, "w", encoding="utf-8") as f:
                json.dump(self.parsed, f, ensure_ascii=False, indent=2)
            print(f"  [接地] {len(grounded)} 条触发选择器已按页面实际元素回写规约")
        except OSError as e:
            print(f"  [接地] 规约回写失败: {e}")

    def _round_metrics(self, result) -> Dict[str, Any]:
        """提取单轮结果中需要随最佳快照一起上报的指标"""
        return {
            "soft_passed": getattr(result, "soft_passed", 0),
            "attribution_distribution": self._attr_distribution(result),
        }

    # ============================================
    # 视觉修复闭环（单轮，条件触发）
    # ============================================

    @contextmanager
    def _preview_server(self):
        """临时启动 vite preview 供截图使用，退出时关闭"""
        server = PreviewServer(self.workspace, self._log)
        if not server.start():
            raise RuntimeError("vite preview 启动失败")
        try:
            yield server.url
        finally:
            server.stop()

    def _shoot_first_screen(self, shots, shot_path: str) -> Tuple[str, bool]:
        """用已有截图会话采集一次首屏（每次单独起 preview + 干净 context）"""
        with self._preview_server() as url:
            return shots.shoot(url, shot_path)

    def _gen_visual_code(self, system: str, user: str,
                         images: List[str],
                         temperature: float = 0.3,
                         max_tokens: int = 32768) -> str:
        """视觉修复：双图（目标设计图 + 当前渲染截图）交给多模态模型；
        调用失败时回退纯文本模型（无图，仅凭 prompt 与源码）"""
        try:
            resp = llm_generation(
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
                model=self.vl_model, api_type="vl",
                temperature=temperature, max_tokens=max_tokens,
                images=images,
            )
            if resp and "<file" in resp:
                return resp
            print(f"  ⚠️ 视觉模型 {self.vl_model} 未产出文件块，回退文本模型")
        except Exception as e:
            print(f"  ⚠️ 视觉模型 {self.vl_model} 调用失败: {str(e)[:120]}，回退文本模型")
        return self._fix_code(system, user, temperature=temperature,
                              max_tokens=max_tokens)

    def visual_refinement(self, interaction_summary: Dict[str, Any]) -> Dict[str, Any]:
        """交互闭环稳定后的单轮视觉修复（条件触发 + 安全门禁 + 自动回滚）

        流程：
          首屏截图 → 视觉相似度 → 低于阈值才修复（最多 1 轮）
          → 构建（最多 1 次自愈）+ 全量交互回归 + 复算相似度
          → 构建成功 且 通过数不降 且 相似度提升超过 min_gain ⇒ 接受；否则回滚

        资源复用：整个流程只启动一次 Chromium（ScreenshotSession），
        修复前后各采一张；preview 因 dist 变化仍需二次启动。
        """
        meta: Dict[str, Any] = {
            "visual_fix_triggered": False,
            "pre_visual_sim": None,
            "post_visual_sim": None,
            "visual_fix_accepted": False,
            "visual_fix_skip_reason": "",
            "visual_fix_rollback_reason": "",
            "visual_pre_shot": "",
            "visual_post_shot": "",
            # 偏差定位：只改这一块，避免整页重写把已对齐的部分改坏
            "visual_region": "",
            "visual_region_bbox": [],
            "visual_region_area": None,
            "visual_region_design_hex": "",
            "visual_region_render_hex": "",
            "visual_sim_min_gain": self.visual_sim_min_gain,
            "pre_visual_pass_count": interaction_summary.get("passed"),
            "post_visual_pass_count": None,
        }

        if not self.ui_image:
            meta["visual_fix_skip_reason"] = "无目标设计图"
            return meta
        if interaction_summary.get("skipped"):
            meta["visual_fix_skip_reason"] = "交互检测被跳过，无稳定基线"
            return meta

        # 0. 构建产物必须是最新的（此阶段只允许 1 次构建自愈，控制成本）
        if self._needs_build and not self._build_and_fix(max_fix_attempts=1):
            meta["visual_fix_skip_reason"] = "构建失败"
            return meta

        try:
            shots = ScreenshotSession()
            shots.__enter__()
        except Exception as e:
            meta["visual_fix_skip_reason"] = f"截图环境不可用: {str(e)[:120]}"
            return meta
        try:
            return self._visual_refine_once(shots, interaction_summary, meta)
        finally:
            shots.__exit__(None, None, None)

    def _visual_refine_once(self, shots, interaction_summary: Dict[str, Any],
                            meta: Dict[str, Any]) -> Dict[str, Any]:
        """视觉修复主体：采集 → 相似度 → 修复 → 门禁 → 回滚"""
        interactions = (self.parsed or {}).get("interactions", []) or []
        total_count = len(interactions)
        threshold = self.visual_sim_threshold
        shot_dir = os.path.join(self.workspace, ".visual")
        pre_shot = os.path.join(shot_dir, "pre_visual.png")
        post_shot = os.path.join(shot_dir, "post_visual.png")

        try:
            _, blank = self._shoot_first_screen(shots, pre_shot)
        except Exception as e:
            meta["visual_fix_skip_reason"] = f"首屏截图失败: {str(e)[:120]}"
            return meta
        if blank:
            # 白屏的视觉分不可信（白底 vs 浅色设计图会虚高）
            meta["visual_fix_skip_reason"] = "页面白屏，视觉分不可信"
            return meta
        meta["visual_pre_shot"] = pre_shot

        try:
            pre_sim = image_similarity(self.ui_image, pre_shot)["score"]
        except Exception as e:
            meta["visual_fix_skip_reason"] = f"相似度计算失败: {str(e)[:120]}"
            return meta
        meta["pre_visual_sim"] = pre_sim
        print(f"\n[视觉修复] 首屏视觉相似度 {pre_sim:.3f}（阈值 {threshold:.2f}）")
        if pre_sim >= threshold:
            meta["visual_fix_skip_reason"] = "相似度已达阈值"
            print("  跳过：视觉相似度已达标")
            self.exp.log("visual_skip", pre_visual_sim=pre_sim,
                         threshold=threshold, reason="reached_threshold")
            return meta

        # 1. 保存回滚点（源码快照 + 规约快照 + 当时的交互通过数）
        meta["visual_fix_triggered"] = True
        pre_snapshot = self._snapshot_sources()
        pre_spec = self._snapshot_spec()
        pre_pass = int(interaction_summary.get("passed") or 0)
        meta["pre_visual_pass_count"] = pre_pass

        current_files = self._read_current_files(VISUAL_FIX_SOURCE_FILES)
        if not current_files:
            meta["visual_fix_triggered"] = False
            meta["visual_fix_skip_reason"] = "无核心源码文件可修复"
            return meta

        # 2. 偏差定位：只修像素差异最大的区块（整页重写会改坏已对齐的部分）
        region = None
        region_images: List[str] = []
        try:
            region = deviation_regions(self.ui_image, pre_shot)
            design_crop = os.path.join(shot_dir, "region_design.png")
            render_crop = os.path.join(shot_dir, "region_render.png")
            crop_region(self.ui_image, design_crop, region["bbox"])
            crop_region(pre_shot, render_crop, region["bbox"])
            region_images = [design_crop, render_crop]
            meta["visual_region"] = region["label"]
            meta["visual_region_bbox"] = region["bbox"]
            meta["visual_region_area"] = region["area"]
            d_hex = "#%02X%02X%02X" % tuple(region.get("design_rgb", (0, 0, 0)))
            r_hex = "#%02X%02X%02X" % tuple(region.get("render_rgb", (0, 0, 0)))
            meta["visual_region_design_hex"] = d_hex
            meta["visual_region_render_hex"] = r_hex
            x0, y0, x1, y1 = region["bbox"]
            print(f"  [定位] 偏差最大区块：{region['label']} "
                  f"(横 {x0:.0%}-{x1:.0%} / 纵 {y0:.0%}-{y1:.0%}，"
                  f"面积 {region['area']:.0%}，偏差 {region['score']:.2f}，"
                  f"色 {d_hex} vs {r_hex})")
        except Exception as e:
            print(f"  ⚠️ 区块定位失败，退回整页对比: {str(e)[:100]}")

        # 3. 双图（+ 局部放大）对比修复
        prompt = build_visual_refine_prompt(current_files, pre_sim, threshold, region)
        response = self._gen_visual_code(
            VISUAL_REFINE_SYSTEM_PROMPT, prompt,
            images=[self.ui_image, pre_shot] + region_images)
        if not response:
            meta["visual_fix_rollback_reason"] = "视觉修复未产出代码"
            print("  ⚠️ 视觉修复未产出代码，保持原实现")
            self.exp.log("visual_refine", **meta)
            return meta

        thought, action, files = self._parse_react_output(response)
        print(f"  [视觉修复] {action or '视觉调整'}，修改 {len(files)} 个文件")
        if not files:
            meta["visual_fix_rollback_reason"] = "未解析到文件块"
            self.exp.log("visual_refine", **meta)
            return meta
        self._needs_build = True

        # 3. 安全门禁：构建（最多 1 次自愈）→ 复算相似度 → 全量交互回归
        build_ok = self._build_and_fix(max_fix_attempts=1)
        post_sim, post_pass = None, None
        if build_ok:
            try:
                _, blank2 = self._shoot_first_screen(shots, post_shot)
                if not blank2:
                    post_sim = image_similarity(self.ui_image, post_shot)["score"]
                    meta["visual_post_shot"] = post_shot
            except Exception as e:
                print(f"  ⚠️ 修复后截图失败: {str(e)[:120]}")

            # 截图会话先释放：Playwright 同步 API 不支持同线程嵌套，
            # 否则检测器 _ensure_browser 会失败并把回归误判为 skipped
            shots.close()

            if post_sim is not None:
                reg = self.interaction_verifier.verify(self.workspace, self.parsed)
                if reg.skipped:
                    meta["visual_fix_rollback_reason"] = "修复后全量回归被跳过"
                else:
                    post_pass = reg.passed
                    meta["post_visual_pass_count"] = post_pass
                    self.exp.log("visual_verify", passed=reg.passed,
                                 total=reg.total, faults=reg.failed,
                                 attribution_distribution=self._attr_distribution(reg),
                                 retest_triggered=getattr(reg, "retest_triggered", 0))

        meta["post_visual_sim"] = post_sim
        min_gain = self.visual_sim_min_gain
        # 硬门槛：提升幅度必须超过噪声（+0.001 默认），避免把噪声改动固化进代码
        accepted = (build_ok and post_sim is not None and post_pass is not None
                    and post_pass >= pre_pass and post_sim > pre_sim + min_gain)

        if not accepted:
            reasons = []
            if not build_ok:
                reasons.append("构建失败")
            if post_sim is None:
                reasons.append("修复后截图/相似度不可用")
            if post_pass is None:
                reasons.append("交互回归未执行")
            elif post_pass < pre_pass:
                reasons.append(f"交互通过数下降 {pre_pass}→{post_pass}")
            if post_sim is not None and post_sim <= pre_sim + min_gain:
                reasons.append(f"视觉相似度提升不足 {pre_sim:.4f}→{post_sim:.4f}"
                               f"（需 >{min_gain:g}）")
            meta["visual_fix_rollback_reason"] = "；".join(reasons) or "未满足接受条件"
            self._restore_sources(pre_snapshot)
            self._restore_spec(pre_spec)
            self._needs_build = True
            print(f"  ⛔ 视觉修复未通过门禁（{meta['visual_fix_rollback_reason']}），"
                  f"已回滚到修复前源码")
            self._log(f"视觉修复回滚: {meta['visual_fix_rollback_reason']}", "WARN")
        else:
            meta["visual_fix_accepted"] = True
            # 接受后交互指标以回归结果为准（避免上报旧快照的更低通过数）
            interaction_summary.update({
                "passed": post_pass,
                "total": total_count,
                "availability_rate": (post_pass / total_count) if total_count else 0.0,
                "faults": max(total_count - post_pass, 0),
                "attribution_distribution": self._attr_distribution(reg),
            })
            self.history.append(ReActStep(
                thought=thought, action=action or "视觉修复",
                files_generated=files,
                observation=f"视觉修复: 相似度 {pre_sim:.3f}→{post_sim:.3f}，"
                            f"交互通过 {pre_pass}→{post_pass}",
            ))
            print(f"  ✅ 视觉修复接受：相似度 {pre_sim:.3f} → {post_sim:.3f}，"
                  f"交互通过 {pre_pass} → {post_pass}")

        self.exp.log("visual_refine", **meta)
        return meta

    @staticmethod
    def _attr_distribution(result) -> Dict[str, int]:
        """统计根因归因分布（写入实验日志，供故障类型分布指标）"""
        dist: Dict[str, int] = {}
        for r in result.reports:
            a = r.get("attribution", "unknown")
            dist[a] = dist.get(a, 0) + 1
        return dist

    def _fix_interactions(self, result, iteration: int) -> List[str]:
        """按当前反馈表示方式加工故障信息，再定向修复。

        对照实验变量 feedback_mode：
          raw        → 原始浏览器日志直接回灌（对照组）
          judge      → VLM 看故障截图给自然语言评审（多级视觉反馈范式）
          diag       → 模型生成诊断脚本 → 真实执行 → 结构化观测
          structured → 规约驱动结构化报告 + 置信度门控 + 根因归因（本课题方案）
        """
        reports = result.reports
        if not reports:
            return []

        # 1. 反馈表示加工（核心实验变量）
        processor = get_feedback_processor(self.feedback_mode)
        fb = processor.process(result, self.parsed or {}, self.workspace,
                               self.vl_model, self.generator_model, self._log)
        self.exp.log("feedback", iteration=iteration, mode=fb["mode"], **fb["meta"])

        # 2. 组装修复 prompt（D 组走结构化专用 prompt，A/B/C 走通用 prompt）
        current_files = self._read_current_files(_INTERACTION_SOURCE_FILES)
        if fb["mode"] == "structured":
            prompt = build_interaction_fix_prompt(
                fb["payload"], self.parsed or {}, current_files,
                fix_history=self._fix_history)
        else:
            prompt = build_feedback_repair_prompt(
                fb["text"], fb["label"], self.parsed or {}, current_files,
                fix_history=self._fix_history)

        # 3. 纯文本修复模型（默认 deepseek-v4-flash）执行修复，失败回退 generator
        print(f"  [交互修复] 修复模型: {self.fix_model}（纯文本，不带截图）")
        response = self._fix_code(INTERACTION_FIX_SYSTEM_PROMPT, prompt,
                                  temperature=0.2, max_tokens=32768)
        if not response:
            print("  [交互修复] 未产出修复代码（本轮放弃）")
            return []
        thought, action, files = self._parse_react_output(response)
        action = action or "定向修复"
        print(f"  [交互修复] {action}，修改 {len(files)} 个文件")
        self.history.append(ReActStep(
            thought=thought, action=action or "交互修复",
            files_generated=files,
            observation=f"交互闭环修复: 处理 {len(reports)} 条故障，"
                        f"修改 {len(files)} 个文件",
        ))
        # 记录修复历史：若下一轮这些故障仍存在，将作为"无效方案"注入反馈
        if files:
            self._fix_history.append({
                "round": iteration,
                "fault_ids": [r.get("interaction_id", "") for r in reports],
                "attributions": [r.get("attribution", "") for r in reports],
                "files": [f[0] if isinstance(f, (tuple, list)) else str(f)
                          for f in files],
            })
        return files

    # ============================================
    # 主流程
    # ============================================

    def run(self) -> Dict[str, Any]:
        """运行主流程：解析 → 阶段A布局 → 阶段B交互注入 → 交互闭环 → 审查"""
        print(f"\n{'='*50}")
        print(f"FrontAgent v4 (多模态+一次性生成+交互闭环) - {self.session_id}")
        print(f"主模型: {self.vl_model if self.primary_model == 'vlm' else self.generator_model} "
              f"({self.primary_model}) | 辅助: "
              f"{self.generator_model if self.primary_model == 'vlm' else self.vl_model}")
        print(f"反馈表示: {FEEDBACK_MODES.get(self.feedback_mode, self.feedback_mode)}")
        print(f"UI截图: {self.ui_image or '无'}")
        print(f"{'='*50}")

        ensure_directory(self.workspace)

        # 视觉配置自检（不阻断，仅告警）
        self._preflight_vl_config()

        # 预写入纯配置文件
        for config_file in ["tailwind.config.js", "postcss.config.js", "src/lib/utils.js"]:
            if config_file in DEFAULT_FILES:
                os.makedirs(os.path.dirname(os.path.join(self.workspace, config_file)), exist_ok=True)
                with open(os.path.join(self.workspace, config_file), 'w') as f:
                    f.write(DEFAULT_FILES[config_file])

        # ① 多模态解析 → 交互规约
        self.parse_requirement()

        # ② 一次性全量生成（静态布局 + 交互逻辑一次产出）
        self.generate_initial_code()

        # 兜底：缺失的必要文件用默认模板补齐（不覆盖已生成文件）
        if not self._is_complete():
            print("\n[兜底] 生成默认配置文件...")
            generate_default_files(self.workspace)

        # ③ 首次完整构建（编译层验证，失败进入构建自愈）
        print("\n[验证] npm install + build...")
        build_ok = self._build_and_fix()
        self.exp.log_build(0, build_ok)
        if build_ok:
            self._log("✅ 首次构建成功")
        else:
            self._log("⚠️ 首次构建未完全通过")

        # ④ 交互闭环（build + Playwright 检测 + 修复）
        interaction_summary = self.interaction_loop()

        # ④.5 视觉修复（交互闭环稳定后、指标落盘前；条件触发，最多 1 轮）
        visual_meta = self.visual_refinement(interaction_summary)

        # ⑤ 最终审查（闭环最后一轮已构建过就不重复构建）
        build_final = True
        if self._needs_build:
            build_final = self._build_and_fix()
        self.exp.log_build(99, build_final)

        # Reviewer 默认关闭；仅消融实验（ENABLE_REVIEWER=1）时保留
        if build_final and self.enable_reviewer and self.reviewer:
            print("\n" + "=" * 50)
            print("[Reviewer] 最终代码质量审查...")
            final_review = self.reviewer.review(stage="final")
            if final_review:
                score = final_review.get("score", 0)
                issues = final_review.get("issues", [])
                strengths = final_review.get("strengths", [])
                print(f"[Reviewer] 📊 最终评分: {score}/10")
                if strengths:
                    print(f"[Reviewer] ✅ 亮点: {'; '.join(strengths[:3])}")
                if issues:
                    print(f"[Reviewer] ⚠️ 待改进: {len(issues)} 条")
                for issue in issues[:5]:
                    sev = "🔴" if issue.get("severity") == "high" else ("🟡" if issue.get("severity") == "medium" else "🟢")
                    print(f"  {sev} [{issue.get('dimension', '')}] {issue.get('description', '')[:60]}")
            print("=" * 50)

        files = directory_to_dict(self.workspace)
        file_list = sorted([f for f in files.keys()
                           if not f.startswith('.vite') and f != 'package-lock.json'])

        # 实验收尾指标
        self.exp.log_finish({
            "build_success": build_final,
            "react_steps": len(self.history),
            "files_count": len(file_list),
            **{f"interaction_{k}": v for k, v in interaction_summary.items()},
            **visual_meta,
        })

        rate = interaction_summary.get("availability_rate")
        rate_text = f"{rate:.0%}" if rate is not None else "N/A"
        soft = interaction_summary.get("soft_passed", 0) or 0
        print(f"\n[实验指标] 交互可用率: {rate_text}  "
              f"(效果级通过 {soft} 条, "
              f"假阳性过滤 {interaction_summary.get('false_positives_dropped', 0)} 条, "
              f"归因分布 {interaction_summary.get('attribution_distribution') or '无'})")
        if visual_meta.get("visual_fix_triggered"):
            pre_sim = visual_meta.get("pre_visual_sim")
            post_sim = visual_meta.get("post_visual_sim")
            print(f"[实验指标] 视觉修复: 触发=是 "
                  f"接受={visual_meta.get('visual_fix_accepted')} "
                  f"相似度 {('%.3f' % pre_sim) if pre_sim is not None else 'N/A'}"
                  f"→{('%.3f' % post_sim) if post_sim is not None else 'N/A'}"
                  + (f" | 回滚原因: {visual_meta['visual_fix_rollback_reason']}"
                     if visual_meta.get("visual_fix_rollback_reason") else ""))
        elif visual_meta.get("visual_fix_skip_reason"):
            print(f"[实验指标] 视觉修复: 跳过（{visual_meta['visual_fix_skip_reason']}）")

        return {
            "session_id": self.session_id,
            "workspace": self.workspace,
            "files": file_list,
            "files_count": len(file_list),
            "react_steps": len(self.history),
            "build_success": build_final,
            "interaction": interaction_summary,
            "visual": visual_meta,
            "feedback_mode": self.feedback_mode,
            "primary_model": self.primary_model,
        }

    # ============================================
    # 交互修改（对话模式，保持兼容）
    # ============================================

    def modify(self, feedback: str) -> Dict[str, Any]:
        """根据用户反馈修改代码"""
        print(f"\n[Agent 处理中...]")

        self._log(f"\n--- 对话 {len(self.history) + 1} ---")
        self._log(f"用户: {feedback}")

        existing, missing = get_file_status(self.workspace)
        file_status = (f"已生成: {', '.join(existing) if existing else '无'}\n"
                       f"缺失: {', '.join(missing) if missing else '无'}")

        current_files = {}
        for fname in ["src/App.jsx", "src/index.css", "tailwind.config.js"]:
            fpath = os.path.join(self.workspace, fname)
            if os.path.exists(fpath):
                with open(fpath, 'r') as f:
                    current_files[fname] = f.read()

        prompt = build_react_modify_prompt(
            feedback=feedback,
            requirement=self.requirement,
            file_status=file_status,
            current_files=current_files,
            history=get_history_summary(self.history)
        )

        images = [self.ui_image] if self.ui_image else None
        response = llm_generation(
            messages=[
                {"role": "system", "content": REACT_SYSTEM_PROMPT},
                {"role": "user", "content": prompt}
            ],
            model=self.vl_model if self.ui_image else self.generator_model,
            api_type="vl" if self.ui_image else "generator",
            temperature=0.7,
            max_tokens=32768,
            images=images,
        )

        thought, action, files = self._parse_react_output(response)
        self.history.append(ReActStep(
            thought=thought, action=action,
            files_generated=files,
            observation=f"用户反馈修改: {feedback}"
        ))

        if files:
            file_names = [f[0] if isinstance(f, tuple) else str(f) for f in files]
            self._log(f"Agent: 已修改 {len(files)} 个文件 - {', '.join(file_names[:3])}")

            success, error_msg = self.verifier.verify_npm(self.workspace)
            fix_attempts = 0
            while not success and fix_attempts < 2:
                fix_attempts += 1
                fix_success, fix_error = self.verifier.auto_fix(
                    self.workspace, self.requirement, error_msg,
                    self.history, self.generator_model, attempt=fix_attempts
                )
                if fix_success:
                    success = True
                elif fix_error.startswith("[GIVE_UP]"):
                    error_msg = fix_error[9:]
                    break
                else:
                    error_msg = fix_error

            self._log("✅ 成功" if success else "⚠️ 完成但构建有问题")
        else:
            self._log("Agent: 未修改任何文件")

        return {"modified": len(files) if files else 0, "files": files if files else []}

    def interactive(self) -> None:
        """交互式对话模式"""
        print("\n" + "=" * 50)
        print("ReAct 交互模式 - 输入 q 退出")
        print("=" * 50)
        print(f"项目目录: {self.workspace}")
        print(f"原始需求: {self.requirement}")
        if self.ui_image:
            print(f"UI 截图: {self.ui_image}")

        if self.history:
            print("\n" + "-" * 40)
            print("【历史对话记录】")
            print("-" * 40)
            dialog_count = 0
            for i, step in enumerate(self.history, 1):
                user_msg = None
                if step.observation and "用户反馈修改:" in step.observation:
                    user_msg = step.observation.replace("用户反馈修改:", "").strip()
                    dialog_count += 1
                    print(f"\n[对话 {dialog_count}]")
                    print(f"  用户: {user_msg}")
                    if step.action and step.action.lower() != "done":
                        print(f"  Agent: {step.action}")
                elif i == 1 and "所有必要文件已生成" in step.observation:
                    dialog_count += 1
                    print(f"\n[对话 {dialog_count}] (初始生成)")
                    f_names = [f[0] if isinstance(f, tuple) else str(f)
                               for f in (step.files_generated or [])]
                    print(f"  已生成 {len(f_names)} 个文件")

        print("\n" + "-" * 40)
        print(f"当前进度: {len(self.history)} 轮对话")
        print("=" * 50)

        self._log("=== 进入交互模式 ===")

        try:
            while True:
                try:
                    user_input = input("\n> ").strip()
                except EOFError:
                    break

                if not user_input:
                    continue

                if user_input.lower() in ['q', 'quit', 'exit', '退出']:
                    print("再见！")
                    break

                result = self.modify(user_input)
                if result["modified"] > 0:
                    print(f"  → 已修改 {result['modified']} 个文件")
        except KeyboardInterrupt:
            print("\n中断退出")

        session_file = os.path.join(os.path.dirname(self.workspace), f"{self.session_id}.json")
        self.save_session(session_file)
        self._log(f"会话已保存，共 {len(self.history)} 轮对话")
        print(f"\n项目位置: {self.workspace}")
        print(f"日志文件: {self.log_file}")
