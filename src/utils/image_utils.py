"""
图片 URL 生成工具
为不同页面类型和组件提供匹配的占位图片 URL，无需 API Key。
"""

from typing import List, Dict, Optional

# ============================================
# 按页面类型推荐的图片 seed 列表
# ============================================

PAGE_IMAGE_SEEDS: Dict[str, Dict[str, List[str]]] = {
    "landing": {
        "hero": ["hero-landing", "modern-office", "team-meeting", "startup-workspace"],
        "features": ["dashboard-ui", "code-screen", "data-chart", "analytics", "mobile-app"],
        "testimonials": ["avatar1", "avatar2", "avatar3", "avatar4"],
        "cta": ["cta-banner", "get-started"],
    },
    "dashboard": {
        "hero": ["dashboard-overview", "data-visualization"],
        "charts": ["chart-line", "chart-bar", "chart-pie"],
        "cards": ["stats-card", "metric-card", "progress-card"],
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
    "admin": {
        "hero": ["admin-panel", "settings-ui"],
        "tables": ["data-table", "user-list"],
    },
    "profile": {
        "hero": ["profile-banner", "cover-photo"],
        "avatar": ["profile-avatar", "user-photo"],
        "gallery": ["gallery1", "gallery2", "gallery3"],
    },
    "form": {
        "hero": ["form-banner", "signup-hero"],
    },
    "portfolio": {
        "hero": ["portfolio-hero", "creative-workspace"],
        "projects": ["project-design", "project-dev", "project-brand", "project-photo"],
        "about": ["about-me", "designer-desk"],
    },
    "restaurant": {
        "hero": ["restaurant-hero", "food-hero", "dining-room"],
        "menu": ["dish-pasta", "dish-steak", "dish-salad", "dish-dessert", "dish-drink"],
        "gallery": ["food-gallery1", "food-gallery2", "food-gallery3"],
    },
    "travel": {
        "hero": ["travel-hero", "beach-sunset", "mountain-view"],
        "destinations": ["destination-beach", "destination-city", "destination-nature",
                          "destination-culture"],
        "gallery": ["travel-photo1", "travel-photo2", "travel-photo3"],
    },
    "real-estate": {
        "hero": ["property-hero", "modern-house", "luxury-villa"],
        "properties": ["house-modern", "apartment-city", "villa-luxury",
                        "loft-industrial", "cottage-country"],
        "agents": ["agent1", "agent2", "agent3"],
    },
    "education": {
        "hero": ["education-hero", "university-campus", "online-learning"],
        "courses": ["course-coding", "course-design", "course-business", "course-language"],
        "instructors": ["instructor1", "instructor2", "instructor3"],
    },
    "health": {
        "hero": ["health-hero", "medical-team", "wellness-center"],
        "services": ["doctor-consult", "fitness-training", "mental-health"],
        "team": ["doctor1", "doctor2", "nurse1"],
    },
}


def get_image_url(
    seed: str,
    width: int = 800,
    height: int = 600,
    service: str = "picsum",
    grayscale: bool = False,
    blur: bool = False,
) -> str:
    """
    生成占位图片 URL。

    Args:
        seed: 图片种子（同一 seed 始终返回相同图片）
        width: 宽度（像素）
        height: 高度（像素）
        service: 图片服务 ("picsum" 或 "unsplash")
        grayscale: 是否灰度
        blur: 是否模糊

    Returns:
        图片 URL 字符串
    """
    if service == "unsplash":
        url = f"https://source.unsplash.com/{width}x{height}/?{seed}"
    else:
        url = f"https://picsum.photos/seed/{seed}/{width}/{height}"
        params = []
        if grayscale:
            params.append("grayscale")
        if blur:
            params.append("blur")
        if params:
            url += "?" + "&".join(params)
    return url


def get_images_for_page(
    page_type: str,
    count: int = 6,
) -> Dict[str, List[str]]:
    """
    根据页面类型获取推荐的图片 URL 列表。

    Args:
        page_type: 页面类型
        count: 每种场景最多返回几张

    Returns:
        {"hero": ["url1", ...], "features": ["url1", ...], ...}
    """
    seeds = PAGE_IMAGE_SEEDS.get(page_type, PAGE_IMAGE_SEEDS["landing"])
    result = {}
    for category, seed_list in seeds.items():
        result[category] = [
            get_image_url(f"{page_type}-{seed}", 800, 600)
            for seed in seed_list[:count]
        ]
    return result


def build_image_suggestions(page_type: str, components: List[str]) -> str:
    """
    根据页面类型和组件生成图片使用建议文本，注入到生成 prompt 中。

    Args:
        page_type: 页面类型
        components: 需要的组件列表

    Returns:
        图片建议文本
    """
    seeds = PAGE_IMAGE_SEEDS.get(page_type, PAGE_IMAGE_SEEDS["landing"])

    suggestions = []
    suggestions.append("## 🌄 图片使用建议（请务必在生成代码中使用图片！）\n")

    # Hero 图片
    if "hero" in seeds:
        hero_seeds = seeds["hero"]
        suggestions.append("### Hero 区域配图")
        for s in hero_seeds[:2]:
            suggestions.append(f"- `{get_image_url(f'{page_type}-{s}', 1200, 600)}` (1200x600)")
        suggestions.append("")

    # 功能/特性图片
    if "features" in seeds:
        feat_seeds = seeds["features"]
        suggestions.append("### 特性/功能区域配图")
        for s in feat_seeds[:3]:
            suggestions.append(f"- `{get_image_url(f'{page_type}-{s}', 400, 300)}` (400x300)")
        suggestions.append("")

    # 产品图片
    if "products" in seeds:
        prod_seeds = seeds["products"]
        suggestions.append("### 产品/卡片配图")
        for s in prod_seeds[:4]:
            suggestions.append(f"- `{get_image_url(f'{page_type}-{s}', 600, 400)}` (600x400)")
        suggestions.append("")

    # 团队/头像图片
    if "testimonials" in seeds or "team" in seeds:
        team_seeds = seeds.get("testimonials", seeds.get("team", []))
        suggestions.append("### 团队/用户头像")
        for s in team_seeds[:4]:
            suggestions.append(f"- `{get_image_url(f'{page_type}-{s}', 200, 200)}` (200x200, 圆形头像)")
        suggestions.append("")

    # 博客/文章图片
    if "articles" in seeds:
        article_seeds = seeds["articles"]
        suggestions.append("### 文章/博客封面")
        for s in article_seeds[:4]:
            suggestions.append(f"- `{get_image_url(f'{page_type}-{s}', 800, 400)}` (800x400)")
        suggestions.append("")

    suggestions.append("### img 标签模板")
    suggestions.append("""```jsx
<img
  src="图片URL"
  alt="描述文字"
  className="w-full h-48 object-cover rounded-lg"
  loading="lazy"
  onError={(e) => {
    e.target.style.display = 'none'
    e.target.parentElement.classList.add('bg-gradient-to-br', 'from-muted/50', 'to-muted/20')
  }}
/>
```""")

    return "\n".join(suggestions)


# ============================================
# 便捷 URL 生成
# ============================================

def hero_image(page_type: str, index: int = 0) -> str:
    """获取 Hero 图片 URL"""
    seeds = PAGE_IMAGE_SEEDS.get(page_type, PAGE_IMAGE_SEEDS["landing"]).get("hero", ["hero"])
    seed = f"{page_type}-{seeds[index % len(seeds)]}"
    return get_image_url(seed, 1200, 600)


def avatar_image(seed: str, size: int = 200) -> str:
    """获取头像图片 URL"""
    return get_image_url(seed, size, size)


def card_image(category: str, index: int = 0, width: int = 600, height: int = 400) -> str:
    """获取卡片配图 URL"""
    return get_image_url(f"card-{category}-{index}", width, height)


def gallery_image(page_type: str, index: int = 0, width: int = 800, height: int = 600) -> str:
    """获取图库图片 URL"""
    seeds = PAGE_IMAGE_SEEDS.get(page_type, {}).get("gallery", PAGE_IMAGE_SEEDS.get("landing", {}).get("gallery", ["gallery"]))
    seed = f"{page_type}-{seeds[index % len(seeds)]}"
    return get_image_url(seed, width, height)
