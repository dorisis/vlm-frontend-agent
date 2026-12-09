"""
交互校验智能体核心 - Playwright 无头浏览器交互检测 + 结构化故障报告
对应开题方案 3.2.2「闭环检测与故障反馈处理」：

设计要点：
1. 状态隔离：每条交互用例使用全新浏览器上下文（browser.new_context），
   规避页面内部状态互相干扰
2. 异常防护：页面访问/用例执行均设超时，卡死/超时直接标记用例失败，不阻塞系统
3. 规约驱动校验：严格按交互规约的 trigger/expected 判定通过与否
   （可发现"无 JS 报错、仅 DOM 行为异常"的隐性故障）
4. 日志降噪：过滤第三方资源、图片加载、浏览器无关告警等噪声，
   只保留与本次交互相关的报错与 DOM 证据
5. 对照实验支持：raw_feedback=True 时不做降噪（对照组：原始浏览器日志），
   raw_feedback=False 输出结构化故障报告（实验组）
"""

import os
import re
import glob
import json
import random
import signal
import socket
import subprocess
import time
import urllib.request
from dataclasses import dataclass, field, asdict
from typing import List, Dict, Optional, Tuple

# 从零依赖常量模块导入（不 import agent 包，彻底避免循环导入）
from utils.interaction_constants import (
    INTERACTION_PAGE_TIMEOUT,
    INTERACTION_ACTION_TIMEOUT,
    PREVIEW_PORT_RANGE,
    FAULT_RETEST_K,
    RETEST_ELIGIBLE_ATTRIBUTIONS,
    ATTRIBUTION_TYPES,
    ATTRIBUTION_FIX_STRATEGY,
)


# 交互入口的“语义接地”候选：只在这些可点击元素里找，避免命中卡片/正文容器
_CLICKABLE_SELECTOR = (
    "button, a, [role='button'], [role='menuitem'], [role='tab'], summary, "
    "label, input[type='submit'], input[type='button'], [onclick]"
)
_QUOTED_RE = re.compile(r"[\"'‘’“”]([^\"'‘’“”]{1,40})[\"'‘’“”]")
_SELECTOR_TOKEN_RE = re.compile(r"[.#]([A-Za-z][A-Za-z0-9_-]{2,})")
_GENERIC_TOKENS = {
    "btn", "button", "card", "item", "container", "wrapper", "icon", "text",
    "title", "content", "root", "app", "main", "nav", "header", "footer",
    "modal", "popover", "dialog", "panel", "menu", "bar", "list", "row",
    "col", "grid", "flex", "absolute", "relative", "hidden", "visible",
}
_ID_STOP_TOKENS = {
    "open", "click", "toggle", "hover", "navigate", "goto", "to", "the", "a", "an",
    "my", "modal", "popover", "dialog", "panel", "page", "box", "menu", "bar",
    "create", "show", "hide", "switch", "change", "view", "details", "detail",
}


# ============================================
# 数据结构
# ============================================

@dataclass
class FaultReport:
    """结构化故障报告（回灌给修复 Agent 的核心数据对象）"""
    interaction_id: str = ""
    fault_type: str = "no_response"       # FAULT_TYPES 之一
    description: str = ""                 # 故障现象一句话
    expected: dict = field(default_factory=dict)   # 规约中的预期表现
    actual: str = ""                      # 实际观察到的现象
    evidence: List[str] = field(default_factory=list)  # 降噪后的错误堆栈/console 证据
    dom_snapshot: str = ""                # 关键 DOM 摘要（截断）
    # —— 创新点：置信度门控 + 根因归因 ——
    confidence: str = "high"              # high=复测未翻案的真故障; low=flaky（不回灌）
    retest_results: List[bool] = field(default_factory=list)  # 复测序列（False=失败）
    retest_triggered: bool = False        # 是否因根因进入复测（确定性故障不复测）
    attribution: str = ""                 # 根因归因（ATTRIBUTION_TYPES 之一）
    fix_hint: str = ""                    # 归因对应的修复策略提示
    # —— 对照实验支撑：原始材料留存（A/B/C 组反馈表示需要）——
    raw_evidence: List[str] = field(default_factory=list)   # 未降噪的原始 console/error 日志
    screenshot_path: str = ""             # 失败瞬间的整页截图（VLM 评审组用）

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class InteractionVerifyResult:
    """一次交互检测的整体结果（用于统计交互可用率）"""
    total: int = 0
    passed: int = 0
    failed: int = 0
    availability_rate: float = 0.0        # passed / total
    reports: List[dict] = field(default_factory=list)  # 高置信 FaultReport.to_dict()
    flaky_cases: List[dict] = field(default_factory=list)  # 低置信假故障（置信度门控过滤）
    raw_console_logs: List[str] = field(default_factory=list)  # 原始日志（对照组用）
    skipped: bool = False                 # Playwright 不可用等原因跳过
    skip_reason: str = ""
    soft_passed: int = 0                  # 选择器断言不成立、但观测到预期效果的用例
    soft_cases: List[dict] = field(default_factory=list)
    # 增量重验支持：本次实际执行的用例 id 及逐条通过情况（flaky 计为通过）
    executed_ids: List[str] = field(default_factory=list)
    case_outcomes: Dict[str, bool] = field(default_factory=dict)
    retest_triggered: int = 0             # 本次触发的复测次数（指标用）

    @property
    def false_positive_count(self) -> int:
        """假阳性故障数（复测后翻案的），用于统计假阳性故障占比指标"""
        return len(self.flaky_cases)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["false_positive_count"] = self.false_positive_count
        return d


# ============================================
# Preview 服务器管理
# ============================================

def _find_free_port() -> int:
    lo, hi = PREVIEW_PORT_RANGE
    for _ in range(20):
        port = random.randint(lo, hi)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return lo


class PreviewServer:
    """vite preview 服务器管理：启动（等 ready）→ 使用 → 关闭"""

    def __init__(self, workspace: str, log_func=None):
        self.workspace = workspace
        self.port = _find_free_port()
        self.process: Optional[subprocess.Popen] = None
        self._log = log_func or (lambda msg, level="INFO": None)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, timeout: int = 30, max_retries: int = 3) -> bool:
        """启动 preview 服务。端口被抢占（--strictPort 会直接退出）
        或服务未就绪时，换一个新端口重试，避免误报"全部用例 timeout"。"""
        dist = os.path.join(self.workspace, "dist")
        if not os.path.exists(dist):
            self._log("PreviewServer: dist/ 不存在，请先 npm run build", "WARN")
            return False

        for attempt in range(1, max_retries + 1):
            if attempt > 1:
                self.port = _find_free_port()   # 换端口重试
            try:
                self.process = subprocess.Popen(
                    ["npm", "run", "preview", "--", "--port", str(self.port),
                     "--strictPort", "--host", "127.0.0.1"],
                    cwd=self.workspace,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,   # 独立进程组，便于整组终止
                )
            except Exception as e:
                self._log(f"PreviewServer: 启动失败 {e}", "WARN")
                return False

            # 轮询等待服务 ready
            deadline = time.time() + timeout
            while time.time() < deadline:
                if self.process.poll() is not None:
                    self._log(f"PreviewServer: 进程退出（端口 {self.port}，"
                              f"第 {attempt} 次尝试），准备重试", "WARN")
                    break
                try:
                    urllib.request.urlopen(self.url, timeout=2)
                    return True
                except Exception:
                    time.sleep(0.5)
            else:
                self._log(f"PreviewServer: 启动超时（第 {attempt} 次尝试）", "WARN")
            self.stop()

        self._log("PreviewServer: 重试耗尽，无法启动", "WARN")
        return False

    def stop(self) -> None:
        """终止 preview 服务（连同 npm 派生的 vite 子进程一起，
        避免多轮闭环后残留孤儿进程占端口/内存）"""
        if self.process and self.process.poll() is None:
            try:
                os.killpg(os.getpgid(self.process.pid), signal.SIGTERM)
            except Exception:
                self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(self.process.pid), signal.SIGKILL)
                except Exception:
                    self.process.kill()
        self.process = None


# ============================================
# 日志降噪
# ============================================

# 与交互故障无关的噪声模式（图片占位服务、第三方资源、浏览器自身告警）
_NOISE_PATTERNS = [
    "picsum.photos", "unsplash", "source.unsplash",
    "favicon", "sourcemap", "source map",
    "failed to load resource", "net::err", "400 (bad request)",
    "404 (not found)", "third-party", "googleapis", "cdn.tailwindcss",
    "deprecat",  # deprecation warning
    "[vite]", "vite v", "auto-restart", "hmr",
    "devtools", "download the react devtools",
]


def denoise_console_logs(logs: List[str], interaction_id: str = "") -> List[str]:
    """从原始 console/错误日志中剥离噪声，保留与交互相关的证据"""
    kept = []
    for log in logs:
        low = log.lower()
        if any(p in low for p in _NOISE_PATTERNS):
            continue
        kept.append(log.strip())
    return kept[:10]  # 证据上限，避免超长


# ============================================
# 交互校验器
# ============================================

class InteractionVerifier:
    """Playwright 交互检测器（交互校验智能体）

    每条交互规约用独立 browser context 执行：
      触发动作 → 按规约 expected 断言 DOM → 通过/故障报告
    """

    def __init__(self, log_func=None, raw_feedback: bool = False,
                 capture_screenshots: bool = True):
        """
        Args:
            log_func: 日志函数
            raw_feedback: 对照实验开关。True=不降噪直接给原始日志（对照组），
                          False=结构化故障报告（实验组）
            capture_screenshots: 是否为每条故障保存现场截图。
                         只有 judge 反馈需要"看图"，structured 模式关掉可省大量
                         PNG 写盘与截屏时间
        """
        self._log = log_func or (lambda msg, level="INFO": None)
        self.raw_feedback = raw_feedback
        self.capture_screenshots = capture_screenshots
        self._playwright = None
        self._browser = None
        self._fault_dir: Optional[str] = None   # 故障截图输出目录

    # ---------- 生命周期 ----------

    def _ensure_browser(self) -> bool:
        """懒加载 Playwright 与浏览器，失败返回 False（系统降级跳过交互检测）"""
        if self._browser is not None:
            return True
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self._log("Playwright 未安装，跳过交互检测 "
                      "(pip install playwright && playwright install chromium)", "WARN")
            return False
        try:
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(headless=True)
            return True
        except Exception as e:
            self._log(f"Playwright 启动失败: {e}", "WARN")
            self._close()
            return False

    def _close(self) -> None:
        try:
            if self._browser:
                self._browser.close()
            if self._playwright:
                self._playwright.stop()
        except Exception:
            pass
        self._browser = None
        self._playwright = None

    def close(self) -> None:
        self._close()

    # ---------- 主入口 ----------

    def verify(self, workspace: str, spec: dict,
               only_ids: Optional[List[str]] = None) -> InteractionVerifyResult:
        """对已构建项目执行交互检测（全量或指定子集的增量重验）

        Args:
            workspace: 项目目录（需已 npm run build 出 dist/）
            spec: 结构化交互规约（含 interactions 列表）
            only_ids: 仅验证这些用例 id（增量重验）。None=全量。
                      注意：前置依赖仍按其在完整规约中的顺序复现，
                      所以子集检测与全量检测对同一条用例的判定是一致的。
        """
        self._workspace = workspace
        result = InteractionVerifyResult()
        all_interactions = (spec or {}).get("interactions", [])
        if not all_interactions:
            result.skipped = True
            result.skip_reason = "交互规约为空，无可检测交互"
            return result

        # 保留原始索引，用于复现前置操作（prereqs）
        wanted = set(only_ids) if only_ids is not None else None
        selected = [(i, it) for i, it in enumerate(all_interactions)
                    if wanted is None or it.get("id", "") in wanted]
        if not selected:
            result.skipped = True
            result.skip_reason = "增量重验子集为空"
            return result

        if not self._ensure_browser():
            result.skipped = True
            result.skip_reason = "Playwright 不可用"
            return result

        server = PreviewServer(workspace, self._log)
        if not server.start():
            # preview 起不来视为全部用例失败（超时类故障）
            result.total = len(selected)
            result.failed = result.total
            for _idx, it in selected:
                it_id = it.get("id", "")
                result.reports.append(FaultReport(
                    interaction_id=it_id,
                    fault_type="timeout",
                    description="vite preview 服务器无法启动，页面不可达",
                    expected=it.get("expected", {}),
                    actual="页面加载失败",
                    attribution="env_or_timeout",
                ).to_dict())
                result.executed_ids.append(it_id)
                result.case_outcomes[it_id] = False
            self._close()
            return result

        # 故障截图目录（B 组 VLM 评审需要"看到"故障现场）
        self._fault_dir = os.path.join(workspace, ".faults")
        try:
            for pos, (idx, it) in enumerate(selected):
                it_id = it.get("id", "")
                prereqs = all_interactions[:idx]
                # 前置依赖：像 Logout 这类入口只在前一步（点头像菜单）之后才渲染，
                # 每条用例独立 context 时必须能复现前置操作
                report = self._run_single(server.url, it, prereqs)
                result.total += 1
                result.executed_ids.append(it_id)
                if report is None:
                    result.passed += 1
                    result.case_outcomes[it_id] = True
                    if it.get("_soft_pass"):
                        result.soft_passed += 1
                        result.soft_cases.append({
                            "interaction_id": it_id,
                            "reason": it.get("_soft_pass", ""),
                        })
                    continue

                # 整页白屏是全局故障：剩余用例不可能通过，直接复用故障，
                # 避免每条用例都重新加载 + 复测（6 条用例能省 15+ 次 page load）
                if report.fault_type == "js_error" and "渲染根节点为空" in (
                        getattr(report, "actual", "") or ""):
                    self._attribute_fault(report, it)
                    report.confidence = "high"
                    report.retest_triggered = False
                    base = report.to_dict()
                    result.failed += 1
                    result.reports.append(base)
                    result.case_outcomes[it_id] = False
                    for _rest_idx, rest in selected[pos + 1:]:
                        cloned = dict(base)
                        rest_id = rest.get("id", "")
                        cloned["interaction_id"] = rest_id
                        result.total += 1
                        result.executed_ids.append(rest_id)
                        result.case_outcomes[rest_id] = False
                        result.failed += 1
                        result.reports.append(cloned)
                    break

                # —— 根因归因（先归因，再决定要不要复测）——
                self._attribute_fault(report, it)

                # —— 按根因触发的置信度门控 ——
                # 只有"环境/超时类"和"元素缺失"才可能被时序影响，复测 K 次；
                # 崩溃/事件未绑定/内容不符/渲染不符/路由损坏是确定性故障，
                # 复测必然再次失败，直接进修复队列。
                if (FAULT_RETEST_K > 0
                        and report.attribution in RETEST_ELIGIBLE_ATTRIBUTIONS):
                    result.retest_triggered += 1
                    report.retest_triggered = True
                    report = self._retest_for_confidence(
                        server.url, it, report, prereqs)
                    if report.confidence == "low":
                        # 复测翻案：flaky 假故障，不回灌修复、不计入故障统计
                        result.flaky_cases.append(report.to_dict())
                        result.case_outcomes[it_id] = True
                        self._log(f"  [门控] {it_id} ({report.attribution}) 复测翻案，"
                                  f"判定为 flaky 假故障，已过滤", "INFO")
                        continue

                result.failed += 1
                result.case_outcomes[it_id] = False
                result.reports.append(report.to_dict())
        finally:
            server.stop()
            self._close()

        result.availability_rate = (
            result.passed / result.total if result.total else 0.0)
        return result

    # ---------- 规约接地（selector grounding） ----------

    @staticmethod
    def _id_tokens(interaction: dict) -> List[str]:
        it_id = str(interaction.get("id", "") or "")
        return [t for t in re.split(r"[-_\s]+", it_id)
                if len(t) >= 3 and t.lower() not in _ID_STOP_TOKENS][:4]

    @staticmethod
    def _extract_label(interaction: dict) -> str:
        """从交互描述/ID 里提取可用于 DOM 定位的用户可见文案"""
        desc = str(interaction.get("description", "") or "")
        for cand in _QUOTED_RE.findall(desc):
            cand = cand.strip()
            if 1 < len(cand) <= 40:
                return cand

        it_id = str(interaction.get("id", "") or "")
        tokens = [t for t in re.split(r"[-_\s]+", it_id)
                  if t and t.lower() not in _ID_STOP_TOKENS]
        return " ".join(tokens)

    @staticmethod
    def _pick_smallest(page, css: str, max_scan: int = 60):
        """在匹配集合中挑可见、面积最小（最内层）的元素；返回 Locator"""
        try:
            cands = page.locator(css)
            total = min(cands.count(), max_scan)
        except Exception:
            return None
        best, best_score = None, None
        for i in range(total):
            el = cands.nth(i)
            try:
                if not el.is_visible():
                    continue
                box = el.bounding_box() or {}
                w = float(box.get("width", 0) or 0)
                h = float(box.get("height", 0) or 0)
                has_tid = bool(el.get_attribute("data-testid"))
            except Exception:
                continue
            if w * h < 16:  # 忽略 4x4 以下（隐藏/装饰元素）
                continue
            # 同名元素（如 nav 里的文字链接 + 真正绑事件的按钮）优先选带 testid 的
            score = (0 if has_tid else 1, w * h)
            if best_score is None or score < best_score:
                best, best_score = el, score
        return best

    def _find_clickable_by_text(self, page, needle: str):
        """按可见文案定位：可点击元素内文本包含目标、且不是整块容器"""
        try:
            cands = page.locator(_CLICKABLE_SELECTOR)
            total = min(cands.count(), 80)
        except Exception:
            return None

        low = needle.lower()
        best, best_area = None, 1e18
        for i in range(total):
            el = cands.nth(i)
            try:
                if not el.is_visible():
                    continue
                txt = (el.inner_text() or "").strip().replace("\n", " ")
                if not txt:
                    # 图标按钮：退化为 aria-label / title / data-testid / class 匹配
                    txt = " ".join(filter(None, [
                        el.get_attribute("aria-label"),
                        el.get_attribute("title"),
                        el.get_attribute("data-testid"),
                        el.get_attribute("class"),
                    ])).strip()
            except Exception:
                continue
            if low not in txt.lower():
                continue
            # 命中整块容器（文本远长于目标文案）不算入口
            if len(txt) > max(40, len(needle) * 6):
                continue
            try:
                box = el.bounding_box() or {}
                area = float(box.get("width", 1e4)) * float(box.get("height", 1e4))
            except Exception:
                area = 1e9
            if area < best_area:
                best, best_area = el, area
        return best

    def _ground_trigger(self, page, interaction: dict):
        """定位触发元素：testid → 规约选择器 → 选择器放宽 → 文案接地。

        规约里的 trigger_selector 是模型在写代码前"想象"出来的，常见失配
        （`button:has-text('')`、`.menu-bar`、`.movie-card .like-button` 而实现成
        `.like-button`）。直接判 element_absent 会让闭环去修不存在的问题。
        返回 (locator|None, 实际选择器, 来源, 文案)。
        """
        it_id = str(interaction.get("id", "") or "")
        tid = interaction.get("data_testid") or f"act-{it_id}"
        selector = (interaction.get("trigger_selector", "") or "").strip()

        tried = []
        for sel in (f'[data-testid="{tid}"]', selector):
            sel = (sel or "").strip()
            if not sel or sel in tried:
                continue
            tried.append(sel)
            try:
                loc = page.locator(sel)
                if loc.count() == 0:
                    continue
                first = loc.first
                if not first.is_visible():
                    continue
                tag = (first.evaluate("el => el.tagName.toLowerCase()") or "")
                if tag in ("html", "body"):
                    continue
                return first, sel, "selector", ""
            except Exception:
                continue

        # 选择器放宽：把 `.movie-card .like-button` 这类“祖先链写错”的
        # 情况退化成末段/类名片段，避免因为结构变了就判定入口缺失
        relaxed = []
        if selector:
            last = selector.split()[-1].strip() if selector.split() else ""
            if last and last not in relaxed and not last.startswith(":"):
                relaxed.append(last)
        for tok in _SELECTOR_TOKEN_RE.findall(selector or ""):
            low = tok.lower()
            if low in _GENERIC_TOKENS or len(low) < 3:
                continue
            css = (f'[data-testid*="{tok}" i], [class*="{tok}" i], '
                   f'[aria-label*="{tok}" i], [title*="{tok}" i]')
            if css not in relaxed:
                relaxed.append(css)

        for css in relaxed:
            el = self._pick_smallest(page, css)
            if el is not None:
                return el, css, "relaxed", css

        label = self._extract_label(interaction)
        if label:
            el = self._find_clickable_by_text(page, label)
            if el is not None:
                return el, f'text="{label}"', "label", label

        # ID 里的实义词逐个试（like / message / comment / bookmark …），
        # 图标按钮常把语义放在 data-testid、aria-label 或 class 上
        for tok in self._id_tokens(interaction):
            el = self._find_clickable_by_text(page, tok)
            if el is not None:
                return el, f'[data-testid*="{tok}" i]', "id_token", tok

        return None, interaction.get("trigger_selector", ""), "missing", label

    # ---------- 效果级断言（选择器断言失效时的兜底） ----------

    def _snapshot(self, page) -> dict:
        """采集页面可观测状态（背景色 / 浮层数量 / 文本）"""
        try:
            return page.evaluate("""() => {
                const sel = "[role='dialog'],[role='menu'],[role='tooltip'],dialog," +
                    "[class*='modal'],[class*='popover'],[class*='dropdown']," +
                    "[class*='tooltip'],[class*='menu']";
                const cs = getComputedStyle(document.body);
                const hs = getComputedStyle(document.documentElement);
                return {
                    url: location.href,
                    bg: cs.backgroundColor,
                    htmlBg: hs.backgroundColor,
                    overlays: document.querySelectorAll(sel).length,
                    text: (document.body ? document.body.innerText : "").slice(0, 6000),
                };
            }""") or {}
        except Exception:
            return {}

    @staticmethod
    def _detect_router_misuse(workspace: str) -> str:
        """静态扫描 router hook 的使用位置。

        白屏最常见的原因是 `useNavigate()` 在 `<Router>` 外调用；生产构建会把
        错误名压成 `Error`，修复模型无从下手，这里直接给出文件/行号和改法。
        """
        hook_re = re.compile(r"\b(useNavigate|useLocation|useParams|useSearchParams)\s*\(")
        router_re = re.compile(
            r"<(BrowserRouter|HashRouter|MemoryRouter|Router|RouterProvider)\b")
        files = []
        for ext in ("jsx", "tsx", "js", "ts"):
            files += glob.glob(os.path.join(workspace, "src", "**", f"*.{ext}"),
                               recursive=True)
        texts = {}
        for p in files:
            try:
                texts[p] = open(p, encoding="utf-8").read()
            except Exception:
                continue
        provider = any(router_re.search(t) for t in texts.values())
        problems = []
        for p, text in texts.items():
            m = hook_re.search(text)
            if not m:
                continue
            rel = os.path.relpath(p, workspace)
            line = text[:m.start()].count("\n") + 1
            if router_re.search(text):
                problems.append(
                    f"{rel}:{line} 调用了 {m.group(1)}，但同一文件内渲染了 <Router>；"
                    f"应把 <Router> 移到 main.jsx 包裹 <App />，App 内只调用 Hook")
            elif not provider:
                problems.append(
                    f"{rel}:{line} 调用了 {m.group(1)}，但全项目没有 Router provider；"
                    f"应在 main.jsx 用 <BrowserRouter> 包裹 <App />")
        return "；".join(problems[:2])

    @staticmethod
    def _computed_digest(locator) -> str:
        """触发元素的计算样式摘要（CSS :hover 效果不会改 class/outerHTML）"""
        try:
            return locator.evaluate("""el => {
                const cs = getComputedStyle(el);
                const props = ['text-decoration-line', 'text-decoration-color',
                               'border-top-width', 'border-top-style', 'border-top-color',
                               'border-bottom-width', 'outline-style', 'outline-width',
                               'box-shadow', 'background-color', 'color', 'opacity',
                               'transform'];
                return props.map(p => p + ':' + cs.getPropertyValue(p)).join(';')
                       + '|' + String(el.className || '');
            }""") or ""
        except Exception:
            return ""

    @staticmethod
    def _rgb_lum(color: str) -> float:
        nums = re.findall(r"[\d.]+", color or "")
        if len(nums) < 3:
            return -1.0
        r, g, b = (float(x) for x in nums[:3])
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    @staticmethod
    def _selector_mentions_trigger(selector: str, trigger_html: str) -> bool:
        """断言目标是否就是触发元素本身（类名/属性出现在它的 HTML 里）"""
        if not selector or not trigger_html:
            return False
        low = trigger_html.lower()
        for tok in _SELECTOR_TOKEN_RE.findall(selector):
            if tok.lower() in low:
                return True
        for attr in re.findall(r"\[([a-zA-Z-]+)", selector):
            if f"{attr.lower()}=" in low:
                return True
        return False

    def _assert_by_effect(self, expected: dict, before: dict, after: dict,
                          before_trigger_html: str = "",
                          after_trigger_html: str = "",
                          trigger_style_changed: bool = False) -> Tuple[bool, str]:
        """选择器断言失败后的效果级兜底：只认可观测到的真实变化。

        规约里的 expected.selector 同样是模型提前"想象"的（如
        `html[value='dark-purple']`、`.like-button.filled`），实现未必用同一套标记。
        这里退一步看用户可见效果：背景色变了、浮层多了一个、新出现了期望文案。
        软通过会计入 soft_cases，便于事后审计，不静默放行。
        """
        if not before or not after:
            return False, ""

        check = expected.get("check", "visible")
        selector = str(expected.get("selector", "") or "").lower()
        value = str(expected.get("value", "") or "")

        if check in ("value_is", "attribute_is") and selector in ("html", "body", ":root"):
            if (after.get("bg") != before.get("bg")
                    or after.get("htmlBg") != before.get("htmlBg")):
                return True, f"背景计算样式变化 {before.get('bg')} → {after.get('bg')}"
            if value and value.lower() in str(after.get("bg", "")).lower():
                return True, "背景色包含期望值"
            return False, ""

        if check == "visible":
            if after.get("overlays", 0) > before.get("overlays", 0):
                return True, f"新增浮层 {before.get('overlays')} → {after.get('overlays')}"
            for label in _QUOTED_RE.findall(str(expected.get("description", ""))):
                label = label.strip()
                if len(label) >= 3 and label.lower() in after.get("text", "").lower() \
                        and label.lower() not in before.get("text", "").lower():
                    return True, f"新增预期文案“{label}”"
            return False, ""

        if check == "hidden":
            if after.get("overlays", 0) < before.get("overlays", 0):
                return True, "浮层数量减少"
            return False, ""

        if check == "text_contains" and value:
            if value.lower() in after.get("text", "").lower() \
                    and value.lower() not in before.get("text", "").lower():
                return True, f"新增文本包含“{value[:20]}”"
            return False, ""

        # CSS :hover / 状态样式：class 和 outerHTML 都不变，只能看计算样式。
        # 断言值形如 "text-decoration: underline" / "border: 2px solid #000" 时生效。
        if trigger_style_changed and check in ("value_is", "attribute_is") and ":" in value:
            return True, "触发元素计算样式在动作后变化（CSS 悬停/状态样式生效）"

        # 最后兜底：断言本来就是针对触发元素自身状态（aria-checked / class / fill 等），
        # 且触发后它自己的渲染结果确实变了 → 视为控件状态切换成功。
        # 注意要同时看 after：收藏这类"点击后新增 fill-red-500"的类名只存在于点击后。
        if before_trigger_html and after_trigger_html \
                and after_trigger_html != before_trigger_html:
            sel = expected.get("selector", "")
            if (self._selector_mentions_trigger(sel, after_trigger_html)
                    or self._selector_mentions_trigger(sel, before_trigger_html)):
                return True, "触发控件自身状态发生变化（属性/内容）"

        return False, ""

    # ---------- 单条用例执行 ----------

    def _run_single(self, base_url: str, interaction: dict,
                    prereqs: Optional[List[dict]] = None) -> Optional[FaultReport]:
        """执行单条交互用例。返回 None=通过，FaultReport=故障"""
        it_id = interaction.get("id", "unknown")
        page = None
        ctx = None
        console_logs: List[str] = []
        interaction.pop("_soft_pass", None)

        try:
            # 状态隔离：每条用例全新 context（干净 cookie/storage/缓存）
            ctx = self._browser.new_context()
            page = ctx.new_page()
            page.set_default_timeout(INTERACTION_ACTION_TIMEOUT * 1000)

            page.on("console", lambda m: console_logs.append(
                f"[console.{m.type}] {m.text}") if m.type in ("error", "warning") else None)
            page.on("pageerror", lambda e: console_logs.append(f"[pageerror] {e}"))

            # 1. 打开页面（超时即失败，不阻塞系统）
            try:
                page.goto(base_url, wait_until="domcontentloaded",
                          timeout=INTERACTION_PAGE_TIMEOUT * 1000)
            except Exception as e:
                return self._attach_evidence(page, FaultReport(
                    it_id, "timeout", "页面加载超时",
                    interaction.get("expected", {}),
                    f"goto 异常: {str(e)[:200]}",
                    evidence=denoise_console_logs(console_logs, it_id)), console_logs)

            # 1.5 运行时崩溃检测：React 渲染抛错时 vite build 仍然通过，
            # 但页面是白屏，后续所有用例都会被误判成 element_absent，
            # 修复环节就会去"补元素"而不是修真正的 JS 错误。
            page.wait_for_timeout(600)
            try:
                blank = page.evaluate("""() => {
                    const root = document.querySelector('#root')
                        || document.getElementById('app') || document.body;
                    return !root || root.children.length === 0;
                }""")
            except Exception:
                blank = False
            runtime_errors = [l for l in console_logs
                              if l.startswith("[pageerror]") or "[console.error]" in l]
            if blank and runtime_errors:
                router_hint = self._detect_router_misuse(
                    getattr(self, "_workspace", "") or "")
                return self._attach_evidence(page, FaultReport(
                    it_id, "js_error", "页面运行时崩溃（白屏）",
                    interaction.get("expected", {}),
                    actual=("渲染根节点为空；" + " | ".join(runtime_errors[-3:])
                            + "；生产构建的错误名常被压缩，优先排查："
                              "useNavigate/useLocation 是否在 <Router> 内调用、"
                              "组件是否默认导出、首屏数据是否 undefined"
                            + (f"；静态扫描：{router_hint}" if router_hint else "")),
                    evidence=denoise_console_logs(console_logs, it_id),
                    dom_snapshot=self._dom_digest(page)), console_logs)

            # 2. 定位触发元素（选择器失配时按文案接地，接地结果回写规约）
            selector = interaction.get("trigger_selector", "")
            action = interaction.get("trigger_action", "click")
            locator, used_selector, source, label = self._ground_trigger(page, interaction)
            if locator is None and prereqs:
                # 入口依赖前置状态（如 Logout 藏在头像菜单里）：按规约顺序回放最近两步
                for pre in reversed(prereqs[-2:]):
                    try:
                        ploc, _, _, _ = self._ground_trigger(page, pre)
                        if ploc is None:
                            continue
                        self._perform_action(page, ploc,
                                             pre.get("trigger_action", "click"),
                                             pre.get("input", {}))
                        page.wait_for_timeout(400)
                        locator, used_selector, source, label = \
                            self._ground_trigger(page, interaction)
                        if locator is not None:
                            self._log(f"  [前置] {it_id}: 先执行 {pre.get('id')} 后定位成功",
                                      "INFO")
                            interaction["prereq_ids"] = [pre.get("id")]
                            break
                    except Exception:
                        continue
            if locator is None:
                hint = f"；页面中也找不到可点击的文案“{label}”" if label else ""
                return self._attach_evidence(page, FaultReport(
                    it_id, "element_missing",
                    f"触发元素未找到: {selector}{hint}",
                    interaction.get("expected", {}),
                    actual=(f"选择器 `{selector}` 在页面中无可匹配元素{hint}，"
                            f"说明该交互入口未渲染"),
                    evidence=denoise_console_logs(console_logs, it_id),
                    dom_snapshot=self._dom_digest(page)), console_logs)
            if source in ("label", "relaxed", "id_token"):
                self._log(f"  [接地] {it_id}: `{selector}` 失配，"
                          f"按 {source} 定位到 `{used_selector}`", "INFO")
                interaction["trigger_selector"] = used_selector
                interaction["grounded_by"] = source
                interaction["grounded_from"] = selector

            # 3. 执行动作（fill/submit 前先填输入）
            before_state = self._snapshot(page)
            try:
                before_trigger_html = locator.evaluate("el => el.outerHTML")
            except Exception:
                before_trigger_html = ""
            before_trigger_style = self._computed_digest(locator)
            try:
                self._perform_action(page, locator, action,
                                     interaction.get("input", {}))
            except Exception as e:
                return self._attach_evidence(page, FaultReport(
                    it_id, "js_error", f"执行 {action} 时抛出异常",
                    interaction.get("expected", {}),
                    actual=str(e)[:300],
                    evidence=denoise_console_logs(console_logs, it_id) + [str(e)[:300]],
                    dom_snapshot=self._dom_digest(page)), console_logs)

            # 等待可能的状态更新
            page.wait_for_timeout(500)
            after_state = self._snapshot(page)
            try:
                after_trigger_html = locator.evaluate("el => el.outerHTML")
            except Exception:
                after_trigger_html = ""
            after_trigger_style = self._computed_digest(locator)

            # 4. 按规约 expected 断言；选择器失配时再看真实效果
            expected = dict(interaction.get("expected", {}) or {})
            if interaction.get("panel_testid"):
                expected.setdefault("panel_testid", interaction["panel_testid"])
            check = expected.get("check", "visible")
            ok, actual_desc = self._assert(page, expected)
            if ok:
                return None

            soft_ok, soft_reason = self._assert_by_effect(
                expected, before_state, after_state,
                before_trigger_html, after_trigger_html,
                trigger_style_changed=bool(before_trigger_style)
                and before_trigger_style != after_trigger_style)
            if soft_ok:
                interaction["_soft_pass"] = soft_reason
                self._log(f"  [效果断言] {it_id}: 选择器断言不成立，但{soft_reason}", "INFO")
                return None

            # 故障类型按断言语义判定（而非"有无描述"）：
            # visible/hidden 失败 = 预期状态没出现 → no_response（无响应）
            # 内容类断言失败且元素存在 = 交互生效但内容不符 → wrong_content
            # 内容类断言失败且元素不存在 = 交互没生效 → no_response
            if check in ("visible", "hidden"):
                fault_type = "no_response"
            elif "元素不存在" in actual_desc:
                fault_type = "no_response"
            else:
                fault_type = "wrong_content"
            if interaction.get("type") == "navigation":
                fault_type = "navigation_failed"
            return self._attach_evidence(page, FaultReport(
                it_id, fault_type,
                f"交互后预期状态未达成: "
                f"{interaction.get('expected', {}).get('description', '')}",
                interaction.get("expected", {}),
                actual=actual_desc or "触发后页面无任何预期变化（疑似无响应）",
                evidence=denoise_console_logs(console_logs, it_id),
                dom_snapshot=self._dom_digest(page)), console_logs)

        except Exception as e:
            # 兜底：任何未预期异常都转成超时/故障，不阻塞整体
            return self._attach_evidence(page, FaultReport(
                it_id, "timeout", "用例执行异常",
                interaction.get("expected", {}),
                actual=str(e)[:300],
                evidence=denoise_console_logs(console_logs, it_id)), console_logs)
        finally:
            try:
                if ctx:
                    ctx.close()
            except Exception:
                pass

    def _attach_evidence(self, page, report: FaultReport,
                         console_logs: List[str]) -> FaultReport:
        """为故障报告附加未降噪原始日志与失败现场截图（A/B 组反馈表示使用）"""
        report.raw_evidence = list(console_logs)
        if page is not None and self._fault_dir and self.capture_screenshots:
            try:
                os.makedirs(self._fault_dir, exist_ok=True)
                safe_id = "".join(c if c.isalnum() or c in "-_" else "_"
                                  for c in report.interaction_id)[:40]
                shot = os.path.join(self._fault_dir, f"{safe_id}.png")
                page.screenshot(path=shot, full_page=True)
                report.screenshot_path = shot
            except Exception:
                pass
        return report

    # ---------- ① 置信度门控：失败复测 ----------

    def _retest_for_confidence(self, base_url: str, interaction: dict,
                               first_report: FaultReport,
                               prereqs: Optional[List[dict]] = None) -> FaultReport:
        """首测失败后，用全新 browser context 复测 K 次判定故障置信度。

        仅对 RETEST_ELIGIBLE_ATTRIBUTIONS（env_or_timeout / element_absent）
        的故障调用本方法，K 默认 1：
        - 复测仍失败 → confidence=high（真故障，回灌修复）
        - 复测通过   → confidence=low（flaky 假故障：图片加载慢/动画时序等
          运行扰动，不回灌，避免误导修复 Agent 改坏正确代码）
        """
        retest_results: List[bool] = []   # True=通过
        for _ in range(FAULT_RETEST_K):
            report = self._run_single(base_url, interaction, prereqs)
            if report is None:
                retest_results.append(True)
            else:
                retest_results.append(False)

        first_report.retest_results = retest_results
        if any(retest_results):
            # 复测翻案 → 环境扰动导致的假故障
            first_report.confidence = "low"
            first_report.attribution = "env_or_timeout"
            first_report.fix_hint = ""
            first_report.description = (
                f"[flaky] {first_report.description} "
                f"(复测 {sum(retest_results)}/{len(retest_results)} 通过)")
        else:
            first_report.confidence = "high"
        return first_report

    # ---------- ② 根因归因 ----------

    def _attribute_fault(self, report: FaultReport, interaction: dict) -> None:
        """按"规约预期 vs 实际 DOM/证据"的差异，把故障归因到根因类别。

        决策树（优先级从高到低）：
          JS 异常 → logic_crash
          触发元素不存在 → element_absent（前端没渲染）
          跳转失败 → routing_broken
          内容不符 → content_mismatch（交互生效但文案错）
          无响应 → 看 DOM 快照中是否已有预期状态的痕迹：
                    有 → render_mismatch（state 变了渲染错）
                    无 → event_unbound（事件未绑定/未生效）
          超时 → env_or_timeout
        """
        ft = report.fault_type
        expected = report.expected or {}
        exp_value = str(expected.get("value", "") or "")
        exp_selector = str(expected.get("selector", "") or "").strip().lower()
        snapshot = report.dom_snapshot or ""

        if ft == "js_error":
            attribution = "logic_crash"
        elif ft == "element_missing":
            attribution = "element_absent"
        elif ft == "navigation_failed":
            attribution = "routing_broken"
        elif ft == "wrong_content":
            # 全局视觉状态（背景色/主题）不符 ≠ 文案错，按渲染问题归因
            if exp_selector in ("html", "body", ":root"):
                attribution = "render_mismatch"
            else:
                attribution = "content_mismatch"
        elif ft == "no_response":
            # 预期内容已在 DOM 中出现 → 逻辑生效但渲染分支错；否则事件未绑定
            if exp_value and exp_value in snapshot:
                attribution = "render_mismatch"
            else:
                attribution = "event_unbound"
        else:  # timeout 及兜底
            attribution = "env_or_timeout"

        report.attribution = attribution
        report.fix_hint = ATTRIBUTION_FIX_STRATEGY.get(attribution, "")
        if attribution == "render_mismatch" and exp_selector in ("html", "body", ":root"):
            report.fix_hint = ("主题/背景类交互没有产生可见变化。必须改真实的 computed style："
                               "给 document.documentElement 或 body 设置 backgroundColor"
                               "（或开启 Tailwind darkMode:'class' 并切换 html 的 dark class），"
                               "不要只改 state / aria 属性")

    def _perform_action(self, page, locator, action: str, inputs: dict) -> None:
        """执行触发动作；fill/submit 场景先按 input 填写表单"""
        if action == "click":
            locator.click()
        elif action == "hover":
            locator.hover()
        elif action == "fill":
            for sel, val in (inputs or {}).items():
                page.locator(str(sel)).first.fill(str(val))
        elif action == "submit":
            for sel, val in (inputs or {}).items():
                page.locator(str(sel)).first.fill(str(val))
            locator.click()
        else:
            locator.click()

    @staticmethod
    def _read_control_state(loc) -> Tuple[str, List[str]]:
        """读取控件状态：表单元素返回值，其余读 ARIA / 主题标记。

        `<button role="switch">` 没有 value，Playwright 的 input_value() 会抛
        "Element is not an <input>"，主题类断言因此必然失败。这里统一退化为
        属性读取：aria-checked / aria-pressed / data-state，并合并元素自身
        class 与 html/body 上的主题标记（light/dark）。
        """
        try:
            info = loc.evaluate("""el => {
                const tag = el.tagName.toLowerCase();
                const form = tag === 'input' || tag === 'textarea' || tag === 'select';
                const attrs = {};
                for (const k of ['aria-checked', 'aria-pressed', 'aria-selected',
                                 'aria-expanded', 'data-state', 'aria-label', 'title']) {
                    const v = el.getAttribute(k);
                    if (v !== null) attrs[k] = v;
                }
                return {
                    form,
                    value: form ? String(el.value ?? '') : '',
                    attrs,
                    cls: el.getAttribute('class') || '',
                    htmlCls: document.documentElement.getAttribute('class') || '',
                    htmlTheme: document.documentElement.getAttribute('data-theme') || '',
                    bodyCls: document.body ? (document.body.getAttribute('class') || '') : '',
                };
            }""") or {}
        except Exception:
            return "none", []

        if info.get("form"):
            return "input", [str(info.get("value", ""))]

        attrs = info.get("attrs") or {}
        cands: List[str] = [str(v) for v in attrs.values()]
        checked = str(attrs.get("aria-checked", "")).lower()
        if checked in ("true", "false"):
            cands.extend(["on", "checked"] if checked == "true" else ["off", "unchecked"])
        pressed = str(attrs.get("aria-pressed", "")).lower()
        if pressed in ("true", "false"):
            cands.append("pressed" if pressed == "true" else "unpressed")
        for key in ("cls", "htmlCls", "htmlTheme", "bodyCls"):
            cands.extend(str(info.get(key, "") or "").split())
        return "state", [c for c in cands if c]

    def _assert(self, page, expected: dict) -> Tuple[bool, str]:
        """按规约断言。返回 (是否通过, 实际现象描述)"""
        check = expected.get("check", "visible")
        selector = expected.get("selector", "")
        value = str(expected.get("value", "") or "")

        try:
            if check == "visible":
                # 优先用契约锚点（阶段B 与检测器共享的 panel testid）
                pid = expected.get("panel_testid")
                if pid:
                    ploc = page.locator(f'[data-testid="{pid}"]')
                    if ploc.count() > 0 and ploc.first.is_visible():
                        return True, ""
                loc = page.locator(selector)
                vis = loc.first.is_visible() if loc.count() > 0 else False
                return vis, "" if vis else f"`{selector}` 不可见 (count={loc.count()})"

            if check == "hidden":
                loc = page.locator(selector)
                vis = loc.first.is_visible() if loc.count() > 0 else False
                return not vis, "" if not vis else f"`{selector}` 仍可见"

            if check == "text_contains":
                loc = page.locator(selector)
                if loc.count() == 0:
                    return False, f"`{selector}` 元素不存在"
                text = loc.first.inner_text()
                return (value in text), \
                    f"文本不含 '{value}'，实际: {text[:120]}"

            if check == "url_contains":
                return (value in page.url), f"当前 URL={page.url}，不含 '{value}'"

            if check == "value_is":
                loc = page.locator(selector)
                if loc.count() == 0:
                    return False, f"`{selector}` 元素不存在"
                kind, candidates = self._read_control_state(loc.first)
                if kind == "input":
                    val = loc.first.input_value()
                    return (val == value), f"表单值='{val}'，预期 '{value}'"
                # 非表单控件（button[role=switch] 等）没有 value：
                # Playwright input_value() 会直接抛异常，必须改读 aria-*/主题标记
                low = value.lower()
                hit = next((c for c in candidates if low == c.lower()), "")
                if not hit:
                    hit = next((c for c in candidates
                                if len(low) >= 3 and low in c.lower()), "")
                if hit:
                    return True, ""
                return False, (f"控件状态={candidates[:6]}，预期 '{value}'"
                               f"（非表单元素按 aria-checked/主题 class 判定）")

            if check == "count_is":
                n = page.locator(selector).count()
                return (str(n) == value), f"元素数量={n}，预期 {value}"

            # 未知断言类型：宽松放行（不算故障，避免误判）
            return True, ""
        except Exception as e:
            return False, f"断言执行异常: {str(e)[:150]}"

    @staticmethod
    def _dom_digest(page, max_len: int = 600) -> str:
        """抓取 body 的简要 DOM 摘要（去掉噪声属性）"""
        try:
            html = page.evaluate(
                "() => document.body ? document.body.innerHTML : ''")
            # 压缩空白，截断
            compact = " ".join(html.split())
            return compact[:max_len]
        except Exception:
            return ""


# ============================================
# 诊断脚本执行器（C 组反馈表示：可执行诊断 → 结构化观测）
# ============================================

def run_diagnostic_steps(workspace: str, steps: List[dict],
                         log_func=None, max_steps: int = 20) -> List[str]:
    """在真实页面上执行 LLM 生成的诊断步骤（JSON DSL），返回结构化观测。

    这是 WatchPoint 式"可执行反馈"的轻量实现：诊断脚本由模型生成，
    但以受限 DSL 表达（不是任意代码），由本执行器在隔离 context 中真实执行，
    因此既可复现、又无代码注入风险。

    支持的 action：
        click            {selector}
        fill             {selector, value}
        expect_visible   {selector}
        expect_hidden    {selector}
        expect_text      {selector, value}
        count            {selector}
        eval             {expr}   # 只读 JS 表达式，如 document.title
    """
    _log = log_func or (lambda msg, level="INFO": None)
    observations: List[str] = []
    server = PreviewServer(workspace, _log)
    if not server.start():
        return ["[诊断执行失败] preview 服务器无法启动"]

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        server.stop()
        return ["[诊断执行失败] Playwright 不可用"]

    pw = browser = ctx = None
    try:
        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context()
        page = ctx.new_page()
        page.set_default_timeout(INTERACTION_ACTION_TIMEOUT * 1000)
        try:
            page.goto(server.url, wait_until="domcontentloaded",
                      timeout=INTERACTION_PAGE_TIMEOUT * 1000)
        except Exception as e:
            return [f"[页面加载失败] {str(e)[:200]}"]

        for i, step in enumerate((steps or [])[:max_steps], 1):
            action = str(step.get("action", "")).lower()
            sel = str(step.get("selector", "") or "")
            val = str(step.get("value", "") or "")
            note = str(step.get("note", "") or "")
            try:
                if action == "click":
                    page.locator(sel).first.click()
                    obs = f"点击 `{sel}` 成功"
                elif action == "fill":
                    page.locator(sel).first.fill(val)
                    obs = f"向 `{sel}` 输入 '{val}' 成功"
                elif action == "expect_visible":
                    n = page.locator(sel).count()
                    vis = page.locator(sel).first.is_visible() if n else False
                    obs = f"期望 `{sel}` 可见 → {'符合' if vis else f'不符（count={n}）'}"
                elif action == "expect_hidden":
                    n = page.locator(sel).count()
                    vis = page.locator(sel).first.is_visible() if n else False
                    obs = f"期望 `{sel}` 隐藏 → {'符合' if not vis else '不符（仍可见）'}"
                elif action == "expect_text":
                    n = page.locator(sel).count()
                    text = page.locator(sel).first.inner_text() if n else ""
                    obs = (f"期望 `{sel}` 含 '{val}' → "
                           f"{'符合' if val in text else f'不符（实际: {text[:80]!r}）'}")
                elif action == "count":
                    obs = f"`{sel}` 元素数量 = {page.locator(sel).count()}"
                elif action == "eval":
                    obs = f"执行 `{step.get('expr', '')[:60]}` → {str(page.evaluate(step.get('expr', 'null')))[:120]}"
                else:
                    obs = f"未知诊断动作 '{action}'（已跳过）"
            except Exception as e:
                obs = f"执行 {action} 时异常: {str(e)[:160]}"
            observations.append(f"[{i}] {action} `{sel}`: {obs}"
                                + (f"（意图: {note}）" if note else ""))
            page.wait_for_timeout(300)

        # 补充页面当前状态摘要
        try:
            title = page.title()
            body_text = (page.evaluate(
                "() => document.body ? document.body.innerText.slice(0,300) : ''") or "")
            observations.append(f"[页面状态] title={title!r} body={body_text!r}")
        except Exception:
            pass
    finally:
        try:
            if ctx:
                ctx.close()
            if browser:
                browser.close()
            if pw:
                pw.stop()
        except Exception:
            pass
        server.stop()

    return observations


# ============================================
# 故障报告 → 修复反馈文本
# ============================================

def build_fault_feedback_text(result: InteractionVerifyResult) -> str:
    """将检测结果转成回灌给修复 Agent 的文本摘要（日志/打印用）"""
    if result.skipped:
        return f"交互检测跳过: {result.skip_reason}"
    lines = [
        f"交互可用率: {result.availability_rate:.0%} "
        f"({result.passed}/{result.total}"
        + (f"，其中 {result.soft_passed} 条为效果级通过" if result.soft_passed else "")
        + ")",
    ]
    for r in result.reports:
        label = r.get('attribution') or r.get('fault_type', 'fault')
        lines.append(
            f"  ❌ [{label}|{r.get('confidence', 'high')}] "
            f"{r['interaction_id']}: {r['description']}")
    if result.flaky_cases:
        lines.append(f"  🔇 置信度门控过滤 {len(result.flaky_cases)} 条 flaky 假故障: "
                     + ", ".join(c["interaction_id"] for c in result.flaky_cases))
    return "\n".join(lines)
