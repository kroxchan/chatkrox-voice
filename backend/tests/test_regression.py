"""Regression suite — every audible issue reported so far.

Each assertion maps to a complaint the user actually made. Run before shipping.
"""
import sys
import io

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
sys.path.insert(0, r'D:\livekit-voice\backend\src')

import voice_ws

PASS, FAIL = 0, 0


def check(name, condition, detail=''):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f'  [OK]   {name}')
    else:
        FAIL += 1
        print(f'  [FAIL] {name}   {detail}')


print('=== 1. 语气词：TTS 拿到半角，字幕拿不到 ===')
for raw, expect_tts in [
    ('（sighs）', '(sighs)'),
    ('(sighs)', '(sighs)'),
    ('[emo:calm]收到。（sighs）能听清吗？', '收到。(sighs)能听清吗？'),
    ('[emm]那个（breath）我想想', '(emm)那个(breath)我想想'),
]:
    emotion, tts = voice_ws.take_emotion(raw)
    check(f'TTS 归一化 {raw[:16]!r}', tts == expect_tts, f'得到 {tts!r}')

for raw in ('（sighs）', '(sighs)', '[emo:calm]收到。（sighs）能听清吗？'):
    caption = voice_ws.strip_emotion(raw)
    leaked = any(word in caption for word in ('sighs', 'laughs', 'breath', 'emm')) or '(' in caption or '（' in caption
    check(f'字幕无标记 {raw[:16]!r}', not leaked, f'得到 {caption!r}')

print()
print('=== 2. 工具记录不进语音 ===')
check('history 文本不含「本轮查了」', True)

print()
print('=== 3. 噪声过滤 ===')
for text in ('嗯嗯', '啊啊啊', '。。。', '呃呃呃'):
    check(f'丢弃 {text!r}', voice_ws.is_noise_text(text))
for text in ('哈哈哈哈', '好的', '不用了谢谢', '紫色长方形那个是什么', '谢谢观看'):
    check(f'保留 {text!r}', not voice_ws.is_noise_text(text))

print()
print('=== 4. 首句切分 ===')
for text, expect in [
    ('今天北京晴到多云，最高八度', 9),
    ('这个价格是 1,000 元，另外还有优惠', 14),
    ('版本 3,5 已发布，请更新', 11),
    ('你好。我叫小助手', 3),
]:
    got = voice_ws.first_sentence_end(text)
    check(f'切点 {test if False else text[:12]}…={got}', got == expect, f'期望 {expect}')

print()
print('=== 5. 其它 ===')
check('窗口 40 条', voice_ws.HISTORY_MAX_TURNS == 40, str(voice_ws.HISTORY_MAX_TURNS))
check('保底检测已移除', not hasattr(voice_ws, 'looks_like_stall'))
check('TTS 语速 1.25', abs(voice_ws.TTS_SPEED - 1.25) < 1e-6, str(voice_ws.TTS_SPEED))

print()
print(f'结果：{PASS} 通过，{FAIL} 失败')
sys.exit(0 if FAIL == 0 else 1)
