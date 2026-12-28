"""Privacy boundary: persist only allowlisted counters. Debug text stays in RAM."""
from collections import deque
import json
import os
from pathlib import Path
import re
import socket
import sys
import threading
import time
import traceback

ROOT = Path(os.environ.get('OMNI_RUNTIME','/dev/shm/omni-c27'))
SOCK = str(ROOT/'text.sock')
PATTERNS = [
    r'(?:COLLECTED \d+ seconds [0-9.]+|BARGE \d+ frame \d+ output_frames \d+)',
    r'C17 intent \d+ (?:visual|follow|recall|stop|ask|ignore|math) asr_ms \d+',
    r'C17 (?:drop|skipped) \d+ (?:ValueError |VisionUnavailable )?[a-z_]{1,23}',
    r'C27 (?:clarify|retry|late|camera_missing|gap|expired|voice_failed) \d+',
    r'V1_RESET (?:exit|pipe|timeout|sdk|protocol|startup) [01]',
    r'V1 PCM \d+ blocks \d+ first_ms [0-9.]+ drain_ms [0-9.]+',
    r'TURN \d+ endpoint_to_pcm_s (?:[0-9.]+|opening) cut (?:True|False)',
    r'TAIL \d+ last_voice_to_write_ms [0-9]+',
    r'PLAYBACK \d+ frames \d+ gaps \[\] first_s [0-9.]+ stop_ms (?:None|[0-9.]+)',
    r'AV_FRAME \d+ skew_us -?\d+ age_us \d+',
    r'(?:CLOSED|THERMAL_STOP|SERVING|VERIFYING|LOADED|STOPPING|WARMING|CANCELLED|MATRIX|SOAK|PASS C27|CHECKING)',
    r'FAULT [a-zA-Z_]{1,40} [a-zA-Z_]{1,38}',
    r'BASE [0-9a-f]{12,64}',
    r'CASE [A-Za-z0-9_-]{1,36} [A-Za-z0-9_-]{1,28}(?: (?:visual|follow|recall|stop|ask|ignore|math|error)){3} [0-9.]+',
    r'CYCLE \d+ turns \d+ seconds [0-9.]+ rss_kib \d+ peak_mc \d+',
    r'PROFILE (?:baseline|balanced)',
    r'AIBF_REQUEST (?:30|60) (?:0|45|90|135|180|225|270|315)',
    r'RECOVERY (?:ok|failed)',
    r'UNITS (?:add|timer|cats|interrupt|ack|story) [0-9]+',
    r'TRIAL (?:mini|sage) (?:add|first|next|recall) (?:pass|review) [LSD]{1,64}(?: [0-9]+){5}',
    r'PAIR (?:mini|sage) (?:add|timer|cats|dog|blank|interrupt|ack|story) (?:pass|review|local|delegate|decline) [LSD]{1,64} [0-9]+ [0-9]+ [0-9]+ [0-9]+',
    r'NATIVE (?:discontinuity|reset|no_frame|backlog)',
    r'NATIVE unit [0-9]{1,10} (?:listen|speak|delegate) [0-9]{1,5} (?:none|image|missing) [01] [01]',
    r'NATIVE event [0-9]{1,10} (?:queued|reset|partial|preempt|slide|retry|old_tail|advance|underrun)',
    r'NATIVE event [0-9]{1,10} frame_(?:expired|empty|gap|late|future|before|recovered)',
    r'NATIVE window (?:unit|turn) [0-9]+ [0-9]+ [0-9]+ [01] [0-9]+',
    r'TTS45 (?:first_pcm_ms|limit) [0-9]+',
    r'NATIVE internal_rope 4096 16384',
    r'NATIVE reset_ms [0-9]+',
    r'NATIVE (?:step|extra) [0-9]+ (?:listen|speak|delegate) kv [0-9]+ ms [0-9]+',
    r'NATIVE pcm [0-9]+ unit_to_write_ms -?[0-9]+ cut (?:True|False)',
]
ACCEPT = re.compile('|'.join('(?:'+p+')' for p in PATTERNS),re.ASCII)
PHASE = {'SERVING','VERIFYING','WARMING','SOAK','MATRIX','CHECKING','STOPPING','LOADED'}
TRACE = {'V1_RESET','PAIR','TRIAL','NATIVE','UNITS','TURN','PLAYBACK','CASE','CYCLE','C27','TAIL','FAULT','THERMAL_STOP','PASS','RECOVERY','PROFILE','AIBF_REQUEST','CLOSED','CANCELLED','BASE'}


def fault_site(exc):
    """Classify known playback checks without exposing the message or stderr."""
    frames = traceback.extract_tb(exc.__traceback__)
    site = frames[-1].name if frames else 'unknown'
    if site == 'check' and len(frames) >= 2 and Path(frames[-2].filename).name == 'playback.py':
        reason = str(exc)
        if reason == 'aplay error':
            return 'aplay_exit'
        if reason == 'invalid chunk':
            return 'invalid_chunk'
        if reason.startswith('ALSA warning '):
            if re.search(r'\b(?:underrun|xrun)\b',reason,re.I):
                return 'alsa_underrun'
            return 'alsa_warning'
    return site


def write(name,text):
    temp = ROOT/(name+'.new')
    temp.write_text(text+'\n')
    temp.replace(ROOT/name)


NATIVE_LIVE={'mini','sage','miniav','sageav'}


class NativeStats:
    """One bounded record per microphone epoch. All fields are counts or fixed labels."""
    def __init__(self):
        self.turns={}
        self.played=self.cuts=0

    def record(self,key):
        if key not in self.turns:
            if len(self.turns)>=64:
                self.turns.pop(next(iter(self.turns)))
            self.turns[key]=dict(end=0,listen=0,speak=0,chars=0,images=0,miss=0,
                                 queued=0,played=0,cut=0,cancel=0,stale=0,
                                 reset=0,partial=0,empty=0,preempt=0,slide=0,retry=0,old_tail=0,
                                 advance=0,underrun=0,frame_expired=0,frame_empty=0,
                                 frame_gap=0,frame_late=0,frame_future=0,frame_before=0,frame_recovered=0)
        return self.turns[key]

    def update(self,fields):
        if fields[0] in ('BARGE','COLLECTED'):
            row=self.record(int(fields[1]))
            if fields[0]=='COLLECTED':
                row['end']=1
        elif fields[0]=='PLAYBACK' and fields[3]=='0':
            self.record(int(fields[1]))['empty']+=1
        elif fields[0]=='NATIVE' and fields[1] in ('unit','event','pcm'):
            epoch=int(fields[2])
            if not epoch:
                return False
            row=self.record(epoch)
            if fields[1]=='unit':
                _,_,_,action,chars,frame,accepted,cancel=fields
                if action in ('listen','speak'):
                    row[action]+=1
                row['chars']+=int(chars) if accepted=='1' else 0
                row['images']+=int(frame=='image')
                row['miss']+=int(frame=='missing')
                row['cancel']+=int(cancel)
                row['stale']+=int(accepted=='0')
            elif fields[1]=='pcm':
                if not row['played']:
                    self.played+=1
                row['played']+=1
                if fields[-1]=='True' and not row['cut']:
                    row['cut']=1
                    self.cuts+=1
            else:
                row[fields[3]]+=1
        else:
            return False
        return True

    def report(self):
        return '\n'.join('NATIVE_EPOCH '+str(epoch)+' '+
                         ' '.join(k+'='+str(v) for k,v in row.items())
                         for epoch,row in self.turns.items())


def collect(lines,mode):
    native=NativeStats() if mode in NATIVE_LIVE else None
    history = deque(maxlen=10)
    begin = time.monotonic()
    count = answered = ignored = cut = 0
    health = 'waiting'
    last = 0
    for raw in lines:
        row = raw.strip()
        stamp = int(time.monotonic()-begin)
        if re.fullmatch(r'HEALTH [0-9]+ [0-9]+ [0-9]+',row):
            health = row.split(' ',1)[1]
        elif ACCEPT.fullmatch(row):
            if row in PHASE:
                write('phase',row)
            fields = row.split()
            if native and native.update(fields):
                answered,cut=native.played,native.cuts
                write('native_counts',native.report())
            if row.startswith(('NATIVE unit ','NATIVE event ')):
                continue
            if fields[0]=='COLLECTED':
                count += 1
            if row.startswith('C17 intent ') and fields[3]=='ignore':
                ignored += 1
            if row.startswith('TURN '):
                if row.endswith('True'):
                    cut += 1
                else:
                    answered += 1
            history.append('+'+str(stamp)+'s '+row)
            if fields[0] in TRACE and (mode not in ('live','debug','mini','sage','miniav','sageav') or fields[0] in {'FAULT','CLOSED','THERMAL_STOP'}):
                if mode!='soak' or fields[0] not in {'TURN','PLAYBACK','C27','TAIL','RECOVERY'} or count<=12:
                    with (ROOT/'results').open('a') as f:
                        print(row,file=f)
        else:
            continue
        if stamp!=last or not row.startswith('HEALTH '):
            last=stamp
            write('status','mode=%s elapsed=%ss collected=%d played=%d ignored=%d cuts=%d\nhealth=%s\n%s' %
                  (mode,stamp,count,answered,ignored,cut,health,'\n'.join(history)))


class Preview:
    """A fresh, opt-in local socket. Discard the latest exchange after 20 seconds."""
    def __init__(self, enabled):
        self.enabled = enabled
        self.state = (0,0,'','')
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def put(self,epoch,heard='',answer=''):
        if self.enabled:
            def clean(s):
                return ''.join(c for c in s if c.isprintable())[:160]
            with self.lock:
                self.state = (time.monotonic(),epoch,clean(heard),clean(answer))

    def serve(self):
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(SOCK)
            server.listen(1)
            server.settimeout(.5)
            while not self.stop.is_set():
                with self.lock:
                    if time.monotonic()-self.state[0]>20:
                        self.state = (0,0,'','')
                try:
                    client,_ = server.accept()
                except socket.timeout:
                    continue
                with client:
                    try:
                        client.settimeout(.2)
                        with self.lock:
                            data = self.state[1:]
                        client.sendall((json.dumps(data)+'\n').encode('ascii'))
                    except OSError:
                        continue

    def __enter__(self):
        if self.enabled:
            self.thread = threading.Thread(target=self.serve,daemon=True)
            self.thread.start()
        return self

    def __exit__(self,*_):
        self.stop.set()
        if self.enabled:
            self.thread.join(2)
            Path(SOCK).unlink(missing_ok=True)


if __name__=='__main__':
    if sys.argv[1]=='collect':
        collect(sys.stdin,sys.argv[2])
    elif sys.argv[1]=='peek':
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(1)
            client.connect(SOCK)
            with client.makefile('r') as f:
                print(f.readline(8192).strip())
    else:
        raise SystemExit(2)
