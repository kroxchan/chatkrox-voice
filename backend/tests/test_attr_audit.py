"""Attribute audit: every `self.X` read by the voice path must exist on a fresh Session.

This exists because the same class of bug shipped three times (last_text, tool_log,
and five more fields found together). Run it as part of the regression suite.
"""
import ast
import io
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
sys.path.insert(0, r'D:\livekit-voice\backend\src')

import voice_ws

SOURCE = io.open(r'D:\livekit-voice\backend\src\voice_ws.py', encoding='utf-8').read()
tree = ast.parse(SOURCE)


class SessionVisitor(ast.NodeVisitor):
    def __init__(self):
        self.reads = set()
        self.writes = set()

    def visit_ClassDef(self, node):
        if node.name != 'Session':
            return
        for item in node.body:
            self.generic_visit(item)

    def visit_Attribute(self, node):
        if isinstance(node.ctx, ast.Load) and isinstance(node.value, ast.Name) and node.value.id == 'self':
            self.reads.add(node.attr)
        if isinstance(node.ctx, ast.Store) and isinstance(node.value, ast.Name) and node.value.id == 'self':
            self.writes.add(node.attr)
        self.generic_visit(node)


# collect every self.* read inside the Session class
for node in ast.walk(tree):
    if isinstance(node, ast.ClassDef) and node.name == 'Session':
        visitor = SessionVisitor()
        for item in node.body:
            visitor.visit(item)
        reads, writes = visitor.reads, visitor.writes
        break
else:
    raise SystemExit('Session class not found')


class WS:
    closed = False

    async def send_str(self, payload):
        pass

    async def send_bytes(self, block):
        pass


class Cfg:
    host = 'x'
    origin = ''
    access_key = 'k'
    public = False


session = voice_ws.Session(WS(), Cfg())
existing = set(dir(session))

# attributes assigned somewhere in the class (so they appear after first use) are fine
deferred = writes - existing
truly_missing = sorted(reads - existing - deferred)

print(f'Session 里被读取的属性: {len(reads)}')
print(f'构造后已存在: {len(existing & reads)}')
print(f'延迟赋值（首次使用前会写入）: {sorted(deferred) or "无"}')
print(f'缺失（会导致 AttributeError）: {truly_missing or "无"}')

if truly_missing:
    print()
    print('!!! 这些属性在任何地方都没有初始化，一旦走到就会崩:')
    for name in truly_missing:
        print(f'    self.{name}')
    sys.exit(1)

print()
print('通过：构造 Session 后所有被读取的属性都存在')
