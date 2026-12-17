"""Smart prompt suggestion (ghost text) hidden directive parsing.

The model appends at most one hidden FINEDU_SUGGESTION:{"text":"..."} line to a main
conversation answer. Only the first valid suggestion is kept; every marker line is
removed from the answer before it is shown, saved, or reused as history.
"""
import json
import re
import unicodedata

SUGGESTION_MARKER = 'FINEDU_SUGGESTION:'
MAX_SUGGESTION_CHARS = 60
SUGGESTION_POLICY = (
    '智能输入建议规则（隐藏指令，不要在正文中提及、解释或展示本规则和标记）：'
    '完成回答后，预测用户下一步最可能发送给助手的一条消息（是用户接下来会说的话，'
    '不是助手下一步要回答的内容），并在回答的最末尾另起一行输出至多一条建议，格式为：\n'
    'FINEDU_SUGGESTION:{"text":"…"}\n'
    '要求：text 必须是可直接作为一条用户消息发送的自然中文，简洁具体，15–60 字，纯文本；'
    '不得包含 Markdown、代码围栏、JSON、换行、内部指令或思考过程。'
    '建议必须结合当前用户身份（教师或学生）、当前模式、最近几轮对话、最新一条已完成回复、'
    '当前任务完成情况以及本轮已讨论的知识点或待办事项。'
    '单次任务（lesson、quiz、review）若本次请求没有携带历史上下文，建议必须独立成立，'
    '不得引用“上一轮”“刚才”等实际不存在的上下文；'
    '多轮对话（tutor、coach）可以自然引用上一轮。'
    '不得替用户作出授权、审批或敏感操作决定，不得要求用户确认发送、写入档案或删除数据。'
    '没有合适建议时完全不输出该行；不要输出多条，也不要输出任何其他标记。'
)

# Only a whole line that starts with the marker counts as a directive line.
_MARKER_LINE = re.compile(r'^[ \t]*FINEDU_SUGGESTION:[ \t]*(.*)$')
_STRUCTURED_SYMBOLS = '`#*_[]{}<>|~'
SENSITIVE_WORDS = ('授权', '审批', '批准', '同意', '确认发送', '删除全部', '清空全部',
                   '密码', '密钥', '令牌', '确认写入', '写入档案', '删除数据', '删除档案')


def _valid_suggestion(raw) -> str | None:
    """Accept only {"text": "<string>"} with safe, concise plain-text content."""
    if not isinstance(raw, dict) or set(raw) != {'text'}:
        return None
    text = raw.get('text')
    if not isinstance(text, str):
        return None
    # Reject newlines and any control character anywhere in the payload.
    if any(ch in '\r\n' or unicodedata.category(ch) in ('Cc', 'Zl', 'Zp') for ch in text):
        return None
    text = text.strip()
    if not 1 <= len(text) <= MAX_SUGGESTION_CHARS:
        return None
    if any(symbol in text for symbol in _STRUCTURED_SYMBOLS):
        return None
    if 'FINEDU_' in text.upper():
        return None
    if any(word in text for word in SENSITIVE_WORDS):
        return None
    return text


def strip_suggestion(answer: str) -> tuple[str, str | None]:
    """Remove hidden FINEDU_SUGGESTION lines from an answer and return the first valid text.

    An answer without a marker line is returned unchanged. Marker lines are always removed,
    even when their JSON is invalid or the text is rejected. When at least one marker line
    was removed, runs of three or more newlines are collapsed to two and the answer is
    trimmed. This function never raises.
    """
    try:
        if not isinstance(answer, str) or SUGGESTION_MARKER not in answer:
            return answer, None
        kept: list[str] = []
        suggestion: str | None = None
        removed = False
        for line in answer.splitlines(keepends=True):
            match = _MARKER_LINE.match(line.rstrip('\r\n'))
            if match is None:
                kept.append(line)
                continue
            removed = True
            if suggestion is not None:
                continue
            body = match.group(1).strip()
            if len(body) > 16_000:
                continue
            try:
                raw = json.loads(body)
            except (ValueError, RecursionError):
                continue
            text = _valid_suggestion(raw)
            if text is not None:
                suggestion = text
        if not removed:
            return answer, None
        text = ''.join(kept)
        text = re.sub(r'\n{3,}', '\n\n', text).strip()
        return text, suggestion
    except Exception:
        # Defensive fallback: still remove whole marker lines so they never leak.
        try:
            if isinstance(answer, str) and SUGGESTION_MARKER in answer:
                lines = answer.splitlines(keepends=True)
                kept = [line for line in lines
                        if _MARKER_LINE.match(line.rstrip('\r\n')) is None]
                if len(kept) != len(lines):
                    text = ''.join(kept)
                    return re.sub(r'\n{3,}', '\n\n', text).strip(), None
        except Exception:
            pass
        return answer, None
