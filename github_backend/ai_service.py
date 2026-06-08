import asyncio
import os

import httpx
from dotenv import load_dotenv

_ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
load_dotenv(_ENV_PATH)

AI_READ_TIMEOUT = float(os.getenv("AI_READ_TIMEOUT", "180"))
AI_MAX_TOKENS = int(os.getenv("AI_MAX_TOKENS", "2048"))
_AI_SEMAPHORE = asyncio.Semaphore(int(os.getenv("AI_MAX_CONCURRENT", "3")))


def get_ai_read_timeout() -> float:
    return AI_READ_TIMEOUT


def get_chat_completions_url() -> str:
    base = (os.getenv("AI_BASE_URL") or "https://api.siliconflow.cn/v1").strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def _parse_api_error(resp: httpx.Response) -> str:
    try:
        err = resp.json()
        if isinstance(err, dict):
            if isinstance(err.get("error"), dict):
                return err["error"].get("message") or str(err["error"])
            return err.get("message") or err.get("error") or str(err)
        return str(err)
    except Exception:
        text = (resp.text or "").strip()
        return text[:500] if text else f"HTTP {resp.status_code}"


def _http_timeout() -> httpx.Timeout:
    return httpx.Timeout(30.0, read=AI_READ_TIMEOUT)


async def call_ai_chat(messages: list, retries: int = 2) -> str:
    """统一 AI 调用（限流 + 重试）。"""
    api_key = os.getenv("AI_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise ValueError(
            "未配置 AI_API_KEY，请在 github_backend/.env 中设置（并重启后端）"
        )

    model = os.getenv("AI_MODEL", "nex-agi/Nex-N2-Pro")
    url = get_chat_completions_url()
    last_error = "未知错误"

    for attempt in range(retries + 1):
        async with _AI_SEMAPHORE:
            try:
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
                            "max_tokens": AI_MAX_TOKENS,
                            "temperature": 0.2,
                        },
                    )
                if resp.status_code == 200:
                    data = resp.json()
                    content = data["choices"][0]["message"]["content"]
                    if not content or not str(content).strip():
                        raise ValueError("AI 返回空内容")
                    return str(content)

                last_error = _parse_api_error(resp)
                if resp.status_code in (429, 503, 502) and attempt < retries:
                    await asyncio.sleep(2 * (attempt + 1))
                    continue
                raise ValueError(f"HTTP {resp.status_code}: {last_error}")
            except httpx.TimeoutException:
                last_error = f"AI 请求超时（{int(AI_READ_TIMEOUT)}秒）"
                if attempt < retries:
                    await asyncio.sleep(2)
                    continue
                raise ValueError(last_error) from None
            except ValueError:
                raise
            except Exception as exc:
                last_error = str(exc) or type(exc).__name__
                if attempt < retries:
                    await asyncio.sleep(2)
                    continue
                raise ValueError(last_error) from exc

    raise ValueError(last_error)


async def analyze_file_with_ai(source_code: str) -> str:
    prompt = f"""
基于以下源码，严格按照格式输出，不要多余内容：
1. 一句话总结文件功能
2. 内部所有函数/方法的名称及作用
3. 引入的第三方库/外部模块/外部接口的名称及作用
4. 使用的全局变量/环境变量/配置项名称及作用

源码：
{source_code[:3000]}
"""
    analysis = await call_ai_chat([
        {"role": "system", "content": "专业源码分析师，输出精简、结构化、无废话"},
        {"role": "user", "content": prompt},
    ])
    return analysis.strip()


async def analyze_folder_with_ai(folder_name: str, file_list: list) -> str:
    files_str = "\n".join(file_list[:30])
    prompt = f"""
文件夹路径：{folder_name}
文件夹下文件：
{files_str}

请严格按格式输出，精简无废话：
1. 文件夹定位（如：控制层/业务层/数据访问层/配置层/实体类层/工具类/公共组件等）
2. 该文件夹整体作用（核心功能、职责、在项目中的角色）
3. 文件夹下文件的统一用途说明
"""
    analysis = await call_ai_chat([
        {"role": "system", "content": "你是项目架构师，精准分析文件夹模块定位和作用"},
        {"role": "user", "content": prompt},
    ])
    return analysis.strip()
