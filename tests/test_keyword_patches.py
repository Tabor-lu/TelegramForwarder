"""离线校验脚本：只依赖标准库，用假的 telethon/ai/models 模块把 utils.common 导进来。
用法: python3 tests/test_keyword_patches.py
"""
import sys
import types
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def stub(name, **attrs):
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    sys.modules[name] = mod
    return mod


class _Enum:
    WHITELIST = 'whitelist'
    BLACKLIST = 'blacklist'


stub('telethon')
stub('telethon.tl')
stub('telethon.tl.types', ChannelParticipantsAdmins=object)
stub('ai', get_ai_provider=lambda *a, **k: None)
stub('models')
stub('models.models', Chat=object, ForwardRule=object)
stub('utils.auto_delete',
     respond_and_delete=lambda *a, **k: None,
     reply_and_delete=lambda *a, **k: None,
     async_delete_user_message=lambda *a, **k: None)

import utils.common as C  # noqa: E402

FAILS = []


def check(label, got, want):
    ok = got == want
    print(f"{'PASS' if ok else 'FAIL'} | {label}\n      got={got!r}\n      want={want!r}" if not ok
          else f"PASS | {label} -> {got!r}")
    if not ok:
        FAILS.append(label)


print('=== 1. split_keyword_args: 引号 / 反斜杠 / 换行 ===')
check('用户原来的写法（带引号）应还原成正则本体',
      C.split_keyword_args('"(?is)9.*[0-9]"'), ['(?is)9.*[0-9]'])
check('中文引号也要还原', C.split_keyword_args('“(?i)abc”'), ['(?i)abc'])
check('反斜杠不能被吃掉', C.split_keyword_args(r'\d{3}.*[中文]'), [r'\d{3}.*[中文]'])
check('漏写收尾引号也能救回来', C.split_keyword_args('"(?i)abc'), ['(?i)abc'])
check('换行输入：每行一条', C.split_keyword_args('(?i)a b\n(?s)c d\n"e f"'), ['(?i)a b', '(?s)c d', 'e f'])
check('多个正则空格分隔', C.split_keyword_args('(?i)foo (?i)bar'), ['(?i)foo', '(?i)bar'])
check('普通关键字带空格', C.split_keyword_args('abc "key word 2" \'key word 3\''), ['abc', 'key word 2', 'key word 3'])

print('\n=== 2. pop_scope_flag ===')
check('-b', C.pop_scope_flag('-b (?i)abc'), ('blacklist', '(?i)abc'))
check('-w', C.pop_scope_flag('-w foo bar'), ('whitelist', 'foo bar'))
check('-a', C.pop_scope_flag('-a'), ('all', ''))
check('无标记', C.pop_scope_flag('(?i)abc'), (None, '(?i)abc'))
check('负向断言不能被当成标记', C.pop_scope_flag('(?!abc)foo'), (None, '(?!abc)foo'))

print('\n=== 3. 正则校验（原案例） ===')
ok, err, hint = C.check_regex_pattern('"(?is)9.*[0-9]"')
check('带引号必须报错而不是静默失效', (ok, 'global flags' in err, '引号' in hint), (False, True, True))
ok, err, hint = C.check_regex_pattern(r'(?<name>\w)')
check('JS 命名分组给出 Python 写法提示', (ok, 'P<name>' in hint), (False, True))
ok, err, hint = C.check_regex_pattern(r'\p{Han}+')
check('\\p{Han} 给出提示', (ok, 'regex' in hint or 'Han' in hint), (False, True))
ok, err, hint = C.check_regex_pattern('(?is)9.*[0-9]')
check('去掉引号后合法', (ok, err), (True, ''))

print('\n=== 4. 过滤语义（黑名单 / 白名单 / 先白后黑 + 混合列表） ===')


class KW:
    def __init__(self, k, is_regex=False, is_blacklist=False):
        self.keyword, self.is_regex, self.is_blacklist = k, is_regex, is_blacklist
        self.enable_rule = True

    def __repr__(self):
        return f'<{self.keyword}/{"黑" if self.is_blacklist else "白"}/{"re" if self.is_regex else "kw"}>'


class Rule:
    def __init__(self, mode, kws, fwd=C.ForwardMode.BLACKLIST):
        self.keywords = kws
        self.forward_mode = fwd
        self.enable_reverse_blacklist = False
        self.enable_reverse_whitelist = False
        self.is_filter_user_info = False


import asyncio  # noqa: E402


def run(rule, text):
    return asyncio.run(C.check_keywords(rule, text))


class FM:
    WHITELIST = C.ForwardMode.WHITELIST
    BLACKLIST = C.ForwardMode.BLACKLIST
    WT_B = C.ForwardMode.WHITELIST_THEN_BLACKLIST
    BT_W = C.ForwardMode.BLACKLIST_THEN_WHITELIST


BAD = '50灰度9.45破改版'
GOOD = '今日经济要闻速递'

check('黑名单 + 正则命中 -> 拦截', run(Rule(None, [KW('(?is)9.*[0-9]', True, True)], C.ForwardMode.BLACKLIST), BAD), False)
check('黑名单 + 正则未命中 -> 放行', run(Rule(None, [KW('(?is)9.*[0-9]', True, True)], C.ForwardMode.BLACKLIST), GOOD), True)
check('先白后黑: 白名单命中且黑名单未命中 -> 放行',
      run(Rule(None, [KW('要闻'), KW('(?is)9.*[0-9]', True, True)], C.ForwardMode.WHITELIST_THEN_BLACKLIST), GOOD), True)
check('先白后黑: 白命中+黑命中 -> 拦截',
      run(Rule(None, [KW('灰度'), KW('(?is)9.*[0-9]', True, True)], C.ForwardMode.WHITELIST_THEN_BLACKLIST), BAD), False)
check('先白后黑: 白未命中 -> 拦截',
      run(Rule(None, [KW('要闻'), KW('(?is)9.*[0-9]', True, True)], C.ForwardMode.WHITELIST_THEN_BLACKLIST), BAD), False)
check('坏正则不会让整条规则崩掉（黑名单里混入非法正则 -> 其他关键字仍生效）',
      run(Rule(None, [KW('(?is)9.*[0-9]"', True, True), KW('灰度', False, True)], C.ForwardMode.BLACKLIST), BAD), False)

print('\n=== 5. 序号稳定性（合并列表排序） ===')
format_keyword_item = C.format_keyword_item

check('合并列表标注黑/白', format_keyword_item(1, KW('(?i)a', True, True), True), '1. (?i)a (正则) [黑]')
check('单列表不标注', format_keyword_item(1, KW('a', False, True), False), '1. a')

print()
if FAILS:
    print(f'❌ {len(FAILS)} 个用例失败: {FAILS}')
    sys.exit(1)
print('✅ 全部用例通过')
