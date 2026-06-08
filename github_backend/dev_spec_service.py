import asyncio
import os

import httpx
from dotenv import load_dotenv

from ai_service import _http_timeout, get_chat_completions_url
from lang_support import detect_project_languages, language_label

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# 开发流程/规范：长文输出，单独提高 token 上限（不影响其他 AI 功能）
DEV_SPEC_MAX_TOKENS = int(os.getenv("DEV_SPEC_MAX_TOKENS", "8192"))


def _primary_language_label(file_list: list) -> str:
    langs = detect_project_languages(file_list or [])
    if not langs:
        return "通用"
    if len(langs) == 1:
        return language_label(langs[0])
    return "、".join(language_label(lang) for lang in langs)


def _extract_message_text(message: dict) -> str:
    """Nex-N2-Pro 等模型可能把正文放在 reasoning_content，content 为空。"""
    if not isinstance(message, dict):
        return ""
    content = (message.get("content") or "").strip()
    if content:
        return content
    reasoning = (message.get("reasoning_content") or "").strip()
    return reasoning


async def _call_dev_spec_ai(messages: list) -> str:
    api_key = os.getenv("AI_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise ValueError("未配置 AI_API_KEY")

    model = os.getenv("AI_MODEL", "nex-agi/Nex-N2-Pro")
    url = get_chat_completions_url()

    async with httpx.AsyncClient(timeout=_http_timeout()) as client:
        resp = await client.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": messages,
                "max_tokens": DEV_SPEC_MAX_TOKENS,
                "temperature": 0.2,
            },
        )

    if resp.status_code != 200:
        raise ValueError(f"HTTP {resp.status_code}: {(resp.text or '')[:300]}")

    data = resp.json()
    text = _extract_message_text(data.get("choices", [{}])[0].get("message", {}))
    if not text:
        raise ValueError("AI 返回空内容")
    return text


async def analyze_dev_flow_and_code_spec(
    repo_name: str,
    readme: str,
    file_list: list,
    sample_codes: list,
) -> dict:
    """统一分析：开发流程 + 代码规范（支持 Java / Python / C / C++）。"""
    if not readme and not file_list:
        return {
            "dev_flow": "暂无项目信息，无法分析开发流程",
            "code_spec": "暂无项目信息，无法分析代码规范",
        }

    lang_hint = _primary_language_label(file_list)
    files_preview = ", ".join([f.split("/")[-1] for f in file_list[:20]])
    code_samples = "\n\n".join([
        f"📄 文件路径：{s['file']}\n💻 代码片段：\n{s['code'][:600]}"
        for s in sample_codes
    ])

    flow_prompt = f"""
【项目基础信息】
项目名称：{repo_name}
主要语言：{lang_hint}
README核心内容：{readme[:4000]}
项目文件结构：{files_preview}
核心代码示例：{code_samples}

【分析任务：严格基于项目真实信息，禁止编造，必须分点详细说明】
请全面分析项目**开发流程**，包含以下维度：
1. 开发环境要求（语言运行时、构建工具、依赖管理、数据库/中间件、IDE）
2. 项目构建、编译、本地启动/运行方式
3. Git 分支管理、代码提交规范
4. 团队协作流程（编码/自测/联调/Code Review）
5. 测试规范（单元测试、集成测试等，按项目实际）
6. 打包、部署、发布流程（若有）
7. 日志、配置、文档管理规范

【输出要求】
- 结构清晰，分模块、分序号展示
- 语言专业、简洁，贴合 {lang_hint} 项目实践
- 无信息的维度标注：未在项目中体现
"""

    spec_prompt = f"""
【项目基础信息】
项目名称：{repo_name}
主要语言：{lang_hint}
核心代码片段：{code_samples}
文件目录结构：{files_preview}

【分析任务：严格基于真实代码，禁止编造，必须分点详细说明】
针对该 {lang_hint} 项目，深度分析**代码规范与结构规范**，包含以下维度：
1. 目录/模块分层规范
2. 文件、类、函数/方法命名规范
3. 变量、常量、参数命名规范
4. 注释与文档规范
5. 代码格式（缩进、空行、括号/块风格）
6. 编码约束（常量、异常/错误处理、日志等）
7. 架构/模块划分（按语言惯例：Java 包结构、Python 模块、C/C++ 头文件组织等）
8. 与常见行业规范的符合度（Java 规约、PEP8、Google C/C++ Style 等，按实际语言）

【输出要求】
- 结构清晰，分模块、分序号展示
- 只陈述事实，指出优点与可优化点
- 无信息的维度标注：未在项目中体现
"""

    try:
        dev_flow, code_spec = await asyncio.gather(
            _call_dev_spec_ai([
                {
                    "role": "system",
                    "content": "你是资深软件架构师，熟悉 Java、Python、C、C++ 项目开发流程，严格基于项目事实输出结构化结果，绝不推测、不编造",
                },
                {"role": "user", "content": flow_prompt},
            ]),
            _call_dev_spec_ai([
                {
                    "role": "system",
                    "content": "你是资深代码评审专家，熟悉 Java、Python、C、C++ 编码规范，专注命名、结构与风格分析，输出可落地结果",
                },
                {"role": "user", "content": spec_prompt},
            ]),
        )

        return {
            "dev_flow": (dev_flow or "").strip() or "开发流程分析失败",
            "code_spec": (code_spec or "").strip() or "代码规范分析失败",
        }
    except Exception as e:
        return {
            "dev_flow": f"开发流程分析失败：{str(e)}",
            "code_spec": f"代码规范分析失败：{str(e)}",
        }
