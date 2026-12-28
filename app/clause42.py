"""Pure prefix selection for Playout. Indices are Python characters, not bytes."""
import re

_PAIRS = dict(zip('（([【《「『“‘{', '）)]】》」』”’}'))
_END = '。！？!?；\n'
_HAN = re.compile(r'[\u3400-\u9fff]')
# Never infer a pause from a length threshold alone. Without punctuation require
# both a predicate to the left and evidence of a new clause on the right.
_PREDICATE = re.compile(r'有|看到|看见|出现|包括|位于|坐在|躺在|放在|站在|正在|看起来|已经|可以|能够|[是为]')
_RESTART = re.compile(r'(?:它们?|他们|她们)(?:正|在|看起来|还|的旁边)|'
                      r'(?:与此同时|接下来|除此之外|然后再|而且还|但是它|所以我|其中一)')
# Avoid incomplete modifiers, quantities, arithmetic, enumeration and ASCII
# names. An intact full sentence / final flush does not need these guesses.
_DANGLING = re.compile(
    r'(?:[a-zA-Z\d零〇一二三四五六七八九十百千万亿两点第加减乘除等于比和与或的在有是为到从把将正及着很更最也还又]'
    r'|[+\-*/×÷=＝%％<>]|乘以|除以|看到|看见|包括|以及|正在|一个|一种'
    r'|[零〇一二三四五六七八九十百千万亿两几多半\d][只个台张本位枚条件辆杯双头棵块颗把朵家支名匹架座幅段套种组])$')
_CONTINUE = re.compile(r'(?:[+\-*/×÷=＝%％]|加上?|减去?|乘以?|除以?|等于|分之|平方|立方)')


def _complete(left, right, minimum):
    left = left.rstrip()
    return (left[-1:] not in '，,、：:' and len(_HAN.findall(left)) >= minimum
            and not _DANGLING.search(left)
            and not _CONTINUE.match(right.lstrip()))


def take_clause(text, final=False, first=True, blocks=1):
    """Return a safe prefix length, or zero to wait for another nonempty delta.

    Keep the entire final residue, even for a number, an unclosed quote or a
    one-character answer. The caller owns turn cancellation and TTS sanitation.
    """
    if final:
        return len(text)
    stack = []
    soft = restart = 0
    minimum = (6 if blocks >= 2 else 7) if first else 16
    for i, ch in enumerate(text):
        if stack and ch == stack[-1]:
            stack.pop()
        elif ch in _PAIRS:
            stack.append(_PAIRS[ch])
        elif ch == '"':
            stack.append(ch)
        elif stack:
            continue
        elif ch in _END:
            # A bare ASCII '!' after a number may be factorial or '!='.
            if ch == '!' and i and text[i-1].isdigit():
                continue
            if ch in '!?' and re.search(r'https?://[^\s，。]*$', text[:i]):
                continue
            end = i + 1
            while end < len(text) and text[end] in _END:
                end += 1
            return end
        elif ch in '，,':
            if not soft and _complete(text[:i], text[i+1:], minimum):
                soft = i + 1
        elif (first and blocks >= 2 and i >= 7 and not restart
              and _RESTART.match(text, i) and _PREDICATE.search(text[:i])
              and _complete(text[:i], text[i:], 7)):
            restart = i
    return soft or restart
