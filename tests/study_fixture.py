"""Offline fixture for the desktop smoke test's temporary student workspace."""
import sys
from datetime import datetime
from pathlib import Path
from tempfile import gettempdir

from backend.accounts import AccountStore
from backend.study import apply_study_ops
from backend.workspace import Grade, Workspace


PROFILE = """# 学习者画像

- 学习目标：提高初二数学成绩（本学期目标 90 分以上）
- 每周可用时间：5 小时（工作日每天约 40 分钟，周末 1.5 小时）
- 基线分：62 分（2026-12-14 诊断，满分 100 分）
- 知识点掌握度：一元一次方程 0.78；分配律 0.62
- 主要薄弱点：去括号时漏乘常数项；移项后没有变号
- 学习偏好：先给 1 级提示，再讲完整步骤；每天做 3 道错题重做
- 上次更新：2026-12-16
"""

PLAN = """# 2026-W51 周计划

> 本周目标：把分配律的正确率从 62% 提升到 80%，并完成 2 次错题重做。

| 日期 | 任务 | 类型 | 预计时长 | 完成标准 |
| --- | --- | --- | --- | --- |
| 2026-12-16 | 分配律专项练习 | 专项练习 | 30 分钟 | 8 道去括号题至少做对 6 道 |
| 2026-12-17 | 一元一次方程错题重做 | 错题重做 | 25 分钟 | 独立做对 3 道并写出过程 |
| 2026-12-18 | 主动回忆：去括号与移项 | 主动回忆 | 20 分钟 | 先出题后对答案，正确率 80% |
| 2026-12-20 | 周复盘与周报 | 周复盘 | 30 分钟 | 完成周报并写下周计划 |

**本周约定**：先自己尝试，卡住 2 分钟再看 1 级提示。
"""

REPORT = """# 2026-W51 学习周报

## 本周概览

- 学习周期：2026-12-14 至 2026-12-20
- 连续学习：4 天
- 完成任务：1 / 2 项，完成率 50%
- 练习正确率：78%（16 / 20 题）

## 本周亮点

你坚持完成了分配律专项练习，去括号的正确率从 62% 提升到 80%，先自己想再求助的习惯正在形成。

## 薄弱点

- 分配律：去括号时漏乘常数项，例如 $2(x - 3) = 2x - 6$，不能写成 $2x - 3$。
- 一元一次方程：移项后没有变号，导致结果偏差。

## 错题回顾

| 题号 | 知识点 | 错因 | 下次复习 |
| --- | --- | --- | --- |
| 001 | 分配律 | 计算失误 | 2026-12-20 |
| 002 | 一元一次方程 | 概念理解 | 2026-12-19 |

## 下周建议

1. 每天完成 3 道去括号练习，先画连线再展开，做完代回原式检查。
2. 用「先提示、后讲解」的方式重做 001、002 两道错题，并把错因写成一句话。
3. 下周挑战：把 $2(x - 3) > 4$ 这类不等式的正确率提升到 90%。
"""

STUDY_OPS = [
    {'op': 'profile', 'markdown': PROFILE},
    {'op': 'plan', 'markdown': PLAN},
    {
        'op': 'progress',
        'week': '2026-W51',
        'streak': 4,
        'tasks': [
            {'date': '2026-12-16', 'topic': '分配律专项练习', 'status': 'done', 'score': 80},
            {'date': '2026-12-17', 'topic': '一元一次方程错题重做', 'status': 'doing'},
        ],
        'mastery': {'分配律': 0.62, '一元一次方程': 0.78},
    },
    {
        'op': 'mistake',
        'entry': {
            'id': '001',
            'date': '2026-12-16',
            'topic': '分配律',
            'question': '解不等式：2(x − 3) > 4，并把解集在数轴上表示出来。',
            'my_answer': '2x − 3 > 4，所以 x > 3.5',
            'correct_answer': 'x > 5',
            'error_type': '计算失误',
            'stage': 2,
            'next_review': '2026-12-20',
        },
    },
    {
        'op': 'mistake',
        'entry': {
            'id': '002',
            'date': '2026-12-15',
            'topic': '一元一次方程',
            'question': '解方程：3(x + 2) = 18。',
            'my_answer': '3x + 2 = 18，所以 x = 16/3',
            'correct_answer': 'x = 4',
            'error_type': '概念理解',
            'stage': 1,
            'next_review': '2026-12-19',
        },
    },
    {'op': 'report', 'week': '2026-W51', 'markdown': REPORT},
]


if __name__ == '__main__':
    folder = Path(sys.argv[1]).resolve()
    if folder.parent != Path(gettempdir()).resolve() or not folder.name.startswith('FinEdu-login-'):
        raise ValueError('Expected a temporary test folder')
    root = folder / 'FinEduApp'
    accounts = AccountStore(root / 'account.sqlite3')
    accounts.ensure()
    store = Workspace(root, accounts.get('student')['salt'])
    for n, score in enumerate([62, 74, 81, 70, 86, 89, 83, 92], 1):
        mistakes = ['第 2 题：展开 2(x − 3) 时漏乘了常数 3，正确结果为 2x − 6。'] if n == 4 else ['第 1 题：移项后常数项没有变号。']
        grade = Grade(score=score, topics=['一元一次方程', '分配律'], mistakes=mistakes)
        store.append(f'demo-{n}', grade, '先展开括号，再移项合并同类项。')
    store.publish(5, '你的分配律运用有进步，成绩从 **62 分升到 86 分**。第 4 次出现回落，主要是展开括号时漏乘了常数项。\n\n'
                     '**下一步**\n\n每天做 3 道带括号的方程，先画出括号外因数与每一项的连线，再展开。解完代回原式检查。')
    now = datetime.now().astimezone().isoformat(timespec='milliseconds')
    store.insert_memory({
        'id': 'mem_fixture01',
        'kind': 'weakness',
        'content': '在「分配律」相关题目上存在薄弱点，需要针对练习。',
        'subject': '分配律',
        'tags': ['错题'],
        'evidence': '作业点评第 4 轮（70 分）：第 2 题：展开 2(x − 3) 时漏乘了常数 3，正确结果为 2x − 6。',
        'source': '作业点评',
        'createdAt': now,
        'updatedAt': now,
    })
    store.insert_memory({
        'id': 'mem_fixture02',
        'kind': 'preference',
        'content': '先给提示，再给完整步骤。',
        'subject': '学习方法',
        'tags': ['习惯'],
        'evidence': '用户原话',
        'source': '模型记忆',
        'createdAt': now,
        'updatedAt': now,
    })
    applied = apply_study_ops(root, STUDY_OPS)
    if applied != ['profile', 'plan', 'progress', 'mistake', 'mistake', 'report']:
        raise RuntimeError(f'study fixture archive was not fully written: {applied!r}')
