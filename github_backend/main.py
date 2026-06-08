import os
import re
import asyncio
import httpx
import base64
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from dev_spec_service import analyze_dev_flow_and_code_spec
from ai_qa_service import explain_pasted_code
from core_top3_service import build_core_top3, build_single_top3_item
# 自定义模块
from github_client import get_readme, get_repo_tree, get_issues
from contributor_nav import get_beginner_friendly_tasks

# AI服务（单文件解析）
from ai_service import analyze_file_with_ai, analyze_folder_with_ai

# 【新增：全局知识图谱服务】
from graph_service import build_project_graph
from lang_support import collect_source_files, detect_project_languages, language_label

app = FastAPI()


@app.on_event("startup")
async def _check_ai_config():
    if not (os.getenv("AI_API_KEY") or os.getenv("OPENAI_API_KEY")):
        print("[WARN] 未加载 AI_API_KEY，Top3/开发流程/代码规范等 AI 功能将不可用")


FRONTEND_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "fronted", "index.html")
)

# 缓存项目数据
PROJECT_CACHE = {}

# 跨域
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def format_error(exc: Exception) -> str:
    msg = str(exc).strip()
    return msg if msg else type(exc).__name__


# 异常捕获
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    detail = format_error(exc)
    if request.url.path == "/ask":
        return JSONResponse(
            status_code=500,
            content={"answer": f"AI 问答异常：{detail}"},
        )
    if request.url.path == "/project_graph":
        return JSONResponse(
            status_code=500,
            content={"graph": {"nodes": [], "links": []}, "error": f"图谱生成异常：{detail}"},
        )
    return JSONResponse(
        status_code=500,
        content={
            "error": f"服务异常：{detail}",
            "owner": "",
            "repo": "",
            "readme": "",
            "core_files": [],
            "learning_path": [],
            "tree": {}
        }
    )

# 请求体
class RepoUrl(BaseModel):
    url: str

class AskRequest(BaseModel):
    code: str
    question: str = ""

# 解析GitHub URL
def parse_github_url(url: str):
    if not url:
        return None, None
    match = re.search(r"github\.com/([^/]+)/([^/?#\s]+)", url.strip())
    if not match:
        return None, None
    owner = match.group(1)
    repo = match.group(2).removesuffix(".git")
    return owner, repo


def normalize_repo_url(url: str) -> str:
    owner, repo = parse_github_url(url)
    if not owner or not repo:
        return url.strip()
    return f"https://github.com/{owner}/{repo}"

def build_tree(paths):
    tree = {}
    for path in paths:
        parts = path.split("/")
        current = tree
        for i, part in enumerate(parts):
            is_file = i == len(parts) - 1
            if part not in current:
                current[part] = {
                    "type": "file" if is_file else "folder",
                    "children": {}
                }
            elif not is_file and current[part]["type"] == "file":
                current[part]["type"] = "folder"
            current = current[part]["children"]
    return tree


def _analyze_error(message: str) -> dict:
    return {
        "error": message,
        "owner": "",
        "repo": "",
        "readme": "",
        "core_files": [],
        "learning_path": [],
        "tree": {},
        "dev_flow": "暂未解析到开发流程",
        "code_spec": "暂未解析到代码规范",
    }


# 分析项目接口
@app.post("/analyze")
async def analyze(data: RepoUrl):
    owner, repo = parse_github_url(data.url)
    if not owner or not repo:
        return _analyze_error("链接格式错误，请粘贴完整 GitHub 地址")

    try:
        readme, file_list, issues = await asyncio.gather(
            get_readme(owner, repo),
            get_repo_tree(owner, repo),
            get_issues(owner, repo),
        )

        tree = build_tree(file_list[:50])

        cache_key = normalize_repo_url(data.url)
        PROJECT_CACHE[cache_key] = {
            "owner": owner,
            "repo": repo,
            "readme": readme[:5000],
            "files": file_list[:200],
            "issues": issues[:20],
        }

        readme_preview = readme[:800] + ("..." if len(readme) > 800 else "")

        return {
            "owner": owner,
            "repo": repo,
            "readme": readme_preview,
            "core_files": file_list[:200],
            "learning_path": [],
            "tree": tree,
            "dev_flow": "等待知识图谱加载后自动分析...",
            "code_spec": "等待知识图谱加载后自动分析...",
        }

    except httpx.HTTPStatusError as exc:
        return _analyze_error(f"GitHub API 请求失败 ({exc.response.status_code})，请检查链接或 Token")
    except httpx.RequestError as exc:
        return _analyze_error(f"网络连接 GitHub 失败：{format_error(exc)}")
    except ValueError as exc:
        return _analyze_error(str(exc))
    except Exception as exc:
        return _analyze_error(f"解析失败：{format_error(exc)}")

# AI 粘贴代码解释接口
@app.post("/ask")
async def ask_project(req: AskRequest):
    answer = await explain_pasted_code(req.code, req.question)
    return {"answer": answer}

@app.post("/file_info")
async def file_info(data: dict):
    repo_url = data.get("repo_url")
    filepath = data.get("filepath")
    if not repo_url or not filepath:
        return {"description": "参数缺失"}

    owner, repo = parse_github_url(repo_url)
    if not owner or not repo:
        return {"description": "无法解析项目链接"}

    cache_key = normalize_repo_url(repo_url)
    project = PROJECT_CACHE.get(cache_key)

    if not project:
        try:
            file_list = await get_repo_tree(owner, repo)
            project = {"files": file_list[:50]}
        except Exception:
            return {"description": "请先一键解析项目"}

    path_name = filepath.split("/")[-1]
    is_folder = "." not in path_name

    if is_folder:
        try:
            folder_files = [f for f in project["files"] if f.startswith(filepath)]
            desc = await analyze_folder_with_ai(filepath, folder_files)
            return {"description": desc}
        except Exception as e:
            return {"description": f"文件夹解析失败：{str(e)}"}

    url = f"https://api.github.com/repos/{owner}/{repo}/contents/{filepath}"
    headers = {}
    github_token = os.getenv("GITHUB_TOKEN")
    if github_token:
        headers["Authorization"] = f"token {github_token}"

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(url, headers=headers)
            if resp.status_code != 200:
                return {"description": f"获取文件失败：HTTP {resp.status_code}"}
            file_data = resp.json()
            if isinstance(file_data, list):
                return {"description": f"获取文件失败：{filepath} 是目录而非文件"}
            content = base64.b64decode(file_data.get("content", "")).decode("utf-8", errors="ignore")
            if not content and file_data.get("download_url"):
                dl = await client.get(file_data["download_url"], headers=headers)
                if dl.status_code == 200:
                    content = dl.text
    except Exception as e:
        return {"description": f"源码读取异常：{str(e)}"}

    if not content:
        return {"description": f"获取文件失败：HTTP 200 但内容为空"}

    try:
        desc = await analyze_file_with_ai(content)
    except Exception:
        desc = "AI解析失败，无法生成文件说明"

    return {"description": desc}


def _resolve_project_files(project, req_files):
    files: list[str] = []
    if project and isinstance(project.get("files"), list):
        files = [f.strip() for f in project["files"] if isinstance(f, str) and f.strip()]
    if isinstance(req_files, list):
        req_clean = [f.strip() for f in req_files if isinstance(f, str) and f.strip()]
        if len(req_clean) > len(files):
            files = req_clean
        elif not files:
            files = req_clean
    return files


def _parse_bool(value, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "")
    return bool(value)


async def _handle_project_graph(data: dict):
    from graph_service import build_fallback_graph

    repo_url = data.get("repo_url")
    cache_key = normalize_repo_url(repo_url) if repo_url else ""
    project = PROJECT_CACHE.get(cache_key) if cache_key else None
    files = _resolve_project_files(project, data.get("files"))

    if not files:
        return {
            "graph": {"nodes": [], "links": []},
            "error": "无可用文件列表，请先点击「一键解析」",
            "stats": {"verification": {"error": "无可用文件列表"}},
        }

    owner, repo = parse_github_url(repo_url)
    if (not owner or not repo) and project:
        owner = project.get("owner") or owner
        repo = project.get("repo") or repo
    if not owner or not repo:
        return {
            "graph": build_fallback_graph(files),
            "error": "无法解析仓库地址",
            "stats": {"verification": {"error": "无法解析仓库地址"}},
        }

    result = await build_project_graph(owner, repo, files)
    verification = result.pop("verification", None) or {}
    graph = {
        "nodes": result.get("nodes") or [],
        "links": result.get("links") or [],
    }
    if not graph["nodes"] and files:
        graph = build_fallback_graph(files)

    source_files = collect_source_files(files, 9999)
    languages = verification.get("languages") or [
        language_label(lang) for lang in detect_project_languages(files)
    ]
    return {
        "graph": graph,
        "stats": {
            "total_files": len(files),
            "source_files": verification.get("source_files_total", len(source_files)),
            "java_files": verification.get("source_files_total", len(source_files)),
            "languages": languages,
            "primary_language": verification.get("primary_language", languages[0] if languages else "未知"),
            "link_count": len(graph.get("links", [])),
            "parse_mode": "multi_lang_dependency",
            "verification": verification,
        },
    }


def _project_graph_error_response(data: dict, exc: Exception):
    from graph_service import build_fallback_graph

    detail = format_error(exc)
    files = _resolve_project_files(None, data.get("files"))
    graph = build_fallback_graph(files) if files else {"nodes": [], "links": []}
    source_files = collect_source_files(files, 9999)
    langs = [language_label(lang) for lang in detect_project_languages(files)]
    return JSONResponse(
        status_code=500,
        content={
            "graph": graph,
            "error": f"图谱生成异常：{detail}",
            "stats": {
                "total_files": len(files),
                "source_files": len(source_files),
                "java_files": len(source_files),
                "languages": langs,
                "primary_language": langs[0] if langs else "未知",
                "link_count": len(graph.get("links", [])),
                "verification": {
                    "error": detail,
                    "source_files_total": len(source_files),
                    "java_files_total": len(source_files),
                },
            },
        },
    )


@app.post("/project_graph")
async def get_project_graph(data: dict):
    try:
        return await _handle_project_graph(data)
    except Exception as exc:
        return _project_graph_error_response(data, exc)


@app.post("/file_source")
async def file_source(data: dict):
    """拉取单个文件原始源码。"""
    repo_url = data.get("repo_url")
    filepath = data.get("filepath")
    owner, repo = parse_github_url(repo_url)
    if not owner or not repo or not filepath:
        return {"content": "", "error": "参数缺失"}
    from graph_service import fetch_single_file
    content = await fetch_single_file(owner, repo, filepath)
    return {"content": content or "", "error": "" if content else "源码拉取失败"}


@app.post("/core_top3")
async def core_top3(data: dict):
    """独立生成 Top3 核心代码（源码 + AI 逐行解释）。"""
    repo_url = data.get("repo_url")
    owner, repo = parse_github_url(repo_url)
    cache_key = normalize_repo_url(repo_url) if repo_url else ""
    project = PROJECT_CACHE.get(cache_key) if cache_key else None
    files = _resolve_project_files(project, data.get("files"))
    pagerank_top = data.get("pagerank_top") or []
    with_explanation = _parse_bool(data.get("with_explanation"), default=True)
    single_path = (data.get("file_path") or "").strip()
    source_override = data.get("source_code")

    if not owner or not repo:
        return {"top3_core": [], "error": "无法解析仓库地址"}
    if not pagerank_top and not single_path:
        return {"top3_core": [], "error": "缺少 pagerank_top 数据"}

    try:
        if single_path:
            top3_core = [
                await build_single_top3_item(
                    owner,
                    repo,
                    single_path,
                    files,
                    {},
                    source_override=source_override if isinstance(source_override, str) else None,
                    with_explanation=with_explanation,
                )
            ]
        else:
            top3_core = await build_core_top3(
                owner,
                repo,
                pagerank_top,
                files,
                {},
                with_explanation=with_explanation,
            )
        if not top3_core:
            return {"top3_core": [], "error": "未能生成 Top3（文件列表或 PageRank 数据不匹配）"}
        return {"top3_core": top3_core}
    except Exception as exc:
        return {"top3_core": [], "error": format_error(exc)}

async def _build_dev_spec_samples(owner: str, repo: str, pagerank_top: list, all_files: list) -> list:
    """根据 PageRank Top 列表拉取核心代码片段，不再重复构建图谱。"""
    from core_top3_service import pick_top3_file_paths
    from graph_service import fetch_single_file

    if pagerank_top:
        paths = pick_top3_file_paths(pagerank_top, all_files)
    else:
        paths = collect_source_files(all_files, 3) or all_files[:3]

    samples = []
    for file_path in paths:
        code = await fetch_single_file(owner, repo, file_path)
        if code:
            samples.append({"file": file_path, "code": code[:800]})
    return samples


# 开发流程 + 代码规范 接口
@app.post("/dev_spec")
async def dev_spec(data: dict):
    repo_url = data.get("repo_url") or data.get("url")
    cache_key = normalize_repo_url(repo_url) if repo_url else ""
    project = PROJECT_CACHE.get(cache_key) if cache_key else None
    owner, repo = parse_github_url(repo_url)
    if project:
        owner = project.get("owner") or owner
        repo = project.get("repo") or repo

    if not owner or not repo:
        return {"dev_flow": "无法解析仓库地址", "code_spec": "无法解析仓库地址"}
    if not project:
        return {"dev_flow": "请先一键解析项目", "code_spec": "请先一键解析项目"}

    files = _resolve_project_files(project, data.get("files"))
    pagerank_top = data.get("pagerank_top") or []

    try:
        sample_codes = await _build_dev_spec_samples(owner, repo, pagerank_top, files)
        result = await analyze_dev_flow_and_code_spec(
            repo_name=repo,
            readme=project.get("readme") or "",
            file_list=files[:50],
            sample_codes=sample_codes,
        )
        return result
    except Exception as exc:
        detail = format_error(exc)
        return {
            "dev_flow": f"开发流程分析失败：{detail}",
            "code_spec": f"代码规范分析失败：{detail}",
        }


@app.post("/beginner_tasks")
async def beginner_tasks(data: dict):
    """AI 筛选适合新手的入门贡献任务。"""
    repo_url = data.get("repo_url") or data.get("url")
    cache_key = normalize_repo_url(repo_url) if repo_url else ""
    project = PROJECT_CACHE.get(cache_key) if cache_key else None
    owner, repo = parse_github_url(repo_url)
    if project:
        owner = project.get("owner") or owner
        repo = project.get("repo") or repo

    if not owner or not repo:
        return {"beginner_tasks": "无法解析仓库地址"}
    if not project:
        return {"beginner_tasks": "请先一键解析项目"}

    issues = project.get("issues") or []
    if not issues:
        try:
            issues = await get_issues(owner, repo)
            project["issues"] = issues[:20]
        except Exception:
            issues = []

    text = await get_beginner_friendly_tasks(
        issues,
        repo,
        readme=project.get("readme") or "",
        file_list=project.get("files") or [],
    )
    return {"beginner_tasks": text}

# 首页
@app.get("/")
async def index():
    with open(FRONTEND_PATH, "r", encoding="utf-8") as f:
        return HTMLResponse(
            f.read(),
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )