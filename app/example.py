"""No devices or licensed audio libraries. Run with external PCM/WAV and RGB."""
import argparse
import json
from pathlib import Path
import wave
from model import MiniAV


def blocks(path, tail):
    if path.suffix.lower() == '.wav':
        with wave.open(str(path), 'rb') as src:
            if src.getparams()[:3] != (1, 2, 16000) or src.getcomptype() != 'NONE':
                raise ValueError('expected mono 16 kHz uncompressed PCM16 WAV')
            raw = src.readframes(src.getnframes())
    else:
        raw = path.read_bytes()
    if not raw or len(raw) % 2:
        raise ValueError('empty or partial PCM16 sample')
    for pos in range(0, len(raw), 32000):
        yield raw[pos:pos+32000].ljust(32000, b'\0')
    for _ in range(tail):
        yield bytes(32000)


def main():
    arg = argparse.ArgumentParser()
    arg.add_argument('audio', type=Path, help='PCM16LE mono 16 kHz .wav or .pcm')
    arg.add_argument('--rgb', type=Path, help='one 448x448 RGB888 raw image')
    arg.add_argument('--tail', type=int, default=12, choices=range(0,61))
    opts = arg.parse_args()
    image = opts.rgb.read_bytes() if opts.rgb else None
    if image is not None and len(image)!=602112:
        arg.error('expected 602112 RGB bytes')
    with MiniAV(video=image is not None) as model:
        for pcm in blocks(opts.audio,opts.tail):
            result = model.step(pcm,image)
            image = None  # For real video, supply the next aligned RGB when needed.
            print(json.dumps(result,ensure_ascii=False),flush=True)
            if result['reset_required']:
                model.reset()
            if result['end'] and not result['cancel']:
                break


if __name__ == '__main__':
    main()
