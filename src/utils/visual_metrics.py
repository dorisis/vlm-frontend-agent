"""
首屏截图采集 + 视觉相似度计算（零第三方依赖）

从 benchmark/eval_i2c.py 提取出来的公共实现：离线评测与在线视觉修复闭环
共用同一套截图参数与相似度算法，避免两套指标口径漂移。

对外接口：
    capture_first_screen(url, path)      启动无头浏览器采集首屏截图（含白屏判定）
    image_similarity(path_a, path_b)     PNG 像素 MAE + 颜色直方图相似度（0~1）
    decode_png(path)                     极简 PNG 解码（8bit，非隔行）
"""

import os
import zlib
import struct


# ============================================================
# 极简 PNG 解码（8bit，非隔行）→ 用于粗粒度视觉相似度
# ============================================================

def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def decode_png(path: str):
    """返回 (width, height, channels, rows[list[bytearray]])；不支持时抛异常"""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not png")

    pos, width, height, depth, ctype, interlace = 8, 0, 0, 0, 0, 0
    idat = b""
    palette = b""
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctag = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctag == b"IHDR":
            width, height, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
        elif ctag == b"PLTE":
            palette = chunk
        elif ctag == b"IDAT":
            idat += chunk
        elif ctag == b"IEND":
            break

    if depth != 8 or interlace != 0:
        raise ValueError(f"unsupported png depth={depth} interlace={interlace}")

    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if channels is None:
        raise ValueError(f"unsupported color type {ctype}")

    raw = zlib.decompress(idat)
    stride = width * channels
    rows, prev = [], bytearray(stride)
    p = 0
    for _ in range(height):
        ftype = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        if ftype == 1:
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                ul = prev[i - channels] if i >= channels else 0
                line[i] = (line[i] + _paeth(left, prev[i], ul)) & 0xFF
        rows.append(line)
        prev = line

    if ctype == 3:  # 调色板 → RGB
        rgb_rows = []
        for line in rows:
            out = bytearray()
            for idx in line:
                base = idx * 3
                out += palette[base:base + 3]
            rgb_rows.append(out)
        return width, height, 3, rgb_rows

    return width, height, channels, rows


def _resize_rgb(width, height, channels, rows, n=64):
    """块平均缩放到 n×n（各向异性拉伸，仅作粗粒度代理指标）"""
    out = []
    for gy in range(n):
        y0 = int(gy * height / n)
        y1 = max(y0 + 1, int((gy + 1) * height / n))
        for gx in range(n):
            x0 = int(gx * width / n)
            x1 = max(x0 + 1, int((gx + 1) * width / n))
            r = g = b = cnt = 0
            for y in range(y0, min(y1, height)):
                line = rows[y]
                for x in range(x0, min(x1, width)):
                    base = x * channels
                    r += line[base]
                    g += line[base + 1] if channels >= 3 else line[base]
                    b += line[base + 2] if channels >= 3 else line[base]
                    cnt += 1
            cnt = cnt or 1
            out.append((r // cnt, g // cnt, b // cnt))
    return out


def image_similarity(path_a: str, path_b: str) -> dict:
    """返回 {mae, mae_score, hist_score, score}；失败时抛异常"""
    a = _resize_rgb(*decode_png(path_a))
    b = _resize_rgb(*decode_png(path_b))

    mae = sum(abs(x[i] - y[i]) for x, y in zip(a, b) for i in range(3)) / (len(a) * 3)
    mae_score = max(0.0, 1.0 - mae / 255.0)

    def hist(img):
        h = [[0] * 16 for _ in range(3)]
        for px in img:
            for c in range(3):
                h[c][px[c] >> 4] += 1
        total = float(len(img))
        return [[v / total for v in ch] for ch in h]

    ha, hb = hist(a), hist(b)
    hist_score = sum(min(ha[c][i], hb[c][i]) for c in range(3) for i in range(16)) / 3.0

    return {
        "mae": round(mae, 2),
        "mae_score": round(mae_score, 4),
        "hist_score": round(hist_score, 4),
        "score": round(0.5 * mae_score + 0.5 * hist_score, 4),
    }


# ============================================================
# 偏差定位：找出视觉差异最大的区块（视觉修复只改这一块）
# ============================================================

def _encode_png(width: int, height: int, rows: list) -> bytes:
    """极简 PNG 编码（8bit RGB，filter=0）"""
    raw = bytearray()
    for row in rows:
        raw.append(0)
        raw += row[:width * 3]

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))


def _region_label(cx: float, cy: float) -> str:
    """把归一化中心点翻译成中文方位（给 prompt 用）"""
    vertical = "顶部" if cy < 0.34 else ("中部" if cy < 0.67 else "底部")
    horizontal = "左侧" if cx < 0.34 else ("中央" if cx < 0.67 else "右侧")
    return vertical + horizontal


def deviation_regions(design_path: str, render_path: str,
                      grid: int = 8, max_span: int = 3,
                      min_area: float = 0.12) -> dict:
    """在 grid×grid 的粗网格上比对两张图，返回偏差最大的区块。

    流程：块平均缩放到 grid×grid → 逐格 RGB 平均绝对差 → 取最差格 →
    向偏差≥最差 50% 的相邻格扩散（限制 max_span 格）→ 加半格 padding。

    Returns:
        {"bbox": [x0, y0, x1, y1] 归一化坐标, "label": "中部右侧",
         "score": 归一化偏差 0~1, "area": 区块占总面积比例, "grid": grid}
    """
    a = _resize_rgb(*decode_png(design_path), n=grid)
    b = _resize_rgb(*decode_png(render_path), n=grid)

    dev = [[sum(abs(a[gy * grid + gx][c] - b[gy * grid + gx][c])
                for c in range(3)) / (3 * 255.0)
            for gx in range(grid)] for gy in range(grid)]

    worst = max((dev[gy][gx], gy, gx) for gy in range(grid) for gx in range(grid))
    worst_val, gy0, gx0 = worst
    threshold = worst_val * 0.5
    top, bottom, left, right = gy0, gy0, gx0, gx0

    changed = True
    while changed:
        changed = False
        if top > 0 and bottom - top + 1 < max_span and dev[top - 1][gx0] >= threshold:
            top -= 1
            changed = True
        if bottom < grid - 1 and bottom - top + 1 < max_span and dev[bottom + 1][gx0] >= threshold:
            bottom += 1
            changed = True
        if left > 0 and right - left + 1 < max_span and dev[gy0][left - 1] >= threshold:
            left -= 1
            changed = True
        if right < grid - 1 and right - left + 1 < max_span and dev[gy0][right + 1] >= threshold:
            right += 1
            changed = True

    pad = 0.5 / grid
    x0 = max(0.0, left / grid - pad)
    y0 = max(0.0, top / grid - pad)
    x1 = min(1.0, (right + 1) / grid + pad)
    y1 = min(1.0, (bottom + 1) / grid + pad)

    # 区块太小时按中心等比放大：只修 5% 面积的角落，全局分数几乎不动，
    # 等于白花一次 VLM 调用；下限 12%，上限 40%（避免退化成整页重写）
    area = (x1 - x0) * (y1 - y0)
    if area < min_area:
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        scale = (min_area / max(area, 1e-6)) ** 0.5
        half_w = min(0.5, (x1 - x0) / 2 * scale)
        half_h = min(0.5, (y1 - y0) / 2 * scale)
        x0, x1 = max(0.0, cx - half_w), min(1.0, cx + half_w)
        y0, y1 = max(0.0, cy - half_h), min(1.0, cy + half_h)

    # 区块平均色：给 VLM 一个可执行的"配色偏差"线索（蓝 vs 紫这种一眼可见）
    cy0, cy1 = int(y0 * grid), max(int(y1 * grid), int(y0 * grid) + 1)
    cx0, cx1 = int(x0 * grid), max(int(x1 * grid), int(x0 * grid) + 1)

    def mean_rgb(img: list) -> tuple:
        cells = [img[gy * grid + gx]
                 for gy in range(cy0, min(cy1, grid))
                 for gx in range(cx0, min(cx1, grid))]
        if not cells:
            return (0, 0, 0)
        return tuple(round(sum(c[i] for c in cells) / len(cells)) for i in range(3))

    design_rgb, render_rgb = mean_rgb(a), mean_rgb(b)

    return {
        "bbox": [round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3)],
        "label": _region_label((x0 + x1) / 2, (y0 + y1) / 2),
        "score": round(worst_val, 3),
        "area": round((x1 - x0) * (y1 - y0), 3),
        "grid": grid,
        "design_rgb": design_rgb,
        "render_rgb": render_rgb,
    }


def crop_region(src_path: str, dst_path: str, bbox: list,
                size: tuple = (640, 480)) -> str:
    """按归一化 bbox 裁切并缩放到统一尺寸，输出 PNG（供 VLM 看局部细节）"""
    width, height, channels, rows = decode_png(src_path)
    x0 = max(0, min(width - 1, int(bbox[0] * width)))
    y0 = max(0, min(height - 1, int(bbox[1] * height)))
    x1 = max(x0 + 1, min(width, int(round(bbox[2] * width))))
    y1 = max(y0 + 1, min(height, int(round(bbox[3] * height))))
    cw, chh = x1 - x0, y1 - y0
    tw, th = size

    out_rows = []
    for gy in range(th):
        sy = y0 + min(chh - 1, int((gy + 0.5) * chh / th))
        line = rows[sy]
        buf = bytearray()
        for gx in range(tw):
            sx = x0 + min(cw - 1, int((gx + 0.5) * cw / tw))
            base = sx * channels
            if channels >= 3:
                buf += bytes((line[base], line[base + 1], line[base + 2]))
            else:
                v = line[base]
                buf += bytes((v, v, v))
        out_rows.append(buf)

    parent = os.path.dirname(os.path.abspath(dst_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(dst_path, "wb") as f:
        f.write(_encode_png(tw, th, out_rows))
    return dst_path


# ============================================================
# 首屏截图采集
# ============================================================

class ScreenshotSession:
    """可复用的截图会话：浏览器只启动一次，可连续采集多张首屏截图。

    视觉修复需要在"修复前/修复后"各采一张，中间还要重新构建 dist，
    所以每次 shoot 都新建 context（干净缓存 + 重新加载页面），但复用同一 Chromium。

    若调用方已有 Playwright 会话（如离线评测在同一进程内驱动浏览器），
    可通过 browser 传入复用，避免嵌套 sync_playwright 触发
    "Sync API inside the asyncio loop" 报错；此时本会话不负责关闭该浏览器。
    """

    def __init__(self, viewport: tuple = (1280, 800), wait_ms: int = 1200,
                 browser=None):
        self.viewport = viewport
        self.wait_ms = wait_ms
        self._own_playwright = None
        self._own_browser = None
        self._browser = browser

    def __enter__(self) -> "ScreenshotSession":
        if self._browser is not None:      # 复用外部浏览器
            return self
        from playwright.sync_api import sync_playwright
        self._own_playwright = sync_playwright().start()
        self._own_browser = self._own_playwright.chromium.launch(headless=True)
        self._browser = self._own_browser
        return self

    def __exit__(self, *exc_info) -> bool:
        try:
            if self._own_browser:
                self._own_browser.close()
            if self._own_playwright:
                self._own_playwright.stop()
        except Exception:
            pass
        self._own_browser = None
        self._own_playwright = None
        self._browser = None
        return False

    def shoot(self, url: str, path: str) -> tuple:
        """采集一张首屏截图，返回 (path, blank)"""
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)

        width, height = self.viewport
        ctx = self._browser.new_context(
            viewport={"width": width, "height": height})
        try:
            page = ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(self.wait_ms)
            page.screenshot(path=path)
            children = page.evaluate(
                "() => (document.querySelector('#root') || document.body)"
                ".children.length")
        finally:
            ctx.close()
        return path, not bool(children)

    def close(self) -> None:
        self.__exit__(None, None, None)


def capture_first_screen(url: str, path: str,
                         viewport: tuple = (1280, 800),
                         wait_ms: int = 1200,
                         browser=None) -> tuple:
    """采集单张首屏截图（默认内部起一次浏览器，用完即关）。

    Args:
        url: 已启动的页面地址（如 vite preview）
        path: 截图输出路径（目录不存在会自动创建）
        viewport: 视口大小，与离线评测保持一致（1280×800）
        wait_ms: 首屏渲染稳定等待时间
        browser: 可选的已有 Chromium 实例（调用方已在 Playwright 会话内时传入）

    Returns:
        (path, blank)：blank=True 表示渲染根节点无子元素（白屏，
        此时视觉相似度不可信，调用方应跳过）
    """
    with ScreenshotSession(viewport, wait_ms, browser=browser) as session:
        return session.shoot(url, path)
