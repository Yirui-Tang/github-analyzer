import httpx
import os
import base64
from dotenv import load_dotenv

load_dotenv()
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
HEADERS = {"Authorization": f"token {GITHUB_TOKEN}"} if GITHUB_TOKEN else {}
API_HEADERS = {
    **HEADERS,
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}
TIMEOUT = httpx.Timeout(60.0)


async def get_readme(owner: str, repo: str) -> str:
    url = f"https://api.github.com/repos/{owner}/{repo}/readme"
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        resp = await client.get(url, headers=API_HEADERS)
        if resp.status_code == 404:
            return "README 未找到"
        resp.raise_for_status()
        data = resp.json()
        return base64.b64decode(data["content"]).decode("utf-8", errors="ignore")


async def get_repo_tree(owner: str, repo: str) -> list:
    url_repo = f"https://api.github.com/repos/{owner}/{repo}"
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        resp_repo = await client.get(url_repo, headers=API_HEADERS)
        if resp_repo.status_code == 404:
            raise ValueError("仓库不存在，或当前 Token 无权访问该私有仓库")
        if resp_repo.status_code == 403:
            raise ValueError("GitHub API 限流或 Token 权限不足，请稍后重试")
        resp_repo.raise_for_status()
        default_branch = resp_repo.json()["default_branch"]

        url_tree = (
            f"https://api.github.com/repos/{owner}/{repo}/git/trees/"
            f"{default_branch}?recursive=1"
        )
        resp_tree = await client.get(url_tree, headers=API_HEADERS)
        resp_tree.raise_for_status()
        tree = resp_tree.json().get("tree", [])
        return [item["path"] for item in tree if item["type"] == "blob"]


def _normalize_issues(raw_list: list) -> list:
    if not isinstance(raw_list, list):
        return []
    seen: set[str] = set()
    result = []
    for item in raw_list:
        if not isinstance(item, dict) or "title" not in item:
            continue
        if item.get("pull_request"):
            continue
        url = item.get("html_url") or ""
        if url in seen:
            continue
        seen.add(url)
        result.append({
            "title": item.get("title", ""),
            "html_url": url,
            "body": item.get("body") or "",
            "labels": item.get("labels") or [],
        })
    return result


async def get_issues(owner: str, repo: str) -> list:
    """拉取 open Issues，依次尝试列表接口与 Search API。"""
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        list_url = (
            f"https://api.github.com/repos/{owner}/{repo}/issues"
            f"?state=open&per_page=30&sort=updated&direction=desc"
        )
        resp = await client.get(list_url, headers=API_HEADERS)
        if resp.status_code == 200:
            issues = _normalize_issues(resp.json())
            if issues:
                return issues[:20]

        search_url = (
            "https://api.github.com/search/issues"
            f"?q=repo:{owner}/{repo}+is:issue+state:open&sort=updated&per_page=20"
        )
        search_resp = await client.get(search_url, headers=API_HEADERS)
        if search_resp.status_code == 200:
            data = search_resp.json()
            issues = _normalize_issues(data.get("items") or [])
            if issues:
                return issues[:20]

        if resp.status_code not in (200, 404):
            return []

        repo_resp = await client.get(
            f"https://api.github.com/repos/{owner}/{repo}",
            headers=API_HEADERS,
        )
        if repo_resp.status_code == 200 and not repo_resp.json().get("has_issues", True):
            return []

    return []
