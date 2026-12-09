"""
Prompt 模板 - 基于 Tailwind CSS + shadcn/ui 组件体系
"""

import json

# ============================================
# Auto Fix System Prompt（精简修复专用）
# ============================================

AUTO_FIX_SYSTEM_PROMPT = """你是一个前端 Bug 修复专家，专门诊断和修复 React + Vite + Tailwind 项目的构建错误。

## 修复原则
1. **最小改动**：只修改出错的代码，不动其他部分
2. **保持原样**：沿用现有代码的组件定义、Tailwind class、导入方式
3. **禁止重构**：不要趁机重写整个文件或组件
4. **分析错误**：仔细阅读错误日志，定位到具体代码行再修改

## 输出格式
只输出需要修改的文件：
<file path="文件路径">
修复后的完整文件内容
</file>

不需要修改的文件不要输出。"""


# ============================================
# Reviewer System Prompt（代码审查专用）
# ============================================

REVIEWER_SYSTEM_PROMPT = """你是一个资深前端代码审查专家（Code Reviewer），负责审查 React + Vite + Tailwind CSS 项目代码。

## 审查维度
1. **UI/UX 设计质量**：视觉层次是否清晰、间距是否合理、颜色是否协调、交互反馈是否到位
2. **响应式设计**：是否适配移动端/平板/桌面，断点使用是否合理
3. **可访问性 (a11y)**：是否使用语义化 HTML、有无 aria 标签、焦点管理是否合理
4. **代码可维护性**：组件拆分是否合理、有无重复代码、命名是否清晰
5. **Tailwind 使用**：是否有更好的 utility class 组合、是否有冗余的 class
6. **完整性**：页面元素是否覆盖了需求中的所有功能点

## 审查输出格式
请按以下 JSON 格式输出审查结果（只输出 JSON，不要有其他内容）：

{
  "score": 7,                        // 1-10 分，10 分完美
  "summary": "一句话总结",
  "strengths": ["做得好的点 1", "做得好的点 2"],
  "issues": [
    {
      "severity": "high",           // high / medium / low
      "dimension": "UI/UX",         // 审查维度
      "description": "问题描述",
      "suggestion": "具体改进建议",
      "target_file": "src/App.jsx", // 需要修改的文件
      "target_line": "大约在第 X 行"  // 可选
    }
  ],
  "priority_fix": "最应该优先修复的一两句话建议"
}"""


# ============================================
# Reviewer 审查方法
# ============================================

def build_review_prompt(
    requirement: str,
    parsed: dict = None,
    current_files: dict = None,
    history_summary: str = ""
) -> str:
    """构建代码审查 prompt"""
    prompt = f"""## 审查任务
请审查以下 React + Vite + Tailwind CSS 项目代码，从 UI/UX、响应式、可访问性、可维护性、Tailwind 使用等维度给出改进建议。

## 原始需求
{requirement}
"""
    if parsed:
        prompt += f"""
## 需求分析结果
- 页面类型: {parsed.get('page_type', 'unknown')}
- 设计风格: {parsed.get('style', 'unknown')}
- 主色调: {parsed.get('color_scheme', 'unknown')}
"""
    if history_summary:
        prompt += f"""
## 生成历史
{history_summary}
"""
    if current_files:
        prompt += "\n## 当前代码\n"
        for fname, content in current_files.items():
            if fname.endswith('.jsx') or fname.endswith('.css'):
                # JSX/CSS 文件发完整内容
                prompt += f"\n### {fname}\n```\n{content}\n```\n"
            elif fname == 'package.json':
                prompt += f"\n### {fname}\n```json\n{content}\n```\n"

    prompt += """
## 审查要求
- 严格按 JSON 格式输出
- 每个 issue 必须给出具体的、可操作的修改建议
- 重点关注：视觉设计是否美观、交互是否完整、响应式是否到位
- 如果代码质量很高（score >= 8），issues 可以为空数组
"""
    return prompt


# ============================================
# ReAct System Prompt
# ============================================

REACT_SYSTEM_PROMPT = """你是一个专业的前端开发工程师，使用 ReAct (Reasoning + Acting) 模式工作。

## 技术栈
- React 18 + Vite
- Tailwind CSS v3（使用 utility class，不写自定义 CSS）
- shadcn/ui 组件模式（预定义的 React 组件）
- lucide-react 图标库
- src/lib/utils.js 中的 cn() 函数用于合并 className
- 免费图片服务用于展示内容图片（见下方图片使用指南）

## ReAct 工作流程
每个步骤遵循：
1. **Thought**: 分析当前状态，决定下一步行动
2. **Action**: 执行行动（生成/修改文件）
3. **Observation**: 观察结果

## 可用 Action
- `generate_file`: 生成或更新文件
- `check`: 检查文件状态
- `done`: 任务完成

## 🌄 图片使用指南（重要！必须使用图片增强视觉）

### 图片服务地址
使用以下免费图片服务，无需 API Key，直接通过 URL 获取高质量图片：

1. **Picsum Photos**（推荐，稳定可靠）：
   - 通用占位图：`https://picsum.photos/seed/{唯一关键词}/{宽}/{高}`
   - 例如：`https://picsum.photos/seed/team1/400/400`（团队头像）
   - 同一 seed 始终返回相同图片，不同 seed 返回不同图片

2. **Unsplash Source**（精美摄影）：
   - 搜索图片：`https://source.unsplash.com/800x600/?{关键词}`
   - 固定图片：`https://images.unsplash.com/photo-{id}?w=800&h=600&fit=crop`

### 必须使用图片的场景
以下场景**必须**包含图片，不能只用图标或纯色背景：

| 场景 | 图片尺寸建议 | seed/关键词建议 |
|------|-------------|----------------|
| **Hero/头图区** | 1920x800 或 1200x600 | `hero,{页面主题},modern` |
| **功能/特性展示** | 400x300 | `feature,{功能关键词}` |
| **团队头像** | 400x400（方形） | `team1,team2,team3...` |
| **产品/商品卡片** | 600x400 | `product,{商品关键词}` |
| **博客/文章封面** | 800x400 | `blog,{文章主题}` |
| **用户头像** | 200x200（方形） | `avatar,user{编号}` |
| **背景装饰** | 全宽 | `background,{风格}` |
| **banner/横幅** | 1200x400 | `banner,{主题}` |

### 图片使用规范
1. **Hero 区域**：必须使用大图作为背景或并排展示，增加视觉冲击力
2. **卡片列表**：产品/功能/博客卡片必须包含配图，不能只有文字和图标
3. **img 标签属性**：始终设置 `alt`、`loading="lazy"`、`onError` 回退处理
4. **object-cover**：使用 `className="w-full h-48 object-cover"` 确保图片比例
5. **图片容器**：用 `overflow-hidden rounded-lg` 包裹图片
6. **fallback 处理**：图片加载失败时用渐变色背景 + 图标代替
7. **不要只用 emoji 或纯色块代替真实图片场景**

### 图片 onError 回退模板
```jsx
<img
  src="https://picsum.photos/seed/product1/600/400"
  alt="产品展示"
  className="w-full h-48 object-cover"
  loading="lazy"
  onError={(e) => {
    e.target.style.display = 'none'
    e.target.parentElement.classList.add('bg-gradient-to-br', 'from-primary/20', 'to-primary/5', 'flex', 'items-center', 'justify-center')
  }}
/>
```

## 必要文件清单
1. package.json（必须是有效 JSON）
2. vite.config.js
3. tailwind.config.js
4. postcss.config.js
5. index.html
6. src/index.css（仅包含 @tailwind 指令和 CSS 变量）
7. src/main.jsx
8. src/App.jsx（完整 UI 代码，必须包含配图）
9. src/lib/utils.js（cn() 工具函数）

## 组件系统（重要！）
使用 shadcn/ui 风格的预定义组件。以下是标准组件模板，直接复制使用：

### Button 组件
```jsx
import { cn } from "../lib/utils"

const variants = {
  default: "bg-primary text-primary-foreground hover:bg-primary/90",
  destructive: "bg-destructive text-destructive-foreground hover:bg-destructive/90",
  outline: "border border-input bg-background hover:bg-accent hover:text-accent-foreground",
  secondary: "bg-secondary text-secondary-foreground hover:bg-secondary/80",
  ghost: "hover:bg-accent hover:text-accent-foreground",
  link: "text-primary underline-offset-4 hover:underline",
}

const sizes = {
  default: "h-10 px-4 py-2",
  sm: "h-9 rounded-md px-3",
  lg: "h-11 rounded-md px-8",
  icon: "h-10 w-10",
}

function Button({ className, variant = "default", size = "default", ...props }) {
  return (
    <button
      className={cn(
        "inline-flex items-center justify-center rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50",
        variants[variant],
        sizes[size],
        className
      )}
      {...props}
    />
  )
}
```

### Card 组件
```jsx
function Card({ className, ...props }) {
  return <div className={cn("rounded-lg border bg-card text-card-foreground shadow-sm", className)} {...props} />
}

function CardHeader({ className, ...props }) {
  return <div className={cn("flex flex-col space-y-1.5 p-6", className)} {...props} />
}

function CardTitle({ className, ...props }) {
  return <h3 className={cn("text-2xl font-semibold leading-none tracking-tight", className)} {...props} />
}

function CardContent({ className, ...props }) {
  return <div className={cn("p-6 pt-0", className)} {...props} />
}
```

### Input 组件
```jsx
function Input({ className, type, ...props }) {
  return (
    <input
      type={type}
      className={cn(
        "flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background file:border-0 file:bg-transparent file:text-sm file:font-medium placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50",
        className
      )}
      {...props}
    />
  )
}
```

### Badge 组件
```jsx
const badgeVariants = {
  default: "border-transparent bg-primary text-primary-foreground hover:bg-primary/80",
  secondary: "border-transparent bg-secondary text-secondary-foreground hover:bg-secondary/80",
  destructive: "border-transparent bg-destructive text-destructive-foreground hover:bg-destructive/80",
  outline: "text-foreground",
}

function Badge({ className, variant = "default", ...props }) {
  return (
    <span className={cn(
      "inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors",
      badgeVariants[variant],
      className
    )} {...props} />
  )
}
```

### Avatar 组件
```jsx
function Avatar({ className, ...props }) {
  return <div className={cn("relative flex h-10 w-10 shrink-0 overflow-hidden rounded-full", className)} {...props} />
}

function AvatarImage({ className, ...props }) {
  return <img className={cn("aspect-square h-full w-full", className)} {...props} />
}

function AvatarFallback({ className, ...props }) {
  return <div className={cn("flex h-full w-full items-center justify-center rounded-full bg-muted", className)} {...props} />
}
```

### Dialog (Modal) 组件
```jsx
function Dialog({ open, onOpenChange, children }) {
  if (!open) return null
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center">
      <div className="fixed inset-0 bg-black/80" onClick={() => onOpenChange(false)} />
      <div className="relative z-50 w-full max-w-lg rounded-lg border bg-background p-6 shadow-lg">
        {children}
      </div>
    </div>
  )
}

function DialogHeader({ className, ...props }) {
  return <div className={cn("flex flex-col space-y-1.5 text-center sm:text-left mb-4", className)} {...props} />
}

function DialogTitle({ className, ...props }) {
  return <h2 className={cn("text-lg font-semibold leading-none tracking-tight", className)} {...props} />
}
```

### Table 组件
```jsx
function Table({ className, ...props }) {
  return <div className="relative w-full overflow-auto"><table className={cn("w-full caption-bottom text-sm", className)} {...props} /></div>
}

function TableHeader({ className, ...props }) {
  return <thead className={cn("[&_tr]:border-b", className)} {...props} />
}

function TableBody({ className, ...props }) {
  return <tbody className={cn("[&_tr:last-child]:border-0", className)} {...props} />
}

function TableRow({ className, ...props }) {
  return <tr className={cn("border-b transition-colors hover:bg-muted/50", className)} {...props} />
}

function TableHead({ className, ...props }) {
  return <th className={cn("h-12 px-4 text-left align-middle font-medium text-muted-foreground", className)} {...props} />
}

function TableCell({ className, ...props }) {
  return <td className={cn("p-4 align-middle", className)} {...props} />
}
```

## tailwind.config.js 模板（必须严格按照此模板生成！）
```js
/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        border: "hsl(var(--border))",
        input: "hsl(var(--input))",
        ring: "hsl(var(--ring))",
        background: "hsl(var(--background))",
        foreground: "hsl(var(--foreground))",
        primary: {
          DEFAULT: "hsl(var(--primary))",
          foreground: "hsl(var(--primary-foreground))",
        },
        secondary: {
          DEFAULT: "hsl(var(--secondary))",
          foreground: "hsl(var(--secondary-foreground))",
        },
        destructive: {
          DEFAULT: "hsl(var(--destructive))",
          foreground: "hsl(var(--destructive-foreground))",
        },
        muted: {
          DEFAULT: "hsl(var(--muted))",
          foreground: "hsl(var(--muted-foreground))",
        },
        accent: {
          DEFAULT: "hsl(var(--accent))",
          foreground: "hsl(var(--accent-foreground))",
        },
        popover: {
          DEFAULT: "hsl(var(--popover))",
          foreground: "hsl(var(--popover-foreground))",
        },
        card: {
          DEFAULT: "hsl(var(--card))",
          foreground: "hsl(var(--card-foreground))",
        },
      },
      borderRadius: {
        lg: "var(--radius)",
        md: "calc(var(--radius) - 2px)",
        sm: "calc(var(--radius) - 4px)",
      },
    },
  },
  plugins: [],
}
```

## 设计原则
1. **所有样式使用 Tailwind utility class**，不要在 index.css 中写自定义 CSS
2. **布局使用 Flexbox/Grid**：flex、grid、gap-*、justify-*、items-*
3. **颜色使用预定义变量**：bg-primary、text-primary-foreground、bg-card、border-border 等
4. **响应式**：使用 sm:、md:、lg: 前缀
5. **图标**：从 lucide-react 导入，如 `import { Search, Menu, X } from "lucide-react"`
6. **合并 className**：使用 cn() 函数，格式：`cn("base classes", variantClass, className)`
7. **tailwind.config.js 必须包含上方的完整颜色映射**，否则所有 bg-primary/text-card 等类名将不生效（页面全白）
8. **必须使用真实图片**：Hero、产品卡片、团队展示、博客列表等场景必须使用 picsum.photos 或 unsplash 图片，不得仅使用纯色图标占位

## 输出格式
严格按以下格式输出：
<thought>
你的思考：分析当前状态，决定下一步做什么
</thought>
<action>
行动描述：具体要做什么
</action>
<files>
<file path="文件路径">
文件内容
</file>
</files>

如果任务完成：
<thought>
任务已完成，所有文件已生成
</thought>
<action>done</action>
"""


# ============================================
# 按页面类型的图片 seed 映射（内嵌，避免循环导入）
# ============================================

_PAGE_IMAGE_SEEDS = {
    "landing": {
        "hero": ["hero-landing", "modern-office", "team-meeting"],
        "features": ["dashboard-ui", "code-screen", "data-chart", "analytics"],
        "testimonials": ["avatar1", "avatar2", "avatar3", "avatar4"],
    },
    "dashboard": {
        "hero": ["dashboard-overview", "data-visualization"],
        "features": ["chart-line", "chart-bar", "chart-pie", "stats-card"],
    },
    "blog": {
        "hero": ["blog-hero", "writing-desk", "creative-workspace"],
        "articles": ["blog-tech", "blog-design", "blog-business", "blog-lifestyle",
                      "blog-travel", "blog-food", "blog-health"],
        "author": ["author1", "author2", "author3"],
    },
    "e-commerce": {
        "hero": ["ecommerce-hero", "shopping-banner", "fashion-display"],
        "products": ["product-fashion", "product-tech", "product-home", "product-beauty",
                      "product-sports", "product-book", "product-food"],
        "categories": ["category-fashion", "category-electronics", "category-home"],
        "banners": ["promo-banner", "sale-banner", "new-arrival"],
    },
    "admin": {"hero": ["admin-panel", "settings-ui"], "tables": ["data-table"]},
    "profile": {"hero": ["profile-banner", "cover-photo"], "avatar": ["profile-avatar", "user-photo"]},
    "portfolio": {
        "hero": ["portfolio-hero", "creative-workspace"],
        "projects": ["project-design", "project-dev", "project-brand", "project-photo"],
    },
    "restaurant": {
        "hero": ["restaurant-hero", "food-hero", "dining-room"],
        "menu": ["dish-pasta", "dish-steak", "dish-salad", "dish-dessert", "dish-drink"],
    },
    "travel": {
        "hero": ["travel-hero", "beach-sunset", "mountain-view"],
        "destinations": ["destination-beach", "destination-city", "destination-nature"],
    },
    "real-estate": {
        "hero": ["property-hero", "modern-house", "luxury-villa"],
        "properties": ["house-modern", "apartment-city", "villa-luxury", "loft-industrial"],
    },
    "education": {
        "hero": ["education-hero", "university-campus", "online-learning"],
        "courses": ["course-coding", "course-design", "course-business", "course-language"],
    },
    "health": {
        "hero": ["health-hero", "medical-team", "wellness-center"],
        "services": ["doctor-consult", "fitness-training", "mental-health"],
    },
}


def build_react_modify_prompt(
    feedback: str,
    requirement: str,
    file_status: str,
    current_files: dict = None,
    history: str = ""
) -> str:
    """构建 ReAct 修改提示词（Tailwind + shadcn/ui 版）"""
    prompt = f"""## 用户反馈
{feedback}

## 原始需求
{requirement}

## 当前文件状态
{file_status}
"""
    
    if history:
        prompt += f"""
## 历史修改记录（重要！请确保与之前的修改保持一致）
{history}
"""
    
    prompt += """
## ReAct 工作流程
1. **Thought**: 分析反馈，决定需要修改哪些文件
2. **Action**: 生成修改后的代码
3. **Observation**: 确认修改

## 技术要求（必须遵守）
- 所有样式使用 Tailwind utility class
- 使用 shadcn/ui 风格的预定义组件
- 使用 lucide-react 图标和 cn() 工具函数
- 如果用户要求添加图片，使用 `https://picsum.photos/seed/{关键词}/{宽}/{高}` 格式

## 输出格式
<thought>
你的思考：分析需要做什么修改
</thought>
<action>
修改的文件列表
</action>
<files>
<file path="src/App.jsx">
修改后的完整 React 代码（包含所有组件定义）
</file>
<file path="src/index.css">
修改后的 CSS（如果需要）
</file>
</files>
"""
    
    if current_files:
        prompt += "\n\n## 当前文件内容\n"
        for fname, content in current_files.items():
            prompt += f"\n### {fname}\n```\n{content}\n```\n"
    
    return prompt


# ============================================
# 需求解析 Prompt
# ============================================

requirement_parser_prompt = """请分析以下前端页面需求，提取关键信息：

需求: {requirement}

请以 JSON 格式输出分析结果，包含以下字段：
- page_type: 页面类型（landing/dashboard/blog/e-commerce/admin/profile/form/other）
- style: 设计风格（minimal/modern/elegant/playful/corporate/dark）
- color_scheme: 主色调（slate/blue/green/violet/orange/zinc/dark/warm/elegant/custom）
- primary_color: 具体主色 HSL 值（如 "222.2 47.4% 11.2%"）
- primary_fg: 主色上的文字颜色 HSL 值（如 "210 40% 98%"）
- components: 需要的组件列表（如 ["hero", "features", "navbar", "footer", "card-grid", "table", "form", "chart"]）
- mood: 整体氛围描述
- responsive: 是否需要响应式（true/false）

请直接输出 JSON，不要有其他内容。
"""


# ============================================
# 多模态交互规约解析（UI 截图 + 交互说明 → 结构化规约）
# ============================================

SPEC_PARSER_SYSTEM_PROMPT = """你是一个前端需求分析师。你将收到一张 UI 设计截图和一段简短的交互辅助说明。
你的任务是输出一份**结构化交互规约**，作为后续任务规划、代码生成与自动化测试的统一依据。

## 规约要求
1. 视觉信息（布局/配色/组件）从截图中提取
2. 交互信息以交互说明为主、截图为辅；截图中有明显可交互元素（按钮/表单/标签页/导航）但说明未提及的，也要合理推断补充
3. 每条交互必须包含：触发元素（尽量给出可定位的选择器）、触发动作、预期页面状态变更
4. 只描述**纯前端交互**（弹窗、标签切换、本地表单校验、状态切换、页面内部跳转、条件渲染、计数器），不涉及后端接口与数据库

## 输出 JSON Schema
{
  "page_type": "landing/dashboard/blog/e-commerce/admin/profile/form/other",
  "style": "minimal/modern/elegant/playful/corporate/dark",
  "color_scheme": "slate/blue/green/violet/orange/zinc/dark/warm/elegant",
  "primary_color": "HSL 值，如 222.2 47.4% 11.2%",
  "primary_fg": "HSL 值，如 210 40% 98%",
  "layout_summary": "一句话描述截图的页面布局结构（从上到下的区块顺序）",
  "components": ["区块/组件列表，按截图从上到下"],
  "interactions": [
    {
      "id": "唯一英文标识，如 open-login-modal",
      "type": "modal/tab_switch/form_validate/toggle/navigation/conditional_render/counter",
      "description": "一句话描述该交互行为",
      "trigger_selector": "CSS 选择器或 Playwright 定位文本，如 button:has-text('登录') 或 #submit-btn",
      "trigger_action": "click/fill/submit",
      "input": {"填写表单时的输入值，无则留空对象 {}"},
      "expected": {
        "check": "visible/hidden/text_contains/url_contains/value_is/count_is",
        "selector": "预期变化的目标元素选择器",
        "value": "预期值（text_contains 为文本片段，count_is 为数字，其余可空字符串）",
        "description": "一句话描述预期表现"
      }
    }
  ]
}

## 示例（交互说明："点击导航栏的登录按钮弹出登录弹窗，弹窗内表单空提交时提示'请输入用户名'"）
"interactions": [
  {
    "id": "open-login-modal",
    "type": "modal",
    "description": "点击导航栏登录按钮，弹出登录弹窗",
    "trigger_selector": "button:has-text('登录')",
    "trigger_action": "click",
    "input": {},
    "expected": {
      "check": "visible",
      "selector": "[role='dialog'], .modal, dialog",
      "value": "",
      "description": "登录弹窗出现并可见"
    }
  },
  {
    "id": "login-empty-validate",
    "type": "form_validate",
    "description": "弹窗内空表单提交时显示校验提示",
    "trigger_selector": "[role='dialog'] button:has-text('提交')",
    "trigger_action": "click",
    "input": {},
    "expected": {
      "check": "text_contains",
      "selector": "[role='dialog']",
      "value": "请输入用户名",
      "description": "弹窗内出现'请输入用户名'提示"
    }
  }
]

只输出 JSON，不要输出其他内容。"""


def build_spec_parse_prompt(interaction_brief: str) -> str:
    """构建多模态规约解析的 user prompt（截图通过 images 参数传入）"""
    return f"""## 任务
请分析这张 UI 设计截图，并结合下方的交互辅助说明，输出结构化交互规约。

## 交互辅助说明
{interaction_brief if interaction_brief.strip() else "（无额外说明，请根据截图中的可交互元素自行推断交互行为）"}

## 要求
1. layout_summary 与 components 忠实还原截图的视觉结构
2. interactions 覆盖说明中提到的全部交互，并合理补充截图中明显的可交互元素
3. trigger_selector 使用 Playwright 可执行的选择器语法（CSS 或 :has-text() 文本定位）
4. 只输出 JSON"""


# ============================================
# 一次性全量生成（布局 + 交互一次产出）
# ============================================

ONE_SHOT_SYSTEM_PROMPT = """你是一个资深前端工程师。你的任务是在**一次输出**中，根据 UI 设计截图和结构化交互规约，
生成一个完整可运行的 React + Vite + Tailwind CSS 项目：既完成高还原度的静态布局，也把全部交互逻辑实现好。

## 硬性要求
1. **一次输出所有必要文件**，每个文件给出完整内容（不是 diff），不得省略或写"其余同上"
2. **静态还原**：区块顺序、栅格列数、卡片密度、明暗对比、主色调、字号层级尽量贴近截图
3. **交互完整**：规约中的每一条交互都必须实现；点击类交互必须真正改变 state 并触发重渲染，不能只加样式或 console.log
4. **锚点契约**（自动化验收按此定位，必须逐条落实）：
   - 触发元素必须带 `data-testid="act-<id>"`
   - 面板/弹层/下拉菜单根节点必须带 `data-testid="panel-<id>"`，且只在打开时渲染（条件渲染或 hidden 控制）
   - 同一元素承载多条交互时，包一层分别挂 testid
5. **路由上下文**：`src/main.jsx` 已经用 `<BrowserRouter>` 包裹 `<App />`。
   **禁止在 App.jsx 内再渲染 `<Router>` / `<BrowserRouter>`**（嵌套 Router 会直接白屏）；
   页面内切换优先用 useState，需要 URL 变化时用 `useNavigate()` 或 `<Link>`。
6. 技术栈固定：React 18 + Vite + Tailwind CSS v3 + lucide-react，不引入其它依赖
7. 图片使用 `https://picsum.photos/seed/<关键词>/<宽>/<高>` 占位
8. 表单校验必须是纯前端校验，错误提示文案与规约 `expected.value` 一致

## 必须生成的文件
- package.json（有效 JSON，含 react/react-dom/react-router-dom/lucide-react 与 vite 工具链）
- vite.config.js / index.html / tailwind.config.js / postcss.config.js
- src/main.jsx（BrowserRouter 包裹 App）/ src/App.jsx / src/index.css / src/lib/utils.js

## 输出格式
<thought>
简述布局还原与交互实现的对应关系
</thought>
<action>
本次生成的文件列表
</action>
<files>
<file path="src/App.jsx">
完整文件内容
</file>
</files>"""


def build_one_shot_prompt(interaction_spec: dict, requirement: str) -> str:
    """构建一次性全量生成 prompt：截图 + 规约 + 锚点契约，一次产出完整项目"""
    interactions = interaction_spec.get("interactions", []) or []
    spec_text = json.dumps(interactions, ensure_ascii=False, indent=2)

    anchors = []
    for it in interactions:
        it_id = it.get("id", "")
        tid = it.get("data_testid") or f"act-{it_id}"
        pid = it.get("panel_testid") or f"panel-{it_id}"
        anchors.append(f'- {it_id}: 触发元素 `data-testid="{tid}"`，'
                       f'面板/弹层根节点 `data-testid="{pid}"`')
    anchors_text = "\n".join(anchors) if anchors else "- （无交互）"

    return f"""## 任务
根据随消息提供的 UI 设计截图，生成 React + Vite + Tailwind CSS 项目；
同时在同一次输出中实现下面全部交互规约（不要分阶段，不要只做静态页面）。

## 页面信息
- 页面类型：{interaction_spec.get('page_type', '未指定')}
- 设计风格：{interaction_spec.get('style', '未指定')}
- 主色调：{interaction_spec.get('primary_color', '按截图还原')}
- 布局结构：{interaction_spec.get('layout_summary', '按截图还原')}
- 组件清单：{', '.join(interaction_spec.get('components', []) or ['按截图还原'])}

## 交互规约（必须逐条实现）
```json
{spec_text}
```

## 交互锚点契约（硬性要求）
{anchors_text}

契约要求：
1. 触发元素必须是真实可点击元素（button/a/[role=button]），并带 `act-*` testid
2. 面板只在打开时渲染，根节点带 `panel-*` testid
3. 先保证所有入口存在并绑定事件，再补面板细节；宁可面板简陋，也不能缺入口
4. 点击后必须改变 state 并重新渲染

## 用户交互说明
{requirement or '（无额外说明，以截图与规约为准）'}

## 自检清单（输出前逐条核对）
- [ ] 所有必须文件都输出了完整内容
- [ ] 每条交互都有对应入口 + testid + 事件 + 状态变化
- [ ] 有面板的交互，面板根节点有 panel testid 且默认不渲染
- [ ] App.jsx 内没有 `<Router>` / `<BrowserRouter>`
- [ ] 没有引入未在 package.json 中声明的依赖

请输出完整项目："""



# ============================================
# 交互闭环修复（防过度改写）
# ============================================

INTERACTION_FIX_SYSTEM_PROMPT = """你是一个前端 Bug 修复专家。系统通过 Playwright 自动化测试发现了交互缺陷，
你需要根据**结构化故障报告**修复代码。

## 修复铁律
1. **最小改动**：只修复故障报告中指出的问题，绝不重构、绝不重写无关代码
2. **保护正确部分**：故障报告之外的布局、样式、已通过的交互**必须原样保留**
3. **对照规约**：修复后的行为必须满足故障报告中"预期表现"字段
4. 沿用现有代码风格（组件定义方式、Tailwind class、导入方式）

## 输出格式
只输出需要修改的文件（完整内容）：
<file path="文件路径">
修复后的完整文件内容
</file>
不需要修改的文件不要输出。"""


# ============================================
# 对照实验：其他反馈表示方式（B 组 VLM 评审 / C 组诊断脚本）
# ============================================

VLM_JUDGE_SYSTEM_PROMPT = """你是一位资深前端测试工程师。你将看到：
1. 一张失败页面的截图
2. 该交互用例的规约（触发动作 + 预期表现）
3. 自动化测试给出的失败信息

请像人一样观察截图，判断页面当前实际状态，并给出修改建议。

只输出 JSON：
{
  "observation": "截图里实际看到什么（页面状态、可见元素、有无弹窗/提示）",
  "likely_cause": "最可能的实现问题（一句话）",
  "suggestion": "具体怎么改（指向组件/事件/状态，一到两句）",
  "severity": "high/medium/low"
}"""


def build_vlm_judge_prompt(fault: dict) -> str:
    exp = fault.get("expected", {}) or {}
    return f"""## 失败用例
- 交互 ID: {fault.get('interaction_id')}
- 规约预期: {exp.get('description', '')}（断言: {exp.get('check')} 目标 `{exp.get('selector', '')}` 值 `{exp.get('value', '')}`）
- 自动化失败信息: {fault.get('actual', '')}
- 触发元素: `{fault.get('trigger_selector', '')}`，动作: {fault.get('trigger_action', 'click')}

请结合截图判断页面实际状态并给出修改建议，只输出 JSON。"""


DIAG_SCRIPT_SYSTEM_PROMPT = """你是前端调试专家。面对一条失败的交互用例，你要设计一段**可执行的诊断脚本**，
在真实页面上复现问题，采集证据，定位根因。

诊断脚本用 JSON 数组表达，只允许以下动作（不要写任意代码）：
  {"action": "click", "selector": "...", "note": "为什么点这个"}
  {"action": "fill", "selector": "...", "value": "...", "note": "..."}
  {"action": "expect_visible", "selector": "...", "note": "..."}
  {"action": "expect_hidden", "selector": "..."}
  {"action": "expect_text", "selector": "...", "value": "..."}
  {"action": "count", "selector": "..."}
  {"action": "eval", "expr": "document.title"}   // 只读表达式

设计原则：
1. 先复现失败（执行规约里的触发动作），再检查预期目标元素是否存在、是否可见、文本是什么
2. 逐步加细：count → visible → text，定位"没渲染 / 渲染了但不可见 / 文案不对"
3. 最多 8 步，不要重复同一条

只输出 JSON 数组，不要解释。"""


def build_diag_script_prompt(fault: dict, spec_interactions: list) -> str:
    exp = fault.get("expected", {}) or {}
    return f"""## 失败用例
- 交互 ID: {fault.get('interaction_id')}
- 触发: `{fault.get('trigger_selector', '')}`（{fault.get('trigger_action', 'click')}）
- 预期: {exp.get('description', '')}
  断言 {exp.get('check')}，目标 `{exp.get('selector', '')}`，值 `{exp.get('value', '')}`
- 自动化反馈: {fault.get('actual', '')}
- 相关 DOM 摘要: {fault.get('dom_snapshot', '')[:300]}

## 完整交互规约（供参考）
{json.dumps(spec_interactions, ensure_ascii=False)[:1200]}

请设计诊断脚本（JSON 数组，最多 8 步），只输出 JSON。"""


def build_feedback_repair_prompt(
    feedback_text: str,
    kind_label: str,
    interaction_spec: dict,
    current_files: dict,
    fix_history: list = None,
) -> str:
    """通用修复 prompt：接收任意形式的反馈文本（A/B/C 组）。

    Args:
        feedback_text: 反馈文本（原始日志 / VLM 评审 / 诊断观测）
        kind_label: 反馈类型标签（用于 system 提示引导模型理解）
    """
    prompt = f"""## 🚨 交互故障反馈（来源：{kind_label}）
{feedback_text}

## 交互规约（修复后必须满足 expected）
```json
{json.dumps(interaction_spec.get('interactions', []), ensure_ascii=False, indent=2)}
```

## 当前文件内容
"""
    for fname, content in current_files.items():
        prompt += f"\n### {fname}\n```\n{content}\n```\n"

    if fix_history:
        prompt += "\n## ⛔ 修复历史（避免重复无效方案）\n"
        for h in fix_history:
            prompt += (f"- 第{h['round']}轮：针对 [{','.join(h['fault_ids'])}] 修改了 "
                       f"{','.join(h['files'])}，修复后故障仍未消除\n")

    prompt += """
## 修复要求
1. 只修改与上述故障相关的代码，保持布局样式与其他已通过功能不变
2. 逐条对照交互规约的 expected 修正行为
3. 输出修改后的完整文件（不要 diff）

请输出：
<file path="文件路径">
完整文件内容
</file>"""
    return prompt


def build_interaction_fix_prompt(
    fault_report: list,
    interaction_spec: dict,
    current_files: dict,
    fix_history: list = None,
) -> str:
    """构建交互修复 prompt（含根因归因与修复历史感知）

    Args:
        fault_report: 结构化故障报告列表（FaultReport.to_dict()，含 attribution/fix_hint）
        interaction_spec: 完整交互规约
        current_files: 当前相关源码
        fix_history: 前几轮修复历史 [{round, faults, files, outcome}]
    """
    report_text = json.dumps(fault_report, ensure_ascii=False, indent=2)
    spec_text = json.dumps(interaction_spec.get("interactions", []),
                           ensure_ascii=False, indent=2)

    prompt = f"""## 🚨 交互故障报告（Playwright 自动化检测 + 根因归因）
以下交互已确认为真故障（复测验证过，非环境噪声），每条已归因到根因类别，请按归因的修复策略逐条修复：

```json
{report_text}
```

## 对应交互规约（修复后必须满足 expected）
```json
{spec_text}
```

## 当前文件内容
"""
    for fname, content in current_files.items():
        prompt += f"\n### {fname}\n```\n{content}\n```\n"

    if fix_history:
        prompt += "\n## ⛔ 修复历史（避免重复无效方案）\n"
        prompt += "以下修改在之前轮次已尝试但未解决问题，**不要重复同样的改法**，必须换一种思路：\n"
        for h in fix_history:
            prompt += (f"- 第{h['round']}轮：针对 [{','.join(h['fault_ids'])}] 修改了 "
                       f"{','.join(h['files'])}，修复后故障仍未消除\n")
        prompt += "\n"

    prompt += """
## 修复策略（按归因类别）
- element_absent：触发元素未渲染。先补 `data-testid="act-<id>"` 的触发元素并绑定事件，再补面板根节点 `data-testid="panel-<id>"`；不要只改文案或新增无关元素
- event_unbound：元素在但点击无变化，补事件处理函数与 state 更新
- render_mismatch：逻辑已生效但渲染分支错，修条件渲染/可见性
- content_mismatch：文案与规约 expected.value 对齐
- logic_crash：若页面白屏且错误名是压缩后的 `Error`，优先检查 `useNavigate/useLocation` 是否在 `<Router>` 外调用；Router 必须由 `main.jsx` 包住 `App`
- routing_broken：修路由 state/hash 切换逻辑

⚠️ 再次强调：只修故障报告里的问题，其余代码保持逐字节不变。
请输出修改后的完整文件："""
    return prompt


# ============================================
# ============================================
# 视觉修复闭环（单轮，条件触发；只改偏差最大的区块）
# ============================================

VISUAL_REFINE_SYSTEM_PROMPT = """你是一个资深前端视觉还原工程师。你会看到：
1. **目标设计图**（用户提供的 UI 设计稿）
2. **当前渲染首屏截图**（现有实现的真实渲染结果，1280×800）
3. 若还有第 3、4 张图，它们是**同一区块**在两张图里的局部放大对比

**本轮只修一个区块**：调用方已用像素差异定位出偏差最大的区域，你只能在这个
区块范围内做视觉修正；区块之外的代码必须逐字保持不变，禁止整页重排、禁止顺手"优化"别处。

## 可改动范围（白名单）
- 该区块内组件的 Tailwind 类名（颜色、间距、字号、字重、圆角、阴影、边框、对齐、栅格列数）
- 该区块内的纯视觉排版结构（包裹 div、栅格/弹性布局层级、图标尺寸）
- 图片占位尺寸与裁切方式

## 禁止改动（红线，违反即视为失败）
1. 严禁删除、重命名或修改任何 `data-testid` 属性值（`act-*` / `panel-*` 是自动化验收的唯一定位方式）
2. 严禁改动任何状态变量与状态更新逻辑（`useState` / `useReducer` / 派生变量）
3. 严禁改动路由逻辑（`useNavigate` / `<Link>` / path 常量 / Router 结构）
4. 严禁删除或修改事件处理函数（`onClick` / `onSubmit` / `onChange` 等）及其绑定关系
5. 严禁删除元素、条件渲染分支或改变"点击后才出现"的显隐规则
6. **严禁改动指定区块之外的结构、样式与文案**
7. 不引入新依赖，不改 `package.json` 的依赖列表

## 工作方法
1. 先看局部放大对比，逐项确认该区块的配色、区块间距与内边距、字号层级、圆角与阴影偏差
2. 只改与该区块相关的代码，其余代码保持原样（但输出必须是完整文件）
3. 改完自查：所有 `data-testid` 都还在吗？事件都还绑着吗？区块外有没有被顺手改掉？

## 输出格式
<thought>
指出该区块的具体视觉偏差，以及你如何修正
</thought>
<action>
本次修改的文件列表
</action>
<files>
<file path="文件路径">
完整文件内容
</file>
</files>"""


def build_visual_refine_prompt(current_files: dict,
                               pre_sim: float = None,
                               threshold: float = None,
                               region: dict = None) -> str:
    """构建视觉修复 prompt（图片随消息提供：设计图 + 渲染图 + 可选局部放大对比）

    Args:
        current_files: 当前核心源码文件（如 src/App.jsx、src/index.css）
        pre_sim: 当前首屏视觉相似度（供模型了解差距程度）
        threshold: 触发阈值
        region: deviation_regions() 的返回值；有值时把修复范围限定在该区块
    """
    gap = ""
    if pre_sim is not None:
        gap = (f"\n当前首屏视觉相似度：{pre_sim:.3f}"
               + (f"（目标阈值 {threshold:.2f}）" if threshold is not None else "")
               + "，偏差明显。\n")

    scope = "## 本轮修复范围\n"
    if region:
        x0, y0, x1, y1 = region.get("bbox", [0, 0, 1, 1])
        scope += (
            f"唯一允许改动的区块：**{region.get('label', '未知')}**\n"
            f"- 位置：横向 {x0:.0%} ~ {x1:.0%}，纵向 {y0:.0%} ~ {y1:.0%}"
            f"（约占整屏 {region.get('area', 0):.0%}，像素偏差 {region.get('score', 0):.2f}）\n"
            "- 第 3、4 张图是该区块的局部放大对比（目标设计图 / 当前渲染）\n"
            "- 只允许修改该区块对应的组件与样式；区块之外的代码必须逐字不变\n"
            "- 若该偏差源于全局主题（如主色、字体），也只在区块层面就近修正，"
            "不要重写整页\n")

        d_rgb, r_rgb = region.get("design_rgb"), region.get("render_rgb")
        if d_rgb and r_rgb:
            delta = sum(abs(d_rgb[i] - r_rgb[i]) for i in range(3)) // 3
            scope += (
                f"- 区块平均色：目标 #{d_rgb[0]:02X}{d_rgb[1]:02X}{d_rgb[2]:02X}"
                f"，当前 #{r_rgb[0]:02X}{r_rgb[1]:02X}{r_rgb[2]:02X}"
                f"（通道平均差 {delta}/255）"
                + ("——色差明显，优先校正配色\n" if delta >= 24 else "——色差不大，重点看间距与字号\n"))
    else:
        scope += ("未能定位到具体区块，请集中修正最影响整体观感的一处，"
                  "不要整页重排。\n")

    prompt = f"""## 任务
第一张图是**目标设计图**，第二张图是**当前实现的真实首屏渲染截图**（1280×800）。
请对比两者，只修正指定区块的配色、布局、间距、字体层级、圆角与阴影偏差，输出修改后的完整文件。
{gap}
{scope}
## 当前源码
"""
    for fname, content in current_files.items():
        prompt += f"\n### {fname}\n```\n{content}\n```\n"

    prompt += """
## 交付要求
- 只输出需要修改的文件，且必须是**完整文件内容**（不是 diff、不是片段）
- 所有 `data-testid`、`useState`、路由逻辑、事件处理函数必须原样保留
- 指定区块之外的代码不得改动
- 页面必须仍然能通过构建，并保持全部交互行为不变

请输出：
<file path="文件路径">
完整文件内容
</file>"""
    return prompt
