"""Exercise licensed HCI and TTS locally, without V4L2, ALSA or audio files."""
import os
from pathlib import Path
import numpy as np
from array_input import ArrayOnline
from voice import Voice
from resilient27 import voice_class
from speech_chunks import speech_chunks
from audio32 import streaming_listener
from capture import Listener

os.chdir(Path(__file__).resolve().parent.parent/'hci')
blocks=[]
def emit(*fields,pcm=b''):
    if fields[0]=='BLOCK':
        blocks.append(len(pcm))
listener=Listener(emit)
listener.origin=0
dsp=ArrayOnline()
try:
    for i in range(100):
        listener.step(i,np.zeros((480,10)),dsp)
    if blocks!=[32000]:
        raise RuntimeError('HCI output length mismatch')
finally:
    dsp.close()
voice=voice_class(Voice,speech_chunks)()
samples=[]
try:
    voice.render_text('语音合成测试。',lambda p:samples.append(len(p)) is None,lambda:False)
    if not sum(samples):
        raise RuntimeError('no audio')
finally:
    voice.close()
print('Audio SDK check passed. No hardware capture or playback.')
