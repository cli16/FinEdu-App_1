"""学习教练：学习方法论 Skill、学习档案工作区文件读写与隐藏指令协议。

Study archives are real workspace files under ``<workspace root>/workspaces/student/study-coach``.
The coach model may return hidden ``FINEDU_STUDY: {...}`` lines after its answer; the caller
strips those lines from every answer and applies them only for the ``coach`` mode.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

STUDY_DIR = 'study-coach'
SKILL_NAME = 'study-coach'
DEFAULT_SKILL_PATH = Path(__file__).resolve().parent / 'skills' / 'study-coach' / 'SKILL.md'

MAX_OPS = 20
MAX_PROFILE = 20_000
MAX_PLAN = 20_000
MAX_REPORT = 20_000
MAX_REPORTS = 12
MAX_TASKS = 400
MAX_MASTERY = 200
MAX_MISTAKES = 500
MAX_STREAK = 10_000

MAX_SUBJECT = 80
MAX_QUESTION = 500
MAX_ANSWER = 500
MAX_ERROR_TYPE = 40
MAX_TASK_TOPIC = 80
MAX_MASTERY_KEY = 40

PROMPT_PROFILE = 6_000
PROMPT_PLAN = 6_000
PROMPT_PROGRESS = 4_000
PROMPT_MISTAKES = 6_000
TRUNCATED = '…（内容过长，已截断）'

ERR_SKILL = '学习方法论文件不可用，请重新安装应用。'
ERR_READ = '无法读取学习档案，请检查本地数据。'
ERR_WRITE = '学习档案写入失败，请检查本地数据。'

DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
WEEK_RE = re.compile(r'^\d{4}-W\d{2}$')
ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,16}$')
MARKER_RE = re.compile(r'^[ \t]*FINEDU_STUDY:[ \t]*(.*)$')

TASK_STATUSES = ('todo', 'doing', 'done', 'skipped')
ERROR_TYPES = ('概念理解', '计算失误', '审题偏差', '记忆遗忘', '迁移困难')

MISTAKE_FIELDS = ('id', 'date', 'topic', 'question', 'my_answer', 'correct_answer',
                  'error_type', 'stage', 'next_review')
_MISTAKE_FIXED = ('date', 'topic', 'question', 'my_answer', 'correct_answer',
                  'error_type', 'stage', 'next_review')

_REQUIRED_SKILL_SECTIONS = ('## 角色', '## 七步流程', '## 提问策略', '## 批改 Rubric', '## 文件更新规则')

STUDY_POLICY = """隐藏的学习档案协议（只在回答正文之后输出指令行；不要向学生展示、复述或提及指令格式与 JSON）：
若本轮需要更新学习档案，在回答正文之后另起一行，每行输出一条指令，格式为：
FINEDU_STUDY: {"op": "..."}
可用指令（只能修改 study-coach 学习档案，不支持其它文件或路径）：
1. profile：{"op":"profile","markdown":"完整的新版 profile.md 内容"}（1–20000 字；同一天重复诊断时覆盖旧画像）
2. plan：{"op":"plan","markdown":"完整的新版 plan/plan.md 内容"}（1–20000 字；先给草案、学生确认后再写入）
3. progress：{"op":"progress","week":"YYYY-Www","streak":3,"tasks":[{"date":"YYYY-MM-DD","topic":"知识点","status":"todo|doing|done|skipped","score":80}],"mastery":{"知识点":0.72}}（可只带需要更新的字段；tasks 按 (date, topic) 覆盖或追加；mastery 合并；streak 为 0–10000 的整数）
4. mistake：{"op":"mistake","entry":{"id":"001","date":"YYYY-MM-DD","topic":"知识点","question":"题干","my_answer":"学生的真实作答","correct_answer":"正确答案","error_type":"概念理解|计算失误|审题偏差|记忆遗忘|迁移困难","stage":1,"next_review":"YYYY-MM-DD"}}（id 可省略以自动编号；同 id 覆盖；最多 500 行；stage 取 0–8）
5. review：{"op":"review","id":"001","stage":2,"next_review":"YYYY-MM-DD"}（更新已有错题的复习阶段与下次复习日期；stage 取 0–8；id 必须已存在）
6. report：{"op":"report","week":"YYYY-Www","markdown":"完整周报 markdown"}（1–20000 字；最多保留 12 份周报，超出时保留最新周次）
规则：每条指令必须是一行合法 JSON；单轮最多应用 20 条指令；不要输出任何其它文件路径；不要写入真实姓名、联系方式、学校等个人信息或密钥/凭据；不需要更新档案时就完全不输出 FINEDU_STUDY 行。画像、计划、周报是待审批草案，用户必须在应用内确认后才能写入，即使用户已在对话中同意也不得声称已保存。正文简述拟议变更，不显示指令本身。"""


class StudyError(Exception):
    """Only fixed, user-safe messages may cross the API boundary."""


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    markdown: str


def archive_root(root) -> Path:
    """The study-coach directory inside the student's local workspace."""
    return Path(root) / 'workspaces' / 'student' / STUDY_DIR


def load_skill(path=None) -> Skill:
    """Load and validate the study-coach methodology skill file."""
    target = Path(path) if path is not None else DEFAULT_SKILL_PATH
    try:
        text = target.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as exc:
        raise StudyError(ERR_SKILL) from exc
    match = re.match(r'^---\s*\n(.*?)\n---\s*\n(.*)$', text, flags=re.S)
    if not match:
        raise StudyError(ERR_SKILL)
    meta = {}
    for line in match.group(1).splitlines():
        if ':' in line:
            key, _, value = line.partition(':')
            meta[key.strip()] = value.strip()
    name = meta.get('name', '')
    description = meta.get('description', '')
    markdown = match.group(2).strip()
    if name != SKILL_NAME or not description or any(section not in markdown for section in _REQUIRED_SKILL_SECTIONS):
        raise StudyError(ERR_SKILL)
    return Skill(name, description, markdown)


def strip_study_markers(answer: str) -> tuple[str, list[dict]]:
    """Remove hidden ``FINEDU_STUDY:`` lines from an answer and collect their JSON objects."""
    kept = []
    ops = []
    matched = False
    for line in answer.splitlines():
        match = MARKER_RE.match(line)
        if not match:
            kept.append(line)
            continue
        matched = True
        payload = match.group(1).strip()
        try:
            value = json.loads(payload)
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict):
            ops.append(value)
    if not matched:
        return answer, []
    return '\n'.join(kept).rstrip(), ops


def _write_atomic(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(handle, 'w', encoding='utf-8', newline='') as stream:
            stream.write(text)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def _default_progress() -> dict:
    return {'week': '', 'streak': 0, 'tasks': [], 'mastery': {}}


def _check_markdown(value, limit: int):
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if 1 <= len(text) <= limit else None


def _clean_task(item):
    if not isinstance(item, dict):
        return None
    date = item.get('date')
    topic = item.get('topic')
    status = item.get('status')
    if not isinstance(date, str) or not DATE_RE.fullmatch(date):
        return None
    if not isinstance(topic, str) or not 1 <= len(topic.strip()) <= MAX_TASK_TOPIC:
        return None
    if status not in TASK_STATUSES:
        return None
    task = {'date': date, 'topic': topic.strip(), 'status': status}
    score = item.get('score')
    if score is not None:
        if type(score) not in (int, float) or not 0 <= score <= 100:
            return None
        task['score'] = score
    return task


def _clean_progress(data) -> dict:
    result = _default_progress()
    if not isinstance(data, dict):
        return result
    week = data.get('week')
    if isinstance(week, str) and (not week or WEEK_RE.fullmatch(week)):
        result['week'] = week
    streak = data.get('streak')
    if type(streak) is int and 0 <= streak <= MAX_STREAK:
        result['streak'] = streak
    tasks = data.get('tasks')
    if isinstance(tasks, list):
        for item in tasks:
            task = _clean_task(item)
            if task is not None and len(result['tasks']) < MAX_TASKS:
                result['tasks'].append(task)
    mastery = data.get('mastery')
    if isinstance(mastery, dict):
        for key, value in mastery.items():
            if not isinstance(key, str):
                continue
            name = key.strip()
            if (1 <= len(name) <= MAX_MASTERY_KEY and type(value) in (int, float)
                    and 0 <= value <= 1 and len(result['mastery']) < MAX_MASTERY):
                result['mastery'][name] = value
    return result


def _read_progress(path: Path) -> dict:
    if not path.exists():
        return _default_progress()
    try:
        text = path.read_text(encoding='utf-8')
    except OSError as exc:
        raise StudyError(ERR_READ) from exc
    except UnicodeDecodeError:
        return _default_progress()
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return _default_progress()
    return _clean_progress(data)


def _validated_fields(source) -> dict | None:
    """Validate the fixed fields of a mistake row (shared by the CSV reader and the op handler)."""
    if not isinstance(source, dict):
        return None
    fields = {}
    for key in ('date', 'next_review'):
        value = source.get(key)
        if not isinstance(value, str) or not DATE_RE.fullmatch(value.strip()):
            return None
        fields[key] = value.strip()
    limits = (('topic', 1, MAX_SUBJECT), ('question', 1, MAX_QUESTION),
              ('my_answer', 0, MAX_ANSWER), ('correct_answer', 1, MAX_ANSWER),
              ('error_type', 1, MAX_ERROR_TYPE))
    for key, low, high in limits:
        value = source.get(key)
        if not isinstance(value, str):
            return None
        text = value.strip()
        if not low <= len(text) <= high:
            return None
        if key == 'error_type' and text not in ERROR_TYPES:
            return None
        fields[key] = text
    stage = source.get('stage')
    if isinstance(stage, str):
        try:
            stage = int(stage.strip())
        except ValueError:
            return None
    if type(stage) is not int or not 0 <= stage <= 8:
        return None
    fields['stage'] = stage
    return fields


def _read_mistakes(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding='utf-8-sig')
    except (OSError, UnicodeDecodeError) as exc:
        raise StudyError(ERR_READ) from exc
    rows = []
    try:
        reader = csv.DictReader(io.StringIO(text))
        for raw in reader:
            if not isinstance(raw, dict):
                continue
            memory_id = raw.get('id')
            if not isinstance(memory_id, str) or not ID_RE.fullmatch(memory_id):
                continue
            fields = _validated_fields(raw)
            if fields is None:
                continue
            row = {'id': memory_id, **fields}
            for index, existing in enumerate(rows):
                if existing['id'] == memory_id:
                    rows[index] = row
                    break
            else:
                rows.append(row)
            if len(rows) >= MAX_MISTAKES:
                break
    except csv.Error:
        pass
    return rows


def _write_mistakes(path: Path, rows: list[dict]):
    buffer = io.StringIO(newline='')
    writer = csv.DictWriter(buffer, fieldnames=list(MISTAKE_FIELDS), lineterminator='\n',
                            extrasaction='ignore')
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    _write_atomic(path, '\ufeff' + buffer.getvalue())


def _apply_progress_op(op: dict, current: dict) -> dict | None:
    if not any(key in op for key in ('week', 'streak', 'tasks', 'mastery')):
        return None
    result = {'week': current.get('week', ''), 'streak': current.get('streak', 0),
              'tasks': [dict(item) for item in current.get('tasks', [])],
              'mastery': dict(current.get('mastery', {}))}
    if 'week' in op:
        week = op.get('week')
        if not isinstance(week, str) or (week and not WEEK_RE.fullmatch(week)):
            return None
        result['week'] = week
    if 'streak' in op:
        streak = op.get('streak')
        if type(streak) is not int or not 0 <= streak <= MAX_STREAK:
            return None
        result['streak'] = streak
    if 'tasks' in op:
        tasks = op.get('tasks')
        if not isinstance(tasks, list):
            return None
        merged = result['tasks']
        for item in tasks:
            task = _clean_task(item)
            if task is None:
                return None
            for index, existing in enumerate(merged):
                if existing['date'] == task['date'] and existing['topic'] == task['topic']:
                    merged[index] = task
                    break
            else:
                merged.append(task)
        if len(merged) > MAX_TASKS:
            return None
        result['tasks'] = merged
    if 'mastery' in op:
        mastery = op.get('mastery')
        if not isinstance(mastery, dict):
            return None
        merged = result['mastery']
        for key, value in mastery.items():
            if not isinstance(key, str):
                return None
            name = key.strip()
            if not 1 <= len(name) <= MAX_MASTERY_KEY:
                return None
            if type(value) not in (int, float) or not 0 <= value <= 1:
                return None
            merged[name] = value
        if len(merged) > MAX_MASTERY:
            return None
        result['mastery'] = merged
    return result


def _apply_mistake_op(op: dict, rows: list[dict]) -> list[dict] | None:
    entry = op.get('entry')
    fields = _validated_fields(entry)
    if fields is None:
        return None
    raw_id = entry.get('id')
    existing_ids = [row['id'] for row in rows]
    if raw_id is None or raw_id == '':
        numbers = [int(item) for item in existing_ids if item.isdigit()]
        memory_id = f'{max(numbers) + 1 if numbers else 1:03d}'
    elif isinstance(raw_id, str) and ID_RE.fullmatch(raw_id):
        memory_id = raw_id
    else:
        return None
    row = {'id': memory_id, **fields}
    updated = [dict(item) for item in rows]
    for index, item in enumerate(updated):
        if item['id'] == memory_id:
            updated[index] = row
            return updated
    if len(updated) >= MAX_MISTAKES:
        return None
    updated.append(row)
    return updated


def _apply_review_op(op: dict, rows: list[dict]) -> list[dict] | None:
    memory_id = op.get('id')
    stage = op.get('stage')
    next_review = op.get('next_review')
    if not isinstance(memory_id, str) or not ID_RE.fullmatch(memory_id):
        return None
    if type(stage) is not int or not 0 <= stage <= 8:
        return None
    if not isinstance(next_review, str) or not DATE_RE.fullmatch(next_review):
        return None
    updated = [dict(item) for item in rows]
    for item in updated:
        if item['id'] == memory_id:
            item['stage'] = stage
            item['next_review'] = next_review
            return updated
    return None


def _prune_reports(directory: Path):
    weeks = sorted(path.stem for path in directory.glob('*.md') if WEEK_RE.fullmatch(path.stem))
    while len(weeks) > MAX_REPORTS:
        oldest = weeks.pop(0)
        try:
            (directory / f'{oldest}.md').unlink()
        except OSError:
            logger.warning('Could not prune an old study report file.')


_ARCHIVE_LOCKS: dict[str, threading.Lock] = {}
_ARCHIVE_LOCKS_GUARD = threading.Lock()


def _archive_write_lock(root) -> threading.Lock:
    """Return the lock that serializes study archive writes for one student workspace.

    The backend is a single process, so a per-workspace threading lock is enough. A future
    multi-process backend would need a file lock or transactional storage instead.
    """
    key = os.path.normcase(os.path.realpath(os.path.abspath(str(archive_root(root)))))
    with _ARCHIVE_LOCKS_GUARD:
        return _ARCHIVE_LOCKS.setdefault(key, threading.Lock())


def stage_study_ops(root, ops):
    """Keep only normalized, whitelisted critical drafts. No paths or executable ops come from UI."""
    ordinary, pending = [], {}
    for op in ops[:MAX_OPS]:
        kind = op.get('op')
        if kind not in ('profile', 'plan', 'report'):
            ordinary.append(op)
            continue
        week = op.get('week') if kind == 'report' else ''
        text = _check_markdown(op.get('markdown'), {'profile': MAX_PROFILE, 'plan': MAX_PLAN,
                                                    'report': MAX_REPORT}[kind])
        if not text or (kind == 'report' and (not isinstance(week, str) or not WEEK_RE.fullmatch(week))):
            logger.warning('Skipped an invalid study draft.')
            continue
        pending[kind, week] = dict(op=kind, week=week, markdown=text)
    if ordinary:
        apply_study_ops(root, ordinary)
    return list(pending.values())


def apply_study_ops(root, ops) -> list[str]:
    """Validate and apply hidden study ops to the workspace files (best effort, never raises).

    The whole read-merge-write sequence is serialized per workspace so concurrent coach jobs
    cannot overwrite each other's updates to progress.json or mistakes.csv.
    """
    with _archive_write_lock(root):
        return _apply_study_ops(archive_root(root), ops)


def _apply_study_ops(base: Path, ops) -> list[str]:
    applied: list[str] = []
    for op in list(ops)[:MAX_OPS]:
        if not isinstance(op, dict):
            continue
        name = op.get('op')
        try:
            if name == 'profile':
                text = _check_markdown(op.get('markdown'), MAX_PROFILE)
                if text is None:
                    raise ValueError
                _write_atomic(base / 'profile.md', text + '\n')
            elif name == 'plan':
                text = _check_markdown(op.get('markdown'), MAX_PLAN)
                if text is None:
                    raise ValueError
                _write_atomic(base / 'plan' / 'plan.md', text + '\n')
            elif name == 'progress':
                current = _read_progress(base / 'progress' / 'progress.json')
                updated = _apply_progress_op(op, current)
                if updated is None:
                    raise ValueError
                _write_atomic(base / 'progress' / 'progress.json',
                              json.dumps(updated, ensure_ascii=False, indent=2) + '\n')
            elif name == 'mistake':
                rows = _read_mistakes(base / 'mistakes' / 'mistakes.csv')
                updated = _apply_mistake_op(op, rows)
                if updated is None:
                    raise ValueError
                _write_mistakes(base / 'mistakes' / 'mistakes.csv', updated)
            elif name == 'review':
                rows = _read_mistakes(base / 'mistakes' / 'mistakes.csv')
                updated = _apply_review_op(op, rows)
                if updated is None:
                    raise ValueError
                _write_mistakes(base / 'mistakes' / 'mistakes.csv', updated)
            elif name == 'report':
                week = op.get('week')
                text = _check_markdown(op.get('markdown'), MAX_REPORT)
                if not isinstance(week, str) or not WEEK_RE.fullmatch(week) or text is None:
                    raise ValueError
                directory = base / 'reports'
                _write_atomic(directory / f'{week}.md', text + '\n')
                _prune_reports(directory)
            else:
                raise ValueError
        except (StudyError, OSError, ValueError, TypeError, KeyError):
            logger.warning('Skipped an invalid or unwritable study archive op.')
            continue
        applied.append(name)
    return applied


def _mtime(path: Path):
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _read_markdown_file(path: Path) -> str:
    if not path.exists():
        return ''
    try:
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as exc:
        raise StudyError(ERR_READ) from exc


def _read_reports(directory: Path) -> list[tuple[str, str]]:
    if not directory.is_dir():
        return []
    try:
        files = [path for path in directory.iterdir()
                 if path.is_file() and path.suffix == '.md' and WEEK_RE.fullmatch(path.stem)]
    except OSError as exc:
        raise StudyError(ERR_READ) from exc
    reports = []
    for path in sorted(files, key=lambda item: item.stem, reverse=True)[:MAX_REPORTS]:
        try:
            reports.append((path.stem, path.read_text(encoding='utf-8')))
        except (OSError, UnicodeDecodeError) as exc:
            raise StudyError(ERR_READ) from exc
    return reports


def _read_archive_data(root) -> dict:
    base = archive_root(root)
    profile = _read_markdown_file(base / 'profile.md')
    plan = _read_markdown_file(base / 'plan' / 'plan.md')
    progress = _read_progress(base / 'progress' / 'progress.json')
    mistakes = _read_mistakes(base / 'mistakes' / 'mistakes.csv')
    reports = _read_reports(base / 'reports')
    stamps = [stamp for stamp in (
        _mtime(base / 'profile.md'), _mtime(base / 'plan' / 'plan.md'),
        _mtime(base / 'progress' / 'progress.json'), _mtime(base / 'mistakes' / 'mistakes.csv'),
        *(_mtime(base / 'reports' / f'{week}.md') for week, _ in reports),
    ) if stamp is not None]
    updated = datetime.fromtimestamp(max(stamps)).strftime('%Y-%m-%dT%H:%M:%S') if stamps else ''
    return {'profile': profile, 'plan': plan, 'progress': progress, 'mistakes': mistakes,
            'reports': reports, 'updatedAt': updated}


def read_archive(root) -> dict:
    """Return the visible study archive snapshot for the archive window and tests."""
    skill = load_skill()
    data = _read_archive_data(root)
    return {
        'profile': data['profile'],
        'plan': data['plan'],
        'progress': data['progress'],
        'mistakes': data['mistakes'],
        'reports': [{'week': week, 'markdown': text} for week, text in data['reports']],
        'updatedAt': data['updatedAt'],
        'skill': {'name': skill.name, 'description': skill.description, 'markdown': skill.markdown},
    }


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + TRUNCATED


def _archive_prompt_text(data: dict) -> str:
    profile = data['profile'].strip()
    plan = data['plan'].strip()
    progress = data['progress']
    progress_text = '' if progress == _default_progress() else json.dumps(progress, ensure_ascii=False)
    mistakes = data['mistakes']
    mistake_lines = []
    for row in mistakes:
        answer = row['my_answer'] if row['my_answer'] else '（空）'
        mistake_lines.append(
            f"{row['id']} | {row['date']} | {row['topic']} | {row['question']} | 我的作答: {answer} | "
            f"正确答案: {row['correct_answer']} | 错因: {row['error_type']} | stage {row['stage']} | "
            f"下次复习 {row['next_review']}")
    reports = ', '.join(week for week, _ in data['reports'])
    return '\n'.join((
        '### profile.md',
        _clip(profile, PROMPT_PROFILE) if profile else '（尚无）',
        '### plan/plan.md',
        _clip(plan, PROMPT_PLAN) if plan else '（尚无）',
        '### progress/progress.json',
        _clip(progress_text, PROMPT_PROGRESS) if progress_text else '（尚无）',
        '### mistakes/mistakes.csv',
        _clip('\n'.join(mistake_lines), PROMPT_MISTAKES) if mistake_lines else '（尚无）',
        '### reports/（周报周次）',
        reports if reports else '（尚无）',
    ))


def build_coach_prompt(root) -> str:
    """System prompt addition for the coach: methodology skill + protocol + archive snapshot."""
    sections = []
    try:
        skill = load_skill()
        sections.append('## 学习方法论 Skill（study-coach）\n'
                        f'名称：{skill.name}\n简介：{skill.description}\n\n{skill.markdown}')
    except StudyError:
        sections.append('## 学习方法论 Skill（study-coach）\n'
                        '（学习方法论暂时不可用；请按通用学习教练原则执行。）')
    sections.append(STUDY_POLICY)
    try:
        data = _read_archive_data(root)
        sections.append('## 当前学习档案（读取自工作区文件）\n' + _archive_prompt_text(data))
    except (StudyError, OSError):
        sections.append('## 当前学习档案（读取自工作区文件）\n（无法读取学习档案）')
    return '\n\n'.join(sections)
