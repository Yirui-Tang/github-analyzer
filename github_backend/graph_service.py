import asyncio
import base64
import json
import os
import re
from urllib.parse import quote

import httpx
from dotenv import load_dotenv
from ai_service import call_ai_chat
from lang_support import (
    LANG_EXTENSIONS,
    collect_source_files,
    detect_project_languages,
    fallback_top_source_files,
    file_language,
    is_c_family,
    is_source_file,
    language_label,
)

load_dotenv()

TIMEOUT = httpx.Timeout(30.0)
MAX_SOURCE_FILES = 50
FETCH_CONCURRENCY = 4
FETCH_RETRIES = 3

JAVA_IMPORT_RE = re.compile(
    r"^\s*import\s+(?:static\s+)?([\w.]+\*?)\s*;",
    re.MULTILINE,
)
PYTHON_FROM_IMPORT_RE = re.compile(
    r"^\s*from\s+((?:\.+[\w.]*)|[\w.]+(?:\.\*)?)\s+import\s+",
    re.MULTILINE,
)
PYTHON_IMPORT_RE = re.compile(
    r"^\s*import\s+([\w.]+(?:\.\*)?)(?:\s+as\s+\w+)?(?:\s*,|\s*$)",
    re.MULTILINE,
)
C_INCLUDE_RE = re.compile(r'^\s*#include\s+"([^"]+)"', re.MULTILINE)

JAVA_SKIP_PREFIXES = ("java.", "javax.", "jakarta.")


def _github_headers() -> dict:
    token = os.getenv("GITHUB_TOKEN")
    headers = {"Accept": "application/vnd.github.v3+json"}
    if token:
        headers["Authorization"] = f"token {token}"
    return headers


def _encode_github_path(file_path: str) -> str:
    return "/".join(quote(part, safe="") for part in file_path.replace("\\", "/").split("/"))


def _resolve_repo_path(file_path: str, all_files: list) -> str:
    """GitHub 路径大小写不一致时，回退到仓库文件列表中的真实路径。"""
    norm = (file_path or "").replace("\\", "/")
    file_set = {f.replace("\\", "/") for f in all_files if isinstance(f, str)}
    if norm in file_set:
        return norm
    lower_map = {f.lower(): f for f in file_set}
    return lower_map.get(norm.lower(), norm)


async def fetch_file_content(
    client: httpx.AsyncClient,
    owner: str,
    repo: str,
    file_path: str,
    all_files: list | None = None,
) -> str:
    candidates: list[str] = []
    if all_files:
        resolved = _resolve_repo_path(file_path, all_files)
        candidates.append(resolved)
    norm = file_path.replace("\\", "/")
    if norm not in candidates:
        candidates.append(norm)

    for candidate in candidates:
        encoded = _encode_github_path(candidate)
        url = f"https://api.github.com/repos/{owner}/{repo}/contents/{encoded}"
        for attempt in range(FETCH_RETRIES + 1):
            try:
                resp = await client.get(url, headers=_github_headers())
                if resp.status_code in (429, 502, 503) and attempt < FETCH_RETRIES:
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                if resp.status_code != 200:
                    break
                data = resp.json()
                if isinstance(data, list):
                    break
                content = data.get("content", "")
                if content:
                    return base64.b64decode(content).decode("utf-8", errors="ignore")
                download_url = data.get("download_url")
                if download_url:
                    dl = await client.get(download_url, headers=_github_headers())
                    if dl.status_code == 200:
                        return dl.text
                break
            except Exception:
                if attempt < FETCH_RETRIES:
                    await asyncio.sleep(1.0)
                    continue
                break
    return ""


async def fetch_single_file(
    owner: str,
    repo: str,
    file_path: str,
    all_files: list | None = None,
) -> str:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            return await fetch_file_content(client, owner, repo, file_path, all_files)
    except Exception:
        return ""


def build_fallback_graph(all_file_list: list) -> dict:
    paths = collect_source_files(all_file_list, MAX_SOURCE_FILES)
    nodes = [
        {"id": p, "name": p.split("/")[-1], "type": "file", "language": file_language(p)}
        for p in sorted(set(paths))
    ]
    return {"nodes": nodes, "links": []}


def _filter_links_for_nodes(links: list, node_ids: set[str]) -> list:
    return [
        link for link in links
        if link.get("source") in node_ids and link.get("target") in node_ids
    ]


def _parse_graph_json(raw: str) -> dict:
    match = re.search(r"```json\s*([\s\S]*?)```", raw)
    text = match.group(1) if match else raw.strip()
    try:
        graph = json.loads(text)
        return graph if isinstance(graph, dict) else {"nodes": [], "links": []}
    except json.JSONDecodeError:
        return {"nodes": [], "links": []}


def _build_file_mapping(all_files: list) -> dict:
    mapping: dict[str, str] = {}
    for raw in all_files:
        path = raw.replace("\\", "/")
        filename = path.split("/")[-1]
        mapping[path] = path
        mapping[filename] = path

        lang = file_language(path)
        if lang == "java" and filename.endswith(".java"):
            classname = filename[:-5]
            mapping[classname] = path
            no_ext = path[:-5]
            parts = no_ext.split("/")
            if "java" in parts:
                idx = parts.index("java")
                if idx + 1 < len(parts):
                    mapping[".".join(parts[idx + 1 :])] = path
            for i, part in enumerate(parts):
                if part in ("com", "org", "net", "io", "cn", "me", "de", "fr", "jp"):
                    mapping[".".join(parts[i:])] = path
                    break
        elif lang == "python" and filename.endswith(".py"):
            stem = filename[:-3]
            mapping[stem] = path
            parts = path[:-3].split("/")
            if parts and parts[-1] == "__init__":
                mod = ".".join(parts[:-1])
            else:
                mod = ".".join(parts)
            if mod:
                mapping[mod] = path
        elif is_c_family(lang):
            mapping[filename] = path
            base_no_ext = filename.rsplit(".", 1)[0] if "." in filename else filename
            if base_no_ext:
                mapping[base_no_ext] = path
    return mapping


def _files_in_java_package(pkg: str, all_files: list) -> list:
    pkg_path = pkg.replace(".", "/")
    matched = []
    for path in all_files:
        norm = path.replace("\\", "/")
        if not norm.endswith(".java"):
            continue
        marker = f"/{pkg_path}/"
        if marker in norm or norm.endswith(f"{pkg_path}/"):
            matched.append(path)
        elif norm.endswith(f"{pkg_path}.java"):
            matched.append(path)
    return matched


def _resolve_java_import(imp_class: str, mapping: dict, all_files: list) -> list[str]:
    imp = imp_class.strip()
    if not imp or imp.startswith(JAVA_SKIP_PREFIXES):
        return []
    if imp.endswith("*"):
        pkg = imp[:-1].rstrip(".")
        return _files_in_java_package(pkg, all_files)
    if imp in mapping:
        return [mapping[imp]]
    suffix = imp.replace(".", "/") + ".java"
    for path in all_files:
        norm = path.replace("\\", "/")
        if norm.endswith(suffix) or norm == imp:
            return [path]
    simple = imp.split(".")[-1]
    if not simple.endswith(".java"):
        simple += ".java"
    if simple in mapping:
        return [mapping[simple]]
    return []


def _resolve_python_relative_import(imp: str, current_file: str, all_files: list) -> list[str]:
    if not current_file or not imp.startswith("."):
        return []
    norm_file = current_file.replace("\\", "/")
    parts = norm_file.split("/")[:-1]
    level = len(imp) - len(imp.lstrip("."))
    module_path = imp[level:].replace(".", "/")
    if level < 1 or level > len(parts) + 1:
        return []
    parent_parts = parts[: len(parts) - (level - 1)]
    base = "/".join(parent_parts)
    candidates = []
    if module_path:
        candidates.append(f"{base}/{module_path}.py")
        candidates.append(f"{base}/{module_path}/__init__.py")
    elif base:
        candidates.append(f"{base}/__init__.py")
    for cand in candidates:
        for path in all_files:
            norm = path.replace("\\", "/")
            if norm == cand or norm.endswith("/" + cand):
                return [path]
    if module_path and base:
        prefix = f"{base}/{module_path}/"
        for path in all_files:
            norm = path.replace("\\", "/")
            if norm.startswith(prefix) and is_source_file(norm):
                return [path]
    return []


def _resolve_python_import(
    imp: str, mapping: dict, all_files: list, current_file: str = ""
) -> list[str]:
    imp = imp.strip().rstrip(".*")
    if not imp:
        return []
    if imp.startswith("."):
        return _resolve_python_relative_import(imp, current_file, all_files)
    if imp in mapping:
        return [mapping[imp]]
    parts = imp.split(".")
    py_suffix = "/".join(parts) + ".py"
    init_suffix = "/".join(parts) + "/__init__.py"
    for path in all_files:
        norm = path.replace("\\", "/")
        if norm.endswith(py_suffix) or norm.endswith(init_suffix):
            return [path]
        if norm.endswith("/" + py_suffix) or norm.endswith("/" + init_suffix):
            return [path]
    if current_file:
        current_dir = current_file.replace("\\", "/").rsplit("/", 1)[0]
        local_py = f"{current_dir}/{parts[-1]}.py"
        local_init = f"{current_dir}/{parts[-1]}/__init__.py"
        for path in all_files:
            norm = path.replace("\\", "/")
            if norm == local_py or norm.endswith("/" + local_py):
                return [path]
            if norm == local_init or norm.endswith("/" + local_init):
                return [path]
    simple = parts[-1] + ".py"
    if simple in mapping:
        return [mapping[simple]]
    return []


def _resolve_c_include(inc: str, current_file: str, all_files: list) -> list[str]:
    inc = inc.strip().replace("\\", "/")
    if not inc:
        return []
    current_dir = current_file.replace("\\", "/").rsplit("/", 1)[0]
    candidates = [inc]
    if current_dir:
        candidates.insert(0, f"{current_dir}/{inc}")
    seen: set[str] = set()
    for cand in candidates:
        cand_norm = cand.replace("\\", "/")
        for path in all_files:
            norm = path.replace("\\", "/")
            if norm in seen:
                continue
            if norm == cand_norm or norm.endswith("/" + cand_norm):
                seen.add(norm)
                return [path]
    base = inc.split("/")[-1]
    for path in all_files:
        if path.replace("\\", "/").split("/")[-1] == base:
            return [path]
    return []


def _resolve_dependency(
    dep: str,
    lang: str,
    mapping: dict,
    all_files: list,
    current_file: str = "",
) -> list[str]:
    if lang == "java":
        return _resolve_java_import(dep, mapping, all_files)
    if lang == "python":
        return _resolve_python_import(dep, mapping, all_files, current_file)
    if is_c_family(lang):
        return _resolve_c_include(dep, current_file, all_files)
    return []


def _extract_java_imports(code: str) -> list[str]:
    if not code:
        return []
    seen: set[str] = set()
    imports: list[str] = []
    for match in JAVA_IMPORT_RE.finditer(code):
        imp = match.group(1).strip()
        if imp.startswith(JAVA_SKIP_PREFIXES):
            continue
        if imp not in seen:
            seen.add(imp)
            imports.append(imp)
    return imports


def _extract_python_imports(code: str) -> list[str]:
    if not code:
        return []
    seen: set[str] = set()
    imports: list[str] = []
    for match in PYTHON_FROM_IMPORT_RE.finditer(code):
        imp = match.group(1).strip()
        if imp not in seen:
            seen.add(imp)
            imports.append(imp)
    for match in PYTHON_IMPORT_RE.finditer(code):
        imp = match.group(1).strip()
        if imp not in seen:
            seen.add(imp)
            imports.append(imp)
    return imports


def _build_same_directory_links(source_files: list, relation: str = "import") -> list[dict]:
    """依赖较少时，同目录文件互连以辅助 PageRank。"""
    links = []
    seen: set[tuple[str, str]] = set()
    dir_groups: dict[str, list[str]] = {}
    for path in source_files:
        norm = path.replace("\\", "/")
        dir_path = norm.rsplit("/", 1)[0] if "/" in norm else ""
        dir_groups.setdefault(dir_path, []).append(path)
    for group in dir_groups.values():
        if len(group) < 2:
            continue
        anchor = sorted(group)[0]
        for other in group[1:]:
            key = (anchor, other)
            if key in seen:
                continue
            seen.add(key)
            links.append({"source": anchor, "target": other, "relation": relation})
    return links


def _extract_c_includes(code: str) -> list[str]:
    if not code:
        return []
    seen: set[str] = set()
    includes: list[str] = []
    for match in C_INCLUDE_RE.finditer(code):
        inc = match.group(1).strip()
        if inc not in seen:
            seen.add(inc)
            includes.append(inc)
    return includes


def _extract_dependencies(code: str, filepath: str, lang: str) -> list[tuple[str, str]]:
    """返回 (依赖标识, 关系类型) 列表。"""
    if lang == "java":
        return [(imp, "import") for imp in _extract_java_imports(code)]
    if lang == "python":
        return [(imp, "import") for imp in _extract_python_imports(code)]
    if is_c_family(lang):
        return [(inc, "include") for inc in _extract_c_includes(code)]
    return []


async def _batch_fetch_source_files(
    owner: str,
    repo: str,
    source_files: list,
    all_files: list | None = None,
) -> dict:
    semaphore = asyncio.Semaphore(FETCH_CONCURRENCY)
    results: dict[str, str] = {}

    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        async def fetch(path: str):
            async with semaphore:
                results[path] = await fetch_file_content(
                    client, owner, repo, path, all_files
                )

        await asyncio.gather(*[fetch(path) for path in source_files])

        for path in source_files:
            if results.get(path):
                continue
            await asyncio.sleep(0.4)
            results[path] = await fetch_file_content(
                client, owner, repo, path, all_files
            )

    return results


def _normalize_ai_links(links: list, all_files: list, file_mapping: dict) -> list:
    file_set = set(all_files)
    clean = []
    seen = set()
    for link in links or []:
        if not isinstance(link, dict):
            continue
        relation = str(link.get("relation") or link.get("type") or "import").lower()
        if relation not in ("import", "include"):
            relation = "import"
        src_raw = str(link.get("source", "")).strip()
        tgt_raw = str(link.get("target", "")).strip()
        src_candidates = [src_raw] if src_raw in file_set else []
        tgt_candidates = [tgt_raw] if tgt_raw in file_set else []
        if not src_candidates:
            for lang_key in LANG_EXTENSIONS:
                src_candidates.extend(
                    _resolve_dependency(src_raw, lang_key, file_mapping, all_files)
                )
        if not tgt_candidates:
            for lang_key in LANG_EXTENSIONS:
                tgt_candidates.extend(
                    _resolve_dependency(tgt_raw, lang_key, file_mapping, all_files)
                )
        if not src_candidates:
            src_candidates = [src_raw]
        if not tgt_candidates:
            tgt_candidates = [tgt_raw]
        for tgt in tgt_candidates:
            for src in src_candidates:
                if src not in file_set or tgt not in file_set or src == tgt:
                    continue
                key = (src, tgt, relation)
                if key in seen:
                    continue
                seen.add(key)
                clean.append({"source": src, "target": tgt, "relation": relation})
    return clean


def _generate_all_dependency_links(
    source_files: list,
    sources: dict,
    file_mapping: dict,
    all_files: list,
) -> tuple[list, list]:
    links = []
    seen_links = set()
    per_file = []

    for current_file in source_files:
        lang = file_language(current_file)
        if not lang:
            continue
        code = sources.get(current_file, "")
        deps = _extract_dependencies(code, current_file, lang)
        file_links = []
        dep_names = []

        for dep, relation in deps:
            dep_names.append(dep)
            targets = _resolve_dependency(dep, lang, file_mapping, all_files, current_file)
            for target_file in targets:
                if not target_file or target_file == current_file:
                    continue
                link_key = (target_file, current_file, relation)
                if link_key not in seen_links:
                    seen_links.add(link_key)
                    link = {
                        "source": target_file,
                        "target": current_file,
                        "relation": relation,
                    }
                    links.append(link)
                    file_links.append(link)

        per_file.append({
            "file": current_file,
            "language": lang,
            "fetched": bool(code),
            "import_count": len(deps),
            "link_count": len(file_links),
            "imports": dep_names,
        })

    return links, per_file


def compute_pagerank(
    nodes: list,
    links: list,
    damping: float = 0.85,
    max_iter: int = 80,
    tol: float = 1e-6,
) -> dict:
    ids = [n["id"] for n in nodes]
    n = len(ids)
    if n == 0:
        return {}

    idx = {node_id: i for i, node_id in enumerate(ids)}
    out_edges: dict[int, list[int]] = {i: [] for i in range(n)}

    for link in links:
        if link.get("relation") not in ("import", "include"):
            continue
        src = link.get("source")
        tgt = link.get("target")
        if src not in idx or tgt not in idx or src == tgt:
            continue
        out_edges[idx[tgt]].append(idx[src])

    rank = [1.0 / n] * n
    for _ in range(max_iter):
        new_rank = [(1.0 - damping) / n] * n
        dangling = 0.0
        for i in range(n):
            if not out_edges[i]:
                dangling += rank[i]
            else:
                share = damping * rank[i] / len(out_edges[i])
                for j in out_edges[i]:
                    new_rank[j] += share
        if dangling:
            extra = damping * dangling / n
            new_rank = [v + extra for v in new_rank]
        diff = sum(abs(new_rank[i] - rank[i]) for i in range(n))
        rank = new_rank
        if diff < tol:
            break

    return {ids[i]: rank[i] for i in range(n)}


def _apply_pagerank_to_nodes(nodes: list, links: list) -> dict:
    scores = compute_pagerank(nodes, links)
    if not scores:
        uniform = 1.0 / max(len(nodes), 1)
        scores = {n["id"]: uniform for n in nodes}

    sorted_ids = sorted(scores.keys(), key=lambda k: scores[k], reverse=True)
    source_ids = [i for i in sorted_ids if is_source_file(i)]
    non_source_ids = [i for i in sorted_ids if not is_source_file(i)]
    ordered_ids = source_ids + non_source_ids
    rank_map = {node_id: i + 1 for i, node_id in enumerate(ordered_ids)}

    for node in nodes:
        nid = node["id"]
        node["pagerank"] = round(scores.get(nid, 0.0), 6)
        node["pagerank_rank"] = rank_map.get(nid, len(nodes))

    top = [
        {
            "file": node_id,
            "name": node_id.split("/")[-1],
            "score": round(scores[node_id], 6),
            "rank": rank_map[node_id],
        }
        for node_id in ordered_ids[:8]
    ]
    return {"scores": scores, "top": top}


def _build_verification_report(
    per_file: list,
    links: list,
    source_files: list,
    languages: list,
) -> dict:
    fetched = sum(1 for p in per_file if p["fetched"])
    total_deps = sum(p["import_count"] for p in per_file)
    multi_arrow = [p for p in per_file if p["link_count"] > 1]
    no_code = [p["file"] for p in per_file if not p["fetched"]]

    out_degree: dict[str, int] = {}
    for link in links:
        out_degree[link["source"]] = out_degree.get(link["source"], 0) + 1

    lang_labels = [language_label(lang) for lang in languages]
    return {
        "complete": fetched == len(source_files) if source_files else True,
        "source_files_total": len(source_files),
        "source_files_fetched": fetched,
        "java_files_total": len(source_files),
        "java_files_fetched": fetched,
        "languages": lang_labels,
        "primary_language": lang_labels[0] if lang_labels else "未知",
        "fetch_failed": no_code,
        "total_deps_parsed": total_deps,
        "total_imports_parsed": total_deps,
        "total_links": len(links),
        "files_with_multiple_arrows": len(multi_arrow),
        "multi_arrow_files": [
            {"file": p["file"], "import_count": p["import_count"], "link_count": p["link_count"]}
            for p in multi_arrow[:10]
        ],
        "per_file": per_file,
        "max_out_degree": max(out_degree.values()) if out_degree else 0,
    }


async def build_project_knowledge_graph(owner: str, repo: str, all_file_list: list) -> dict:
    all_files = [f.strip() for f in all_file_list if isinstance(f, str) and f.strip()]
    if not all_files:
        return {"nodes": [], "links": [], "verification": {}}

    # 图谱节点与拉取列表一致，避免「展示 200 个、只拉 50 个」导致拉取失败节点仍显示
    source_files = collect_source_files(all_files, MAX_SOURCE_FILES)
    if not source_files:
        return {
            "nodes": [],
            "links": [],
            "verification": {
                "source_files_total": 0,
                "java_files_total": 0,
                "languages": [],
                "primary_language": "未知",
                "error": "未找到 Java/Python/C/C++ 源码文件",
            },
        }

    file_mapping = _build_file_mapping(all_files)
    languages = detect_project_languages(all_files)

    sources = await _batch_fetch_source_files(owner, repo, source_files, all_files)
    ok_paths = [p for p in source_files if sources.get(p)]
    if not ok_paths:
        lang_labels = [language_label(lang) for lang in languages]
        return {
            "nodes": [],
            "links": [],
            "verification": {
                "source_files_total": len(source_files),
                "java_files_total": len(source_files),
                "source_files_fetched": 0,
                "java_files_fetched": 0,
                "languages": lang_labels,
                "primary_language": lang_labels[0] if lang_labels else "未知",
                "fetch_failed": source_files,
                "error": "源码拉取全部失败，请检查 GitHub Token 或稍后重试",
            },
        }

    node_ids = set(ok_paths)
    nodes = [
        {"id": p, "name": p.split("/")[-1], "type": "file", "language": file_language(p)}
        for p in sorted(node_ids)
    ]

    links, per_file = _generate_all_dependency_links(
        ok_paths, sources, file_mapping, all_files
    )

    if not links and "python" in languages:
        links = _build_same_directory_links(ok_paths, "import")
    elif not links and ("c" in languages or "cpp" in languages):
        links = _build_same_directory_links(ok_paths, "include")

    if not links:
        try:
            snippets = [
                {"file": p["file"], "language": p.get("language"), "imports": p["imports"]}
                for p in per_file
                if p["fetched"]
            ]
            lang_hint = "、".join(language_label(lang) for lang in languages) or "多语言"
            prompt = f"""
项目源码文件：{ok_paths[:80]}
语言：{lang_hint}
依赖列表（import/include）：{snippets}
规则：A 依赖 B → source=B, target=A；relation 为 import 或 include；节点必须是源码文件路径
只输出 JSON。
"""
            raw = await call_ai_chat([
                {"role": "system", "content": "只输出标准JSON"},
                {"role": "user", "content": prompt},
            ])
            ai_graph = _parse_graph_json(raw)
            links = _normalize_ai_links(ai_graph.get("links", []), all_files, file_mapping)
        except Exception:
            pass

    links = _filter_links_for_nodes(links, node_ids)

    verification = _build_verification_report(per_file, links, ok_paths, languages)
    verification["graph_source_files"] = len(ok_paths)
    pagerank_info = _apply_pagerank_to_nodes(nodes, links)
    top = pagerank_info["top"]
    if not any(is_source_file(item.get("file", "")) for item in top):
        fallback = fallback_top_source_files(all_files, 8)
        top = [
            {
                "file": path,
                "name": path.split("/")[-1],
                "score": pagerank_info["scores"].get(path, 0.0),
                "rank": i + 1,
            }
            for i, path in enumerate(fallback)
        ]
    verification["pagerank_top"] = top

    return {
        "nodes": nodes,
        "links": links,
        "verification": verification,
    }


build_project_graph = build_project_knowledge_graph
