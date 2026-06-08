from ai_service import call_ai_chat


async def _suggest_tasks_from_project(repo_name: str, readme: str, file_list: list) -> str:
    """仓库无 open Issue 时，基于 README 与文件结构推荐入门贡献方向。"""
    files_preview = ", ".join([f.split("/")[-1] for f in (file_list or [])[:25]])
    prompt = f"""
项目名称：{repo_name}
README 摘要：
{(readme or '')[:3500]}

主要文件：
{files_preview}

该仓库当前没有 open Issue。请根据 README 与文件结构，推荐 2~3 个【新手可独立完成】的贡献方向（不要编造具体 Issue 编号或链接），例如：
- 补充/修正 README 或文档
- 补充注释、修正错别字
- 补充简单测试、示例代码
- 修正明显的格式/常量问题

输出格式：
1. 贡献方向：XXX
   难度：⭐(极简单)/⭐⭐(简单)
   是否新手可做：【完全适合新手】
   说明：XXX（基于 README/文件结构的真实依据）

若 README 信息不足，说明可查看 CONTRIBUTING.md 或文档目录后再选择任务。
禁止编造不存在的文件路径或 Issue！
"""
    try:
        result = await call_ai_chat([
            {"role": "system", "content": "你是开源新手导师，在无 Issue 时基于项目公开信息推荐真实可行的入门贡献方向"},
            {"role": "user", "content": prompt},
        ])
        header = "📌 当前仓库暂无 open Issue，以下为基于 README 与项目结构的入门贡献建议：\n\n"
        return header + result.strip()
    except Exception:
        return (
            "📌 当前仓库暂无 open Issue。\n"
            "建议：阅读 README / CONTRIBUTING.md，从文档修正、注释补充、简单测试等低风险改动入手。"
        )


async def get_beginner_friendly_tasks(
    issues: list,
    repo_name: str,
    readme: str = "",
    file_list: list | None = None,
) -> str:
    """根据 Issue 内容 AI 筛选新手任务；无 Issue 时基于项目信息给出建议。"""
    if not issues:
        return await _suggest_tasks_from_project(repo_name, readme, file_list or [])

    issue_context = ""
    for index, issue in enumerate(issues[:10], 1):
        title = issue.get("title", "无标题")
        content = (issue.get("body") or "")[:400]
        link = issue.get("html_url") or issue.get("url") or ""
        issue_context += f"\n【任务{index}】\n标题：{title}\n链接：{link}\n内容：{content}\n"

    prompt = f"""
项目名称：{repo_name}
待办任务列表：{issue_context}

【筛选规则：只推荐纯新手任务】
1. 无需理解项目架构，改动极小
2. 仅支持：改文档、补注释、修格式、改文字、简单常量
3. 10-30分钟可完成
4. 零开源经验也能做

【输出格式：强制包含「是否新手可做」】
最多推荐3个，格式如下：
1. 任务标题：XXX
   难度：⭐(极简单)/⭐⭐(简单)
   是否新手可做：【完全适合新手】
   任务说明：XXX

无符合任务则返回：✅ 暂无适合入门的贡献任务
禁止编造内容！
"""

    try:
        result = await call_ai_chat([
            {"role": "system", "content": "你是开源新手助手，仅通过任务内容判断难度，精准筛选入门贡献任务"},
            {"role": "user", "content": prompt},
        ])
        return result.strip()
    except Exception:
        return "⚠️ 入门任务分析失败"
