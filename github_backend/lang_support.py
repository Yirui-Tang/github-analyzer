"""Java / Python / C / C++ 源码识别与文件筛选。"""

from __future__ import annotations

LANG_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "java": (".java",),
    "python": (".py",),
    "c": (".c",),
    "cpp": (".cpp", ".hpp", ".cc", ".cxx"),
}

# 共享头文件：C/C++ 项目均可能使用
C_FAMILY_HEADER = ".h"

# 按后缀长度降序匹配，避免 file.hpp 被误判为 .h
_EXT_LANG_ORDER: list[tuple[str, str]] = sorted(
    ((ext, lang) for lang, exts in LANG_EXTENSIONS.items() for ext in exts),
    key=lambda item: len(item[0]),
    reverse=True,
)

SOURCE_EXTENSIONS: tuple[str, ...] = tuple(ext for ext, _ in _EXT_LANG_ORDER) + (C_FAMILY_HEADER,)

GRAPH_MAX_NODES = 200


def file_language(path: str) -> str | None:
    lower = (path or "").lower()
    for ext, lang in _EXT_LANG_ORDER:
        if lower.endswith(ext):
            return lang
    if lower.endswith(C_FAMILY_HEADER):
        return "c"
    return None


def is_source_file(path: str) -> bool:
    return file_language(path) is not None


def is_c_family(lang: str | None) -> bool:
    return lang in ("c", "cpp")


def detect_project_languages(all_files: list) -> list[str]:
    counts: dict[str, int] = {lang: 0 for lang in LANG_EXTENSIONS}
    for raw in all_files:
        if not isinstance(raw, str):
            continue
        lang = file_language(raw)
        if lang:
            counts[lang] += 1
    ordered = sorted(counts.items(), key=lambda x: (-x[1], x[0]))
    return [lang for lang, count in ordered if count > 0]


def collect_source_files(all_files: list, max_files: int = 50) -> list[str]:
    """按项目语言均衡采集源码（保证 Java/Python/C/C++ 混合仓库均覆盖）。"""
    langs = detect_project_languages(all_files)
    if not langs:
        return []

    per_lang = max(8, max_files // len(langs))
    picked: list[str] = []
    seen: set[str] = set()

    def _match_lang(path: str, lang: str) -> bool:
        lower = path.lower()
        if any(lower.endswith(ext) for ext in LANG_EXTENSIONS[lang]):
            return True
        if C_FAMILY_HEADER and is_c_family(lang) and lower.endswith(C_FAMILY_HEADER):
            return True
        return False

    for lang in langs:
        lang_files = sorted(
            f.strip() for f in all_files
            if isinstance(f, str) and f.strip() not in seen and _match_lang(f.strip(), lang)
        )
        for path in lang_files[:per_lang]:
            seen.add(path)
            picked.append(path)

    if len(picked) < max_files:
        for path in sorted(f.strip() for f in all_files if isinstance(f, str) and is_source_file(f.strip())):
            if path in seen:
                continue
            seen.add(path)
            picked.append(path)
            if len(picked) >= max_files:
                break
    return picked[:max_files]


def graph_source_files(all_files: list) -> list[str]:
    """知识图谱节点：仅展示编程语言源码文件（最多 GRAPH_MAX_NODES 个）。"""
    return collect_source_files(all_files, GRAPH_MAX_NODES)


def fallback_top_source_files(all_files: list, limit: int = 3) -> list[str]:
    """无依赖图谱时的 Top 文件启发式。"""
    candidates = collect_source_files(all_files, 9999)
    if not candidates:
        return []

    priority_names = (
        "main.py", "app.py", "manage.py", "wsgi.py", "asgi.py",
        "Main.java", "Application.java",
        "main.c", "main.cpp", "Main.cpp", "App.cpp",
    )
    picks: list[str] = []
    seen: set[str] = set()

    def _add(path: str):
        if path not in seen:
            seen.add(path)
            picks.append(path)

    for name in priority_names:
        for path in candidates:
            if path.replace("\\", "/").endswith("/" + name) or path.split("/")[-1] == name:
                _add(path)
                if len(picks) >= limit:
                    return picks

    skip_fragments = ("/test/", "/tests/", "test_", "_test.py", "/__pycache__/", "/mock/")
    for path in candidates:
        lower = path.lower()
        if any(skip in lower for skip in skip_fragments):
            continue
        _add(path)
        if len(picks) >= limit:
            break

    for path in candidates:
        _add(path)
        if len(picks) >= limit:
            break
    return picks[:limit]


def language_label(lang: str) -> str:
    return {
        "java": "Java",
        "python": "Python",
        "c": "C",
        "cpp": "C++",
    }.get(lang, lang)


def language_labels(langs: list[str]) -> str:
    return "、".join(language_label(lang) for lang in langs)
