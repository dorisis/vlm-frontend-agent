"""
配置文件 - 默认模板和常量
基于 Tailwind CSS + shadcn/ui 组件体系
"""

# ============================================
# 默认配置文件
# ============================================

DEFAULT_PACKAGE_JSON = """{
  "name": "frontend-app",
  "private": true,
  "version": "0.0.0",
  "type": "module",
  "scripts": {
    "dev": "vite",
    "build": "vite build",
    "preview": "vite preview"
  },
  "dependencies": {
    "react": "^18.2.0",
    "react-dom": "^18.2.0",
    "react-router-dom": "^6.22.0",
    "lucide-react": "^0.300.0"
  },
  "devDependencies": {
    "@vitejs/plugin-react": "^4.2.1",
    "vite": "^5.1.0",
    "tailwindcss": "^3.4.1",
    "postcss": "^8.4.33",
    "autoprefixer": "^10.4.17",
    "clsx": "^2.1.0",
    "tailwind-merge": "^2.2.0",
    "class-variance-authority": "^0.7.0"
  }
}"""

DEFAULT_VITE_CONFIG = """import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
})
"""

DEFAULT_INDEX_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>App</title>
  </head>
  <body class="antialiased">
    <div id="root"></div>
    <script type="module" src="/src/main.jsx"></script>
  </body>
</html>
"""

DEFAULT_MAIN_JSX = """import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App.jsx'
import './index.css'

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
"""

DEFAULT_APP_JSX = """import React from 'react'

export default function App() {
  return (
    <div className="min-h-screen bg-white flex items-center justify-center">
      <h1 className="text-3xl font-bold text-slate-900">Hello World</h1>
    </div>
  )
}
"""

DEFAULT_INDEX_CSS = """@tailwind base;
@tailwind components;
@tailwind utilities;

@layer base {
  body {
    @apply bg-white text-slate-900;
    margin: 0;
  }
}

/* shadcn/ui 基础 CSS 变量 */
:root {
  --background: 0 0% 100%;
  --foreground: 222.2 84% 4.9%;
  --card: 0 0% 100%;
  --card-foreground: 222.2 84% 4.9%;
  --popover: 0 0% 100%;
  --popover-foreground: 222.2 84% 4.9%;
  --primary: 222.2 47.4% 11.2%;
  --primary-foreground: 210 40% 98%;
  --secondary: 210 40% 96.1%;
  --secondary-foreground: 222.2 47.4% 11.2%;
  --muted: 210 40% 96.1%;
  --muted-foreground: 215.4 16.3% 46.9%;
  --accent: 210 40% 96.1%;
  --accent-foreground: 222.2 47.4% 11.2%;
  --destructive: 0 84.2% 60.2%;
  --destructive-foreground: 210 40% 98%;
  --border: 214.3 31.8% 91.4%;
  --input: 214.3 31.8% 91.4%;
  --ring: 222.2 84% 4.9%;
  --radius: 0.5rem;
}

@layer base {
  * {
    @apply border-[hsl(var(--border))];
  }
}
"""

# shadcn/ui 工具函数
DEFAULT_CN_UTILS = """import { clsx } from "clsx"
import { twMerge } from "tailwind-merge"

export function cn(...inputs) {
  return twMerge(clsx(inputs))
}
"""

DEFAULT_TAILWIND_CONFIG = """/** @type {import('tailwindcss').Config} */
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
"""

DEFAULT_POSTCSS_CONFIG = """export default {
  plugins: {
    tailwindcss: {},
    autoprefixer: {},
  },
}
"""

# 默认文件字典
DEFAULT_FILES = {
    "package.json": DEFAULT_PACKAGE_JSON,
    "vite.config.js": DEFAULT_VITE_CONFIG,
    "index.html": DEFAULT_INDEX_HTML,
    "tailwind.config.js": DEFAULT_TAILWIND_CONFIG,
    "postcss.config.js": DEFAULT_POSTCSS_CONFIG,
    "src/main.jsx": DEFAULT_MAIN_JSX,
    "src/App.jsx": DEFAULT_APP_JSX,
    "src/index.css": DEFAULT_INDEX_CSS,
    "src/lib/utils.js": DEFAULT_CN_UTILS,
}

# 必要文件列表
REQUIRED_FILES = [
    "package.json",
    "vite.config.js",
    "index.html",
    "tailwind.config.js",
    "postcss.config.js",
    "src/main.jsx",
    "src/App.jsx",
    "src/index.css",
]

# 可选文件（生成了更好）
OPTIONAL_FILES = [
    "src/lib/utils.js",
]

# ============================================
# 交互规约（结构化 spec）相关常量
# ============================================

# 支持的纯前端交互类型（开题边界：不含后端接口交互）
INTERACTION_TYPES = [
    "modal",           # 弹窗 打开/关闭
    "tab_switch",      # 标签页切换
    "form_validate",   # 本地表单校验
    "toggle",          # 开关/按钮状态切换（如暗色模式、展开收起）
    "navigation",      # 页面内部路由跳转
    "conditional_render",  # 条件渲染（如点击后出现新内容）
    "counter",         # 计数器（购物车数量、点赞数等）
]

# 交互预期断言类型（Playwright 校验用）
ASSERTION_TYPES = [
    "visible",        # 元素可见
    "hidden",         # 元素不可见/不存在
    "text_contains",  # 元素文本包含指定内容
    "url_contains",   # 当前 URL 包含指定片段
    "value_is",       # 表单值等于指定内容
    "count_is",       # 匹配元素数量
]

# 交互故障类型（用于故障报告分类）
FAULT_TYPES = [
    "no_response",        # 点击无响应（预期变化未发生）
    "js_error",           # 交互触发 JS 异常
    "wrong_content",      # 交互发生了但内容/文本与预期不符
    "element_missing",    # 触发元素找不到（选择器无匹配）
    "timeout",            # 页面/用例执行超时
    "navigation_failed",  # 跳转失败
    "false_positive",     # 疑似环境噪声导致的假故障
]

# ============================================
# 创新点：置信度门控的故障甄别与根因归因
# （常量实体在 utils/interaction_constants.py——零依赖模块，
#   此处 re-export 保持对外 API 不变）
# ============================================

from utils.interaction_constants import (  # noqa: F401
    INTERACTION_PAGE_TIMEOUT,
    INTERACTION_ACTION_TIMEOUT,
    PREVIEW_PORT_RANGE,
    FAULT_CONFIDENCE_RETEST,
    ATTRIBUTION_TYPES,
    ATTRIBUTION_FIX_STRATEGY,
)

# 交互闭环迭代上限（对应开题"约束最大迭代重试轮次"）
INTERACTION_MAX_ITERATIONS = 3

# 配色方案（Tailwind 颜色变量版）
COLOR_SCHEMES = {
    "blue": {
        "primary": "222.2 47.4% 11.2%",
        "primary_fg": "210 40% 98%",
        "bg": "0 0% 100%",
        "text": "222.2 84% 4.9%",
        "tailwind_class": "slate",
    },
    "green": {
        "primary": "142.1 76.2% 36.3%",
        "primary_fg": "355.7 100% 97.3%",
        "bg": "0 0% 100%",
        "text": "240 5.9% 10%",
        "tailwind_class": "emerald",
    },
    "purple": {
        "primary": "262.1 83.3% 57.8%",
        "primary_fg": "210 20% 98%",
        "bg": "0 0% 100%",
        "text": "224 71.4% 4.1%",
        "tailwind_class": "violet",
    },
    "dark": {
        "primary": "217.2 91.2% 59.8%",
        "primary_fg": "222.2 47.4% 11.2%",
        "bg": "222.2 84% 4.9%",
        "text": "210 40% 98%",
        "tailwind_class": "slate",
    },
    "warm": {
        "primary": "24.6 95% 53.1%",
        "primary_fg": "60 9.1% 97.8%",
        "bg": "0 0% 100%",
        "text": "20 14.3% 4.1%",
        "tailwind_class": "orange",
    },
    "elegant": {
        "primary": "0 0% 9%",
        "primary_fg": "0 0% 98%",
        "bg": "0 0% 100%",
        "text": "0 0% 3.9%",
        "tailwind_class": "zinc",
    },
}
