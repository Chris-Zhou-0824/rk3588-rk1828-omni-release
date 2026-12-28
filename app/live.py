"""One model attached to one browser session."""
import asyncio
import os
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

from metrics27 import fault_site
from feed35 import feed

class LineOutput:
    """Serialize complete lines from the monitor, listener, playback and main threads."""
    def __init__(self,stream):
        self.stream = stream
        self.local = threading.local()
        self.lock = threading.Lock()

    def write(self,s):
        records = (getattr(self.local,'partial','')+s).split('\n')
        self.local.partial = records.pop()[-4096:]
        if records:
            with self.lock:
                self.stream.write('\n'.join(records)+'\n')
        return len(s)

    def flush(self):
        self.stream.flush()

    def __getattr__(self,name):
        return getattr(self.stream,name)


HERE = Path(__file__).resolve().parent
done = threading.Event()
failed = threading.Event()
peak = 0


def guard():
    global peak
    ZONES=Path('/sys/class/thermal')
    def read(p): return p.read_text().strip()
    def sample(): return [max(int(read(ZONES/('thermal_zone%d'%n)/'temp')) for n in range(3))]
    try:
        limit = min(72000,int(read(ZONES/'thermal_zone0/trip_point_0_temp'))-2000)
        if read(ZONES/'thermal_zone0/type')!='soc-thermal' or not 0<sample()[0]<limit-3000:
            raise RuntimeError('temperature')
        deadline = 0
        while not done.is_set():
            now = time.monotonic()
            if (HERE/'STOP').exists() or feed.expired():
                return
            temp = sample()[0]
            peak = max(peak,temp)
            if not 0<temp<limit:
                print('THERMAL_STOP',flush=True)
                raise RuntimeError('temperature')
            if now>=deadline:
                print('HEALTH',int(now),temp,rss(),flush=True)
                deadline = now+3
            done.wait(.25)
    except Exception:
        failed.set()
    finally:
        done.set()


def rss():
    return int(Path('/proc/self/statm').read_text().split()[1])*os.sysconf('SC_PAGE_SIZE')//1024



def main():
    if not os.environ.get('OMNI_VIEW_ID') or os.environ.get('OMNI_DEMO')!='live':
        raise SystemExit('use start.sh')
    from voice import Voice
    from resilient27 import voice_class
    from speech_chunks import speech_chunks
    from duplex import live_native
    sys.stdout=LineOutput(sys.stdout)
    for sig in (signal.SIGINT,signal.SIGTERM):
        signal.signal(sig,lambda *_:done.set())
    monitor=threading.Thread(target=guard,daemon=True)
    print('WARMING',flush=True)
    monitor.start()
    try:
        with feed.open('miniav'):
            voice=voice_class(Voice,speech_chunks,shutdown=done.is_set)()
            try:
                if not done.is_set():
                    live_native(voice,done)
            finally:
                voice.close()
        if failed.is_set():
            raise RuntimeError('thermal monitor')
        print('CLOSED',flush=True)
    finally:
        done.set()
        monitor.join(3)


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        print('FAULT',type(exc).__name__,fault_site(exc),flush=True)
        sys.exit(1)
