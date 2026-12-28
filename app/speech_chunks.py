"""Prepare the spoken copy only. Preserve original text for display and recall."""
import re


def speech_chunks(text):
    # V1.1.0 on this board exits with rc 139 on e.g. 😊 or （猫）.
    text = re.sub(r'[\U0001f000-\U0001faff\u200d\ufe0e\ufe0f]', '', text)
    text = re.sub(r'[（）()\[\]【】{}<>《》]', '，', text)
    text = re.sub(r'[^一-鿿a-zA-Z0-9，。！？、：；,.!?%+＝=\- \s]', ' ', text)
    text = re.sub(r'，+(?=[，。！？、：；,.!?])', '', ' '.join(text.split()))
    text = text.strip(' ，')
    if not any(c.isalnum() for c in text):
        yield '请再说一遍。'
        return
    # V1 has a 15 s PCM limit per request. Prefer whole sentences, then clauses.
    while len(text) > 44:
        end = max(text.rfind(c, 8, 44) for c in '。！？!?；') + 1
        if not end:
            end = max(text.rfind(c, 8, 44) for c in '，、：, ') + 1 or 44
        part, text = text[:end].strip(), text[end:].lstrip()
        if any(c.isalnum() for c in part):
            yield part
    if any(c.isalnum() for c in text):
        yield text
