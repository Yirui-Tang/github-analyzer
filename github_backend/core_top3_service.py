"""知识图谱 PageRank Top3 核心文件：拉取源码 + AI 逐行解释。"""

import asyncio
import os

from ai_service import call_ai_chat, get_ai_read_timeout
from graph_service import fetch_single_file
from lang_support import fallback_top_source_files, file_language, is_source_file

MAX_SOURCE_CHARS = 50000
EXPLAIN_MAX_CHARS = int(os.getenv("TOP3_EXPLAIN_CHARS", "2500"))
EXPLAIN_TIMEOUT_SEC = int(
    os.getenv("TOP3_EXPLAIN_TIMEOUT", str(int(get_ai_read_timeout()) + 30))
)

C_STYLE_EXTENSIONS = (".java", ".c", ".h", ".cpp", ".hpp", ".cc", ".cxx")


def pick_top3_file_paths(pagerank_top: list, all_files: list) -> list[str]:
    """从 PageRank 排名优先选取核心源码（Java / Python / C / C++）。"""
    ranked = [item["file"] for item in pagerank_top if isinstance(item, dict) and item.get("file")]
    seen: set[str] = set()
    picks: list[str] = []

    for path in ranked:
        if path in seen or not is_source_file(path):
            continue
        seen.add(path)
        picks.append(path)
        if len(picks) >= 3:
            return picks

    for path in fallback_top_source_files(all_files, 8):
        if path in seen:
            continue
        seen.add(path)
        picks.append(path)
        if len(picks) >= 3:
            break
    return picks


def _source_placeholder(file_path: str) -> str:
    lower = file_path.lower()
    if lower.endswith(C_STYLE_EXTENSIONS):
        return "// 无法获取该文件源码"
    return "# 无法获取该文件源码"


def _is_real_source(source: str, file_path: str) -> bool:
    text = (source or "").strip()
    if not text:
        return False
    return text != _source_placeholder(file_path)


async def explain_source_code(source: str, file_path: str) -> str:
    if not source or not source.strip():
        return "❌ 无法获取源码，无解释内容"
    lang = file_language(file_path) or "源码"
    snippet = source[:EXPLAIN_MAX_CHARS]
    truncated = len(source) > EXPLAIN_MAX_CHARS
    prompt = f"""
文件路径：{file_path}
语言：{lang}
源码片段（{"已截断，仅解释以下部分" if truncated else "完整"}）：
{snippet}

要求：
1. 按函数/类/逻辑块解释（跳过空行与纯注释，不要机械逐行）
2. 控制在 800 字以内，简洁专业
3. 只基于上述真实代码解释，不编造
"""
    try:
        return (await call_ai_chat([
            {
                "role": "system",
                "content": "你是专业代码解析师，精通 Java、Python、C、C++，严格基于源码解释",
            },
            {"role": "user", "content": prompt},
        ])).strip()
    except Exception as exc:
        return f"❌ AI 解释失败：{exc}"


async def _fetch_source(
    owner: str,
    repo: str,
    file_path: str,
    all_files: list,
    sources: dict | None,
) -> str:
    cached = (sources or {}).get(file_path) or ""
    if cached.strip():
        return cached.strip()
    return (await fetch_single_file(owner, repo, file_path, all_files) or "").strip()


def _trim_source(source_code: str) -> str:
    if len(source_code) > MAX_SOURCE_CHARS:
        return source_code[:MAX_SOURCE_CHARS] + "\n...(源码过长，已截断)"
    return source_code


async def build_single_top3_item(
    owner: str,
    repo: str,
    file_path: str,
    all_files: list,
    sources: dict | None = None,
    source_override: str | None = None,
    with_explanation: bool = True,
) -> dict:
    try:
        source_code = ""
        if source_override is not None and _is_real_source(str(source_override), file_path):
            source_code = str(source_override).strip()
        if not source_code:
            source_code = _trim_source(
                await _fetch_source(owner, repo, file_path, all_files, sources)
            )

        explanation = ""
        if with_explanation:
            if not _is_real_source(source_code, file_path):
                explanation = "❌ 无法获取源码，无解释内容"
            else:
                try:
                    explanation = await asyncio.wait_for(
                        explain_source_code(source_code, file_path),
                        timeout=EXPLAIN_TIMEOUT_SEC,
                    )
                except asyncio.TimeoutError:
                    explanation = (
                        f"❌ AI 解释超时（{EXPLAIN_TIMEOUT_SEC}秒）。"
                        "文件较大时可稍后在目录树中点击单文件查看说明。"
                    )
                if not explanation.strip():
                    explanation = "❌ AI 未返回解释内容"

        placeholder = _source_placeholder(file_path)
        return {
            "file_path": file_path,
            "file_name": file_path.split("/")[-1],
            "source_code": source_code if _is_real_source(source_code, file_path) else placeholder,
            "explanation": explanation,
        }
    except Exception as exc:
        return {
            "file_path": file_path,
            "file_name": file_path.split("/")[-1],
            "source_code": _source_placeholder(file_path),
            "explanation": f"❌ 生成失败：{exc}",
        }


async def build_core_top3(
    owner: str,
    repo: str,
    pagerank_top: list,
    all_files: list,
    sources: dict | None = None,
    with_explanation: bool = True,
    file_paths: list[str] | None = None,
) -> list[dict]:
    """根据 PageRank Top 列表生成核心文件（源码 + 逐行解释）。"""
    paths = file_paths or pick_top3_file_paths(pagerank_top, all_files)
    if not paths:
        return []

    if len(paths) == 1:
        return [
            await build_single_top3_item(
                owner,
                repo,
                paths[0],
                all_files,
                sources,
                with_explanation=with_explanation,
            )
        ]

    fetched = await asyncio.gather(
        *[_fetch_source(owner, repo, fp, all_files, sources) for fp in paths]
    )
    source_map = dict(zip(paths, fetched))

    results = []
    for fp in paths:
        item = await build_single_top3_item(
            owner,
            repo,
            fp,
            all_files,
            sources,
            source_override=source_map.get(fp, ""),
            with_explanation=with_explanation,
        )
        results.append(item)
    return results
