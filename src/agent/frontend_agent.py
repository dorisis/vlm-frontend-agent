"""
FrontAgent - ReAct 架构前端生成 Agent (核心)
v3: 多模态输入（UI 截图 + 交互说明）、两阶段生成（布局→交互注入）、
    Playwright 交互检测闭环、结构化故障反馈、实验数据采集

整体流程（对应开题方案）：
  UI截图+说明 → ①多模态解析(交互规约) → ②阶段A: ReAct静态布局生成
  → ③阶段B: 交互逻辑注入 → ④闭环: build+Playwright检测+故障反馈修复(≤N轮)
  → ⑤最终审查 + 实验指标记录
"""

import os
import re
import json
import uuid
from typing import List, Dict, Any, Tuple, Optional

from utils.llm import (llm_generation, structured_llm_generation,
                       parse_json_response, encode_image_to_data_url)
from utils.file_utils import extract_and_write_files, directory_to_dict, ensure_directory

from .config import COLOR_SCHEMES, OPTIONAL_FILES, DEFAULT_FILES, INTERACTION_MAX_ITERATIONS
from .prompts import (
    REACT_SYSTEM_PROMPT,
    requirement_parser_prompt,
    build_react_generate_prompt,
    build_react_modify_prompt,
    # 多模态 + 交互闭环新组件
    SPEC_PARSER_SYSTEM_PROMPT,
    build_spec_parse_prompt,
    LAYOUT_SYSTEM_PROMPT,
    build_layout_generate_prompt,
    INTERACTION_INJECT_SYSTEM_PROMPT,
    build_interaction_inject_prompt,
    INTERACTION_FIX_SYSTEM_PROMPT,
    build_interaction_fix_prompt,
    build_feedback_repair_prompt,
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
    InteractionVerifier, build_fault_feedback_text,
)
from utils.experiment_logger import ExperimentLogger
from utils.feedback_processor import get_feedback_processor, FEEDBACK_MODES


# 交互闭环修复时读取的相关源码文件
_INTERACTION_SOURCE_FILES = [
    "src/App.jsx", "src/index.css", "package.json",
    "tailwind.config.js", "src/main.jsx",
]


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
                 primary_model: str = "vlm"):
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

    # ============================================
    # 会话管理
    # ============================================

    @classmethod
    def load_session(cls, session_file: str, generator_model: str,
                     reviewer_model: str, workspace_base: str,
                     feedback_mode: str = "structured",
                     primary_model: str = "vlm") -> "FrontAgent":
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
        )
        agent.parsed = data.get("parsed")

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

        # 给每条交互分配固定锚点（阶段B 与检测器共用同一契约，避免选择器各写各的）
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

        # 初始化 CodeReviewer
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

    def _observe(self, files: List[str]) -> str:
        """观察生成结果"""
        if not files:
            return "未生成任何文件"
        existing, missing = get_file_status(self.workspace)

        optional_status = []
        for of in OPTIONAL_FILES:
            of_path = os.path.join(self.workspace, of)
            if os.path.exists(of_path) and os.path.getsize(of_path) > 20:
                optional_status.append(f"✅ {of}")
            else:
                optional_status.append(f"⚠️ {of}（可选但建议生成）")

        if not missing:
            msg = f"✅ 所有必要文件已生成: {', '.join(existing)}"
            if optional_status:
                msg += f"\n可选文件: {' | '.join(optional_status)}"
            return msg
        return f"⚠️ 还有缺失文件: {', '.join(missing)}"

    # ============================================
    # ② 阶段A：静态布局 ReAct 生成
    # ============================================

    def _layout_step(self, step: int, review_feedback: str = "",
                     build_error_feedback: str = "") -> Tuple[str, str, List[str]]:
        """阶段A 单步：看截图还原静态布局（本阶段禁止交互逻辑）"""
        print(f"\n{'='*20} 布局生成 Step {step + 1} {'='*20}")

        existing, missing = get_file_status(self.workspace)
        color_scheme = self.parsed.get("color_scheme", "slate") if self.parsed else "slate"
        colors = COLOR_SCHEMES.get(color_scheme, COLOR_SCHEMES["blue"])

        prompt = build_layout_generate_prompt(
            requirement=self.requirement,
            page_type=self.parsed.get('page_type', 'landing') if self.parsed else 'landing',
            style=self.parsed.get('style', 'modern') if self.parsed else 'modern',
            primary_color=self.parsed.get('primary_color') or colors['primary'],
            layout_summary=self.parsed.get('layout_summary', '') if self.parsed else '',
            components=self.parsed.get('components', []) if self.parsed else [],
            existing_files=existing,
            missing_files=missing,
        )

        # 编译错误反馈（优先级最高）
        if build_error_feedback:
            prompt = (
                f"## 🚨 紧急：上一轮生成的代码存在编译错误，请在本轮立即修复！\n"
                f"{build_error_feedback}\n\n---\n\n{prompt}"
            )
        # Reviewer 反馈
        if review_feedback:
            prompt += f"\n\n## ⚠️ 上一轮 Reviewer 的改进建议（请在本轮中修复这些问题）\n{review_feedback}"

        images = [self.ui_image] if self.ui_image else None
        response = llm_generation(
            messages=[
                {"role": "system", "content": LAYOUT_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            model=self.vl_model if self.ui_image else self.generator_model,
            api_type="vl" if self.ui_image else "generator",
            temperature=0.7,
            max_tokens=16384,
            images=images,
        )

        thought, action, files = self._parse_react_output(response)
        print(f"[Thought] {thought}")
        print(f"[Action] {action}")
        return thought, action, files

    # ============================================
    # ③ 阶段B：交互逻辑注入
    # ============================================

    def _apply_contract_anchors(self) -> None:
        """为每条交互分配固定的 data-testid 锚点。

        阶段B 按这批锚点生成代码，检测器按同一批锚点定位，避免"规约写一套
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

    def inject_interactions(self) -> List[str]:
        """阶段B：把交互规约注入到已生成的静态页面"""
        interactions = (self.parsed or {}).get("interactions", [])
        if not interactions:
            print("\n[阶段B] 规约无交互项，跳过交互注入")
            return []

        print(f"\n{'='*20} 阶段B: 交互逻辑注入 ({len(interactions)} 条) {'='*20}")
        current_files = self._read_current_files(
            ["src/App.jsx", "src/main.jsx", "package.json"])

        prompt = build_interaction_inject_prompt(self.parsed, current_files)
        # 主模型（默认 VLM）带截图注入交互；失败回退 coder
        response = self._gen_code(
            INTERACTION_INJECT_SYSTEM_PROMPT, prompt,
            images=[self.ui_image] if self.ui_image else None,
            temperature=0.5, max_tokens=32768)
        if not response:
            print("[阶段B] 交互注入未产出（跳过），静态页面仍可交付")
            return []

        thought, action, files = self._parse_react_output(response)
        print(f"[Action] {action}")
        if not files:
            print("[阶段B] ⚠️ 未产出任何文件（可能被 max_tokens 截断），"
                  "交互逻辑未注入，闭环检测将全部失败")
        if files:
            self._needs_build = True
        self.history.append(ReActStep(
            thought=thought, action=action or "交互注入",
            files_generated=files,
            observation=f"阶段B交互注入: {len(interactions)} 条规约，"
                        f"修改 {len(files)} 个文件",
        ))
        self.exp.log_iteration(0, files)
        return files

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

    def _build_and_fix(self) -> bool:
        """npm build 验证 + 编译级自动修复（复用 BuildVerifier）"""
        self._ensure_package_scripts()
        self._needs_build = False
        success, error_msg = self.verifier.verify_npm(self.workspace)
        if not success:
            self._needs_build = True
        fix_attempts = 0
        while not success and fix_attempts < 3:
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
        """交互闭环主循环：每轮 build → Playwright 检测 → 结构化故障报告 → 修复"""
        interactions = (self.parsed or {}).get("interactions", [])
        if not interactions:
            return {"skipped": True, "availability_rate": None}

        last_result = None
        for it in range(1, self.interaction_max_iterations + 1):
            print(f"\n{'='*20} 交互闭环 第 {it}/{self.interaction_max_iterations} 轮 {'='*20}")

            # 1. 构建保证 dist 最新（源码没改动时复用上次产物，省一次 build）
            if self._needs_build:
                build_ok = self._build_and_fix()
            else:
                build_ok = True
                print("  [1/2] 源码无改动，复用上次构建产物")
            self.exp.log_build(it, build_ok)
            if not build_ok:
                print("  ⚠️ 编译未通过，本轮跳过交互检测（编译问题交给下一轮或终止）")
                if it == self.interaction_max_iterations:
                    break
                continue

            # 2. Playwright 交互检测（状态隔离 + 规约驱动断言
            #    + 复测置信度门控 + 根因归因）
            result = self.interaction_verifier.verify(self.workspace, self.parsed)
            last_result = result
            # 接地后的选择器回写规约：下一轮检测/修复都基于真实存在的入口，
            # 避免每轮都在追一个"从来没存在过"的选择器
            grounded = [x for x in self.parsed.get("interactions", [])
                        if x.get("grounded_by")]
            if grounded:
                spec_path = os.path.join(self.workspace, "interaction_spec.json")
                try:
                    with open(spec_path, "w", encoding="utf-8") as f:
                        json.dump(self.parsed, f, ensure_ascii=False, indent=2)
                    print(f"  [接地] {len(grounded)} 条触发选择器已按页面实际元素回写规约")
                except OSError as e:
                    print(f"  [接地] 规约回写失败: {e}")
            self.exp.log_interaction(it, result.to_dict())
            print("  " + build_fault_feedback_text(result).replace("\n", "\n  "))

            if result.skipped:
                break
            if result.failed == 0:
                print("  ✅ 全部交互用例通过，闭环收敛")
                break

            # 3. 故障报告回灌（置信度门控后）→ 定向修复（最后一轮不再修复）
            if it == self.interaction_max_iterations:
                print("  ⚠️ 达到迭代上限，停止修复")
                break

            fixed = self._fix_interactions(result, iteration=it)
            self.exp.log_iteration(it, fixed)
            if not fixed:
                print("  ⚠️ 修复未产出文件变更，提前终止闭环")
                break
            self._needs_build = True

        self.interaction_verifier.close()
        if last_result is None:
            return {"skipped": True, "availability_rate": None}
        return {
            "skipped": last_result.skipped,
            "availability_rate": last_result.availability_rate,
            "passed": last_result.passed,
            "total": last_result.total,
            "faults": len(last_result.reports),
            # 选择器断言不成立、但观测到真实效果的用例（软通过，可审计）
            "soft_passed": getattr(last_result, "soft_passed", 0),
            # —— 创新点指标：假阳性故障占比的分母数据 ——
            "false_positives_dropped": len(last_result.flaky_cases),
            "attribution_distribution": self._attr_distribution(last_result),
        }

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

        # 3. 主模型（默认 VLM，带目标截图）执行修复，失败回退 coder
        response = self._gen_code(INTERACTION_FIX_SYSTEM_PROMPT, prompt,
                                  temperature=0.2, max_tokens=32768)
        if not response:
            print("  [交互修复] 未产出修复代码（本轮放弃）")
            return []
        thought, action, files = self._parse_react_output(response)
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
        print(f"FrontAgent v3 (多模态+交互闭环) - {self.session_id}")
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

        # ② 阶段A：ReAct 静态布局生成
        print(f"\n[阶段A] 静态布局生成（最多 {self.max_steps} 轮）")
        review_feedback = ""
        build_error_feedback = ""
        for step in range(self.max_steps):
            try:
                thought, action, files = self._layout_step(
                    step,
                    review_feedback=review_feedback,
                    build_error_feedback=build_error_feedback,
                )
            except Exception as e:
                # 单轮 API 抖动（超时/限流/连接错误）不应终止整个任务
                print(f"[阶段A] 第 {step + 1} 轮调用失败，继续下一轮: {str(e)[:200]}")
                self._log(f"布局生成第 {step + 1} 轮失败: {str(e)[:300]}", "WARN")
                self.history.append(ReActStep(
                    thought="", action="",
                    files_generated=[],
                    observation=f"本轮 LLM 调用异常（已跳过）: {str(e)[:200]}"))
                review_feedback = ""
                build_error_feedback = ""
                continue
            review_feedback = ""
            build_error_feedback = ""

            observation = self._observe(files)
            print(f"[Observation] {observation}")

            self.history.append(ReActStep(
                thought=thought, action=action,
                files_generated=files, observation=observation
            ))

            if action.lower() == "done" or self._is_complete():
                print(f"\n✅ 阶段A 布局生成完成！")
                break

            if not files:
                print("[Observation] 未生成文件，将进入下一轮让模型重试...")
                continue

            if step >= 1:
                build_ok, build_err = self.verifier.quick_build_check(self.workspace)
                if not build_ok:
                    build_error_feedback = (
                        f"上一轮代码构建失败！以下是编译错误（请根据错误定位并修复对应文件）：\n"
                        f"```\n{build_err[:600]}\n```\n"
                        f"请检查并修复错误，不要改变已有功能。"
                    )
                    self.history[-1].observation += f"\n\n⚠️ 构建错误反馈:\n{build_err[:300]}"

            app_path = os.path.join(self.workspace, "src/App.jsx")
            if os.path.exists(app_path) and os.path.getsize(app_path) > 200:
                review_result = self.reviewer.review(stage="generate")
                if review_result:
                    if CodeReviewer.is_high_quality(review_result):
                        print(f"[Reviewer] ✅ 代码质量良好 ({review_result.get('score', 0)}/10)")
                    else:
                        review_feedback = CodeReviewer.build_feedback_text(review_result)
                        self.history[-1].observation += f"\n\n{review_feedback}"

        # 兜底
        if not self._is_complete():
            print("\n[兜底] 生成默认配置文件...")
            generate_default_files(self.workspace)

        # 首次完整构建（编译层验证）
        print("\n[验证] npm install + build...")
        build_ok = self._build_and_fix()
        self.exp.log_build(0, build_ok)
        if build_ok:
            self._log("✅ 阶段A构建成功")
        else:
            self._log("⚠️ 阶段A构建未完全通过")

        # ③ 阶段B：交互注入
        self.inject_interactions()

        # ④ 交互闭环（build + Playwright 检测 + 修复）
        interaction_summary = self.interaction_loop()

        # ⑤ 最终审查（闭环最后一轮已构建过就不重复构建）
        build_final = True
        if self._needs_build:
            build_final = self._build_and_fix()
        self.exp.log_build(99, build_final)

        if build_final:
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
        })

        rate = interaction_summary.get("availability_rate")
        rate_text = f"{rate:.0%}" if rate is not None else "N/A"
        soft = interaction_summary.get("soft_passed", 0) or 0
        print(f"\n[实验指标] 交互可用率: {rate_text}  "
              f"(效果级通过 {soft} 条, "
              f"假阳性过滤 {interaction_summary.get('false_positives_dropped', 0)} 条, "
              f"归因分布 {interaction_summary.get('attribution_distribution') or '无'})")

        return {
            "session_id": self.session_id,
            "workspace": self.workspace,
            "files": file_list,
            "files_count": len(file_list),
            "react_steps": len(self.history),
            "build_success": build_final,
            "interaction": interaction_summary,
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
