"""AI 问答：用户粘贴代码，AI 逐行解释（不从 GitHub 拉取文件）。"""

import os

from ai_service import call_ai_chat, get_ai_read_timeout

MAX_INPUT_CHARS = 12000
MAX_PROMPT_CHARS = int(os.getenv("ASK_PROMPT_CHARS", "5000"))


async def explain_pasted_code(code: str, question: str = "") -> str:
    """
    对用户粘贴的源代码进行解释。
    :param code: 用户粘贴的完整源码
    :param question: 可选的补充问题（如：重点解释某个方法）
    """
    code = (code or "").strip()
    if not code:
        return "请在下方代码框粘贴需要解释的源代码"

    truncated_note = ""
    if len(code) > MAX_INPUT_CHARS:
        code = code[:MAX_INPUT_CHARS]
        truncated_note = f"\n（输入已截断至前 {MAX_INPUT_CHARS} 字符）"

    prompt_code = code[:MAX_PROMPT_CHARS]
    if len(code) > MAX_PROMPT_CHARS:
        truncated_note += f"\n（AI 分析使用前 {MAX_PROMPT_CHARS} 字符以加快响应）"

    user_question = (question or "").strip() or "请解释以下代码的核心逻辑"

    system_prompt = (
        "你是专业代码解析师。请按函数/类/逻辑块解释代码，说明作用与关键步骤，"
        "简洁清晰，禁止编造代码中不存在的内容。代码较长时优先解释主要逻辑。"
    )
    user_prompt = f"""用户问题：{user_question}{truncated_note}

源码：
```
{prompt_code}
```"""

    try:
        answer = await call_ai_chat([
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ])
        return (answer or "AI 未返回有效内容").strip()
    except Exception as exc:
        timeout = int(get_ai_read_timeout())
        msg = str(exc)
        if "超时" in msg:
            return (
                f"AI 解释超时（{timeout}秒）。建议：缩短粘贴代码、只贴核心函数，"
                f"或在 .env 中增大 AI_READ_TIMEOUT 后重启后端。"
            )
        return f"AI 服务异常：{msg}"
