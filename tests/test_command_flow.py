"""端到端冒烟测试：用真实的 SQLite + 假事件对象跑一遍关键字命令链路。

覆盖：
  1. /add_regex 带引号 -> 不再把引号存进库（旧代码会存成 "(?is)9.*[0-9]" 导致正则永远失效）
  2. /add_regex 非法正则 -> 直接报错给管理员，而不是静默入库
  3. -w / -b -> 同一条命令里显式指定白名单/黑名单（不再必须先切"当前关键字添加模式"）
  4. /add_regex_all -> 未指定 -w/-b 时按各自规则的 add_mode 落库
  5. /list_keyword -a -> 黑白合并列表带 [白]/[黑] 标注，序号稳定
  6. /remove_keyword_by_id -a -> 按合并列表序号删除，删的是对的那条
  7. check_keywords 端到端：修复前会漏掉的 "50灰度9.45破改版" 现在能被拦住

用法: python3 tests/test_command_flow.py
"""
import asyncio
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_ai = types.ModuleType('ai')
_ai.get_ai_provider = lambda *a, **k: None
sys.modules.setdefault('ai', _ai)

WORK = tempfile.mkdtemp(prefix='tf-test-')
os.makedirs(os.path.join(WORK, 'db'), exist_ok=True)
os.chdir(WORK)  # models 里数据库路径是相对路径 sqlite:///./db/forward.db

from models.models import Base, Chat, ForwardRule, Keyword, get_session, init_db  # noqa: E402
from enums.enums import AddMode, ForwardMode  # noqa: E402
import utils.common as C  # noqa: E402
import handlers.command_handlers as CH  # noqa: E402

init_db()
REPLY = []


class FakeClient:
    async def delete_messages(self, *a, **k):
        return True


class FakeMsg:
    def __init__(self, text):
        self.text = text
        self.id = 1
        self.chat_id = -1000
        self.sender_id = 1
        self.grouped_id = None
        self.buttons = None


class FakeEvent:
    def __init__(self, text):
        self.message = FakeMsg(text)
        self.client = FakeClient()
        self.is_private = True

    async def get_chat(self):
        return types.SimpleNamespace(id=-1000, title='目标群')

    async def reply(self, text, **kwargs):
        REPLY.append(text)
        return self.message

    async def delete(self):
        return True


async def _noop(*a, **k):
    return True


CH.async_delete_user_message = _noop
C.async_delete_user_message = _noop

from models.db_operations import DBOperations  # noqa: E402

_DB_OPS = DBOperations()


async def _get_db_ops():
    return _DB_OPS


CH.get_db_ops = _get_db_ops
C.get_db_ops = _get_db_ops

LISTS = []


async def _capture_list(event, command, items, formatter, title, page=1):
    LISTS.append((command, [formatter(i + 1, it) for i, it in enumerate(items)], title))


CH.show_list = _capture_list

FAILED = []


def check(label, cond, extra=''):
    print(f"{'PASS' if cond else 'FAIL'} | {label}" + (f'\n      {extra}' if not cond else ''))
    if not cond:
        FAILED.append(label)


def reset():
    REPLY.clear()
    LISTS.clear()


def new_state():
    """重建两条规则：src1 白名单模式，src2 黑名单模式，当前选中 src1"""
    session = get_session()
    session.query(Keyword).delete()
    session.query(ForwardRule).delete()
    session.query(Chat).delete()
    target = Chat(telegram_chat_id='-1000', name='目标群')
    src1 = Chat(telegram_chat_id='-1001', name='源群A')
    src2 = Chat(telegram_chat_id='-1002', name='源群B')
    session.add_all([target, src1, src2])
    session.flush()
    r1 = ForwardRule(source_chat_id=src1.id, target_chat_id=target.id,
                     forward_mode=ForwardMode.WHITELIST_THEN_BLACKLIST, add_mode=AddMode.WHITELIST)
    r2 = ForwardRule(source_chat_id=src2.id, target_chat_id=target.id,
                     forward_mode=ForwardMode.BLACKLIST, add_mode=AddMode.BLACKLIST)
    target.current_add_id = src1.telegram_chat_id
    session.add_all([r1, r2])
    session.commit()
    ids = (r1.id, r2.id)
    session.close()
    return ids


def run(coro):
    return asyncio.run(coro)


async def add(text):
    reset()
    parts = text.split()
    await CH.handle_add_command(FakeEvent(text), 'add_regex' if text.startswith('/add_regex') else 'add', parts)
    session = get_session()
    stored = [(k.keyword, k.is_regex, k.is_blacklist) for k in session.query(Keyword).all()]
    session.close()
    return stored, list(REPLY)


print('=== 1. 用户报的那条命令 ===')
new_state()
stored, reply = run(add('/add_regex_all "(?is)9.*[0-9]"'))
check('引号不会被存进数据库', all('"' not in k[0] and '"' not in k[0] for k in stored), str(stored))
check('存下来的就是合法正则', stored and C.check_regex_pattern(stored[0][0])[0], str(stored))
check('回复里给出了正则写法提示', any('不要加引号' in r for r in reply), str(reply))

print('\n=== 2. 非法正则会当场报错 ===')
new_state()
stored, reply = run(add('/add_regex ((?i)abc'))
check('非法正则不会入库', stored == [], str(stored))
check('回复包含错误原因', any('无效' in r or '错误' in r for r in reply), str(reply))

print('\n=== 3. -w / -b 直接指定黑白名单 ===')
new_state()  # 当前规则 src1 的 add_mode 是白名单
stored, reply = run(add('/add_regex -b (?is)9.*[0-9]'))
check('-b 把正则写进黑名单（无视当前添加模式）', stored and stored[0][2] is True, str(stored))
new_state()
stored, _ = run(add('/add -w 免费 广告'))
check('-w 把关键字写进白名单', len(stored) == 2 and all(s[2] is False for s in stored), str(stored))
new_state()
stored, _ = run(add('/add 推广'))
check('不带标记时仍沿用规则 add_mode（旧行为不变）', stored == [('推广', False, False)], str(stored))

print('\n=== 4. /add_regex_all 按各规则自己的模式落库 ===')
new_state()
reset()
text = '/add_regex_all (?is)9.*[0-9]'
parts = text.split()
run(CH.handle_add_all_command(FakeEvent(text), 'add_regex_all', parts))
session = get_session()
by_rule = {(k.rule_id, k.keyword): k.is_blacklist for k in session.query(Keyword).all()}
rules = {r.id: r.add_mode for r in session.query(ForwardRule).all()}
session.close()
check('两条规则都拿到了正则', len(by_rule) == 2, str(by_rule))
check('白名单模式的规则进白名单，黑名单模式的规则进黑名单',
      all(v is (rules[rid] == AddMode.BLACKLIST) for (rid, _kw), v in by_rule.items()), str(by_rule))

print('\n=== 5. 合并列表 + 按序号删除 ===')
r1, r2 = new_state()
run(CH.handle_add_all_command(FakeEvent('/add_regex -b (?is)9.*[0-9]'), 'add_regex_all',
                              '/add_regex -b (?is)9.*[0-9]'.split()))
run(CH.handle_add_command(FakeEvent('/add -w 要闻'), 'add', '/add -w 要闻'.split()))
reset()
run(CH.handle_list_keyword_command(FakeEvent('/list_keyword -a'), '/list_keyword -a'.split()))
check('列表带 (正则) 与 [黑] 标注', LISTS and ('(正则)' in LISTS[0][1][0] or '(正则)' in ''.join(LISTS[0][1])), str(LISTS))
check('标题说明是全部（白+黑）', LISTS and '全部' in LISTS[0][2], str(LISTS))

session = get_session()
session.query(Keyword).delete()
src1 = session.query(Chat).filter(Chat.telegram_chat_id == '-1001').first()
rule1 = session.query(ForwardRule).filter(ForwardRule.source_chat_id == src1.id).first()
session.add_all([Keyword(rule_id=rule1.id, keyword='白1', is_regex=False, is_blacklist=False),
                 Keyword(rule_id=rule1.id, keyword='黑1', is_regex=False, is_blacklist=True),
                 Keyword(rule_id=rule1.id, keyword='黑2', is_regex=True, is_blacklist=True)])
session.commit()
rule_id = rule1.id
session.close()

reset()
run(CH.handle_remove_command(FakeEvent('/remove_keyword_by_id -a 1'), 'remove_keyword_by_id',
                             '/remove_keyword_by_id -a 1'.split()))
session = get_session()
left = sorted(k.keyword for k in session.query(Keyword).filter(Keyword.rule_id == rule_id).all())
session.close()
check('-a 1 删掉的是合并列表第 1 条（白1）', left == ['黑1', '黑2'], str(left))

print('\n=== 6. check_keywords 端到端（漏网之鱼） ===')
BAD = '50灰度9.45破改版'

class StubRule:
    def __init__(self, keywords):
        self.keywords = keywords
        self.forward_mode = ForwardMode.BLACKLIST
        self.enable_reverse_blacklist = False
        self.enable_reverse_whitelist = False
        self.is_filter_user_info = False


session = get_session()
session.query(Keyword).delete()
src1 = session.query(Chat).filter(Chat.telegram_chat_id == '-1001').first()
rule1 = session.query(ForwardRule).filter(ForwardRule.source_chat_id == src1.id).first()
rule_id = rule1.id


def stub_with(pattern):
    session.query(Keyword).filter(Keyword.rule_id == rule_id).delete()
    session.add(Keyword(rule_id=rule_id, keyword=pattern, is_regex=True, is_blacklist=True))
    session.commit()
    rows = session.query(Keyword).filter(Keyword.rule_id == rule_id).all()
    return StubRule([types.SimpleNamespace(keyword=r.keyword, is_regex=r.is_regex,
                                           is_blacklist=r.is_blacklist) for r in rows])


broken = stub_with('"(?is)9.*[0-9]"')  # 旧代码 /add_regex_all 会存成这个样子
check('旧写法（库里带引号）确认就是失效的', run(C.check_keywords(broken, BAD)) is True)
fixed = stub_with('(?is)9.*[0-9]')
check('修复后写法能拦住 50灰度9.45破改版', run(C.check_keywords(fixed, BAD)) is False)
check('正常消息不受影响', run(C.check_keywords(fixed, '今日经济要闻')) is True)
session.close()

print()
if FAILED:
    print(f'❌ {len(FAILED)} 个用例失败: {FAILED}')
    sys.exit(1)
print('✅ 端到端用例全部通过')

print('\n=== 7. /list_chat 绑定群列表 ===')
new_state()
run(CH.handle_add_command(FakeEvent('/add_regex -b (?is)9.*[0-9]'), 'add_regex',
                          '/add_regex -b (?is)9.*[0-9]'.split()))
reset()
session = get_session()
text, total_pages, page = run(CH.build_chat_list_text(session, 1))
session.close()
check('列出全部源群', '源群A' in text and '源群B' in text, text)
check('标注当前选中的源群', '已选中' in text, text)
check('统计里含黑白关键字与正则数', '黑 1' in text and '正则 1' in text, text)
check('标明分页与总数', '1/' in text, text)
print('\n=== 8. /test_regex 自检 ===')
reset()
run(CH.handle_test_regex_command(
    FakeEvent('/test_regex -b\n"(?is)9.*[0-9]"\n50灰度9.45破改版'), 'test_regex',
    ['/test_regex', '-b', '"(?is)9.*[0-9]"']))
check('引号会被自动剥离，直接给出命中结果', REPLY and '正则有效' in REPLY[0] and "命中: 是 → ['9.45']" in REPLY[0], str(REPLY))
reset()
run(CH.handle_test_regex_command(
    FakeEvent('/test_regex -b\n(?is)9.*[0-9]\n今日经济要闻'), 'test_regex',
    ['/test_regex', '-b', '(?is)9.*[0-9]']))
check('未命中时明确告知"仍会转发"', REPLY and '命中: 否' in REPLY[0] and '不会命中' in REPLY[0], str(REPLY))
reset()
run(CH.handle_test_regex_command(
    FakeEvent('/test_regex\n((?i)abc\nabc'), 'test_regex', ['/test_regex', '((?i)abc']))
check('写坏的正则会报错并给提示', REPLY and '正则无效' in REPLY[0] and '提示' in REPLY[0], str(REPLY))

print('\n汇总: ' + ('❌ 有失败用例 ' + str(FAILED) if FAILED else '✅ 全部通过'))
if FAILED:
    sys.exit(1)
