"""Offline fixture for the desktop smoke test's temporary student workspace."""
import sys
from pathlib import Path
from tempfile import gettempdir

from backend.accounts import AccountStore
from backend.workspace import Grade, Workspace


if __name__ == '__main__':
    folder = Path(sys.argv[1]).resolve()
    if folder.parent != Path(gettempdir()).resolve() or not folder.name.startswith('FinEdu-login-'):
        raise ValueError('Expected a temporary test folder')
    root = folder / 'FinEduApp'
    store = Workspace(root, AccountStore(root / 'account.json').ensure()['student']['salt'])
    for n, score in enumerate([62, 74, 81, 70, 86, 89, 83, 92], 1):
        mistakes = ['第 2 题：展开 2(x − 3) 时漏乘了常数 3，正确结果为 2x − 6。'] if n == 4 else ['第 1 题：移项后常数项没有变号。']
        grade = Grade(score=score, topics=['一元一次方程', '分配律'], mistakes=mistakes)
        store.append(f'demo-{n}', grade, '先展开括号，再移项合并同类项。')
    store.publish(5, '你的分配律运用有进步，成绩从 **62 分升到 86 分**。第 4 次出现回落，主要是展开括号时漏乘了常数项。\n\n'
                     '**下一步**\n\n每天做 3 道带括号的方程，先画出括号外因数与每一项的连线，再展开。解完代回原式检查。')
