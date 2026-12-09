"""
File handling utilities.
"""

import os
import re
import json
from typing import Dict, List, Tuple, Optional
from pathlib import Path


def extract_and_write_files(content: str, output_dir: str) -> List[Tuple[str, str]]:
    """
    Extract file contents from a response and write them to disk.
    """
    written_files = []
    
    # 清理内容：移除 thought/action/observation 等标签块
    # 这些可能干扰文件解析
    clean_content = content
    for tag in ['<thought>', '</thought>', '<action>', '</action>', 
                '<observation>', '</observation>', '<finish/>', '<done/>']:
        clean_content = clean_content.replace(tag, '')
    
    # Format 1: <file path="...">...</file> - 逐个匹配
    file_pattern = r'<file\s+path="([^"]+)"\s*>'
    
    for match in re.finditer(file_pattern, clean_content):
        file_path = match.group(1).strip()
        start_pos = match.end()
        
        # 找对应的 </file> 标签
        end_tag = '</file>'
        end_pos = clean_content.find(end_tag, start_pos)
        
        if end_pos == -1:
            continue
            
        file_content = clean_content[start_pos:end_pos].strip()
        
        # 去除内容中的 markdown 代码块标记（LLM 有时会嵌套）
        file_content = _strip_markdown_fence(file_content)
        
        # 验证：确保内容看起来像该文件类型
        if _validate_file_content(file_path, file_content):
            _write_single_file(file_path, file_content, output_dir, written_files)
    
    # Format 2: 代码块格式 - 路径必须在语言标签中
    if not written_files:
        # ```json
        # {"name": "package"}
        # ```
        # 或 ```package.json
        code_block_pattern = r'```(\w+)\s*\n(.*?)```'
        matches = re.findall(code_block_pattern, clean_content, re.DOTALL)
        for lang, file_content in matches:
            file_path = _infer_file_path(lang, file_content)
            if file_path and _validate_file_content(file_path, file_content):
                _write_single_file(file_path, file_content.strip(), output_dir, written_files)

    return written_files


def _strip_markdown_fence(content: str) -> str:
    """去除内容首尾的 markdown 代码块标记 (```, ~~~ 等)"""
    content = content.strip()
    # 去除开头的 ```lang 标记（如 ```jsx, ```css, ```javascript）
    content = re.sub(r'^```\w*\s*\n?', '', content)
    # 去除结尾的 ``` 标记
    content = re.sub(r'\n?```\s*$', '', content)
    return content.strip()


def _validate_file_content(file_path: str, content: str) -> bool:
    """验证文件内容是否与文件路径匹配"""
    if not content or len(content) < 10:
        return False
    
    ext = file_path.split('.')[-1] if '.' in file_path else ''
    
    # JSON 文件必须以 { 开头
    if ext == 'json':
        return content.strip().startswith('{')
    
    # JS/JSX 文件
    if ext in ['js', 'jsx', 'ts', 'tsx']:
        stripped = content.strip()
        
        # main.jsx 特殊处理：React 入口文件通常没有 export
        if 'main.jsx' in file_path or 'main.tsx' in file_path:
            return 'ReactDOM' in content or 'createRoot' in content or 'import React' in content
        
        # App.jsx 或其他组件必须有 JSX 语法
        if ext == 'jsx':
            if '<div' in content or 'className=' in content or 'export default' in content:
                return True
            return 'import' in content and ('export' in content or 'function' in content or 'const ' in content)
        
        return stripped.startswith(('import', 'export', 'function', 'const', '/*', '//'))
    
    # HTML 应该包含 <!DOCTYPE 或 <html
    if ext == 'html':
        return '<!DOCTYPE' in content or '<html' in content.lower()
    
    # CSS 不应该有 import React 或 JSX 语法
    if ext == 'css':
        if 'import React' in content or 'from \'react\'' in content or 'export default' in content:
            return False
        return True
    
    return True


def _infer_file_path(lang: str, content: str) -> Optional[str]:
    """从语言标签推断文件路径"""
    lang_lower = lang.lower()
    
    # JSON
    if lang_lower == 'json':
        if '"name"' in content and '"scripts"' in content:
            return 'package.json'
        return None
    
    # HTML
    if lang_lower in ['html', 'html']:
        return 'index.html'
    
    # JS/JSX
    if lang_lower in ['javascript', 'jsx', 'react']:
        return 'src/App.jsx'
    
    # CSS
    if lang_lower in ['css', 'style']:
        return 'src/index.css'
    
    return None


def _write_single_file(file_path: str, file_content: str, output_dir: str, written_files: list):
    """Write a single file to disk."""
    # Validate file path - prevent path traversal
    if '..' in file_path or file_path.startswith('/'):
        return
    
    full_path = os.path.join(output_dir, file_path)
    os.makedirs(os.path.dirname(full_path), exist_ok=True)
    
    with open(full_path, 'w', encoding='utf-8') as f:
        f.write(file_content)
    
    written_files.append((file_path, file_content))
    print(f"  Wrote: {file_path}")


def directory_to_dict(directory: str, prefix: str = "") -> Dict[str, str]:
    """
    Convert a directory structure to a dictionary mapping paths to contents.
    """
    result = {}

    if not os.path.exists(directory):
        return result

    for item in os.listdir(directory):
        item_path = os.path.join(directory, item)
        relative_path = os.path.join(prefix, item) if prefix else item

        if os.path.isfile(item_path):
            if item in ['.DS_Store', '.gitkeep', 'Thumbs.db']:
                continue

            try:
                with open(item_path, 'r', encoding='utf-8') as f:
                    result[relative_path] = f.read()
            except (UnicodeDecodeError, PermissionError):
                pass
        elif os.path.isdir(item_path):
            sub_result = directory_to_dict(item_path, relative_path)
            result.update(sub_result)

    return result


def ensure_directory(path: str) -> None:
    """Ensure a directory exists, creating it if necessary."""
    os.makedirs(path, exist_ok=True)


def read_file(file_path: str) -> str:
    """Read the contents of a file."""
    with open(file_path, 'r', encoding='utf-8') as f:
        return f.read()


def write_file(file_path: str, content: str) -> None:
    """Write content to a file."""
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    with open(file_path, 'w', encoding='utf-8') as f:
        f.write(content)


def get_project_structure(directory: str) -> List[str]:
    """Get a list of all files in a directory tree."""
    files = []
    for root, _, filenames in os.walk(directory):
        for filename in filenames:
            full_path = os.path.join(root, filename)
            rel_path = os.path.relpath(full_path, directory)
            files.append(rel_path)
    return sorted(files)
