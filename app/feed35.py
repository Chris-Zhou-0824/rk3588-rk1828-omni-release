"""Volatile, on-demand preview for one explicitly started browser session."""
from collections import deque
from io import BytesIO
import json
import os
from pathlib import Path
import re
import socket
import threading
import time

RUNTIME = Path(os.environ.get('OMNI_RUNTIME','/dev/shm/omni-c27'))
LEASE = 45
MODES = {'miniav'}


def clean(s):
    return ''.join(ch for ch in s if ch.isprintable())[:600]


class Feed:
    def __init__(self, owner='', root=RUNTIME):
        if owner and not re.fullmatch('[0-9a-f]{32}',owner):
            raise ValueError('bad view id')
        self.enabled = bool(owner)
        self.address = str(root/('view-'+owner+'.sock'))
        self.pulse = root/('pulse-'+owner)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.rows = deque(maxlen=16)
        self.camera = self.link = self.still = None
        self.seq = self.epoch = 0
        self.activity = 'listen'
        self.native = self.replay = False
        self.jpeg = b''
        self.last_encode = self.last_pts = -1

    def expired(self):
        if not self.enabled:
            return False
        try:
            return time.time()-self.pulse.stat().st_mtime > LEASE
        except OSError:
            return True

    def attach(self,camera,link):
        if self.enabled:
            self.camera,self.link = camera,link

    def begin(self,epoch,rgb=None):
        if not self.enabled:
            return
        with self.lock:
            self.seq += 1
            self.epoch = epoch
            self.activity = 'process'
            if self.replay:
                self.still = rgb

    def _cut(self):
        if self.rows and self.rows[-1]['id']==self.seq:
            self.rows[-1]['cut'] = True

    def interrupted(self,epoch):
        if self.enabled:
            with self.lock:
                if self.epoch==epoch:
                    self._cut()

    def _record(self):
        if not self.rows or self.rows[-1]['id']!=self.seq:
            self.rows.append(dict(id=self.seq,answer='',cut=False,updated=time.monotonic()))
        self.rows[-1]['updated'] = time.monotonic()
        return self.rows[-1]

    def dialog(self,heard,answer=''):
        if not self.enabled or self.native:
            return
        with self.lock:
            row = self._record()
            row.update(heard=clean(heard),answer=clean(answer))
            self.activity = 'generate' if answer else 'process'

    def idle(self):
        if self.enabled:
            with self.lock:
                self.activity = 'listen'

    def native_step(self,epoch,ev):
        if not self.enabled or not self.native or not epoch:
            return
        if epoch!=self.epoch:
            self.begin(epoch)
        with self.lock:
            self.activity = ev['action']
            if ev.get('cancel'):
                self._cut()
                return
            if ev['action']=='speak' and ev.get('tts_delta'):
                row = self._record()
                row['answer'] = clean(row['answer']+ev['tts_delta'])

    def snapshot(self):
        with self.lock:
            while self.rows and time.monotonic()-self.rows[0]['updated']>180:
                self.rows.popleft()
            state = self.activity
            epoch = self.epoch
            link = self.link
            if link is not None:
                epoch = link.epoch
                p = link.active
                if p is not None and p.cancelled.is_set() and p.epoch==self.epoch:
                    self._cut()
                if p is not None and p.ended is None and not p.cancelled.is_set():
                    state = 'speaking' if p.first is not None else 'generate'
                elif epoch and len(link.bounds.get(epoch,()))==1:
                    state = 'hearing'
                elif state=='speak':
                    state = 'generate'
            if state=='speak':
                state='generate'
            rows=[{k:v for k,v in r.items() if k!='updated' and
                   not (self.native and k=='heard')} for r in self.rows]
            return dict(activity=state,epoch=epoch,rows=rows)

    def frame(self):
        # A reference to immutable RGB bytes leaves the capture lock before encoding.
        camera = self.camera
        if self.replay:
            with self.lock:
                pts,rgb = self.seq,self.still
            if rgb is None:
                return b''
        elif camera is not None:
            with camera.lock:
                if camera.closed or camera.error or not camera.history:
                    return b''
                pts,rgb = camera.history[-1]
            if not 0<=time.monotonic_ns()//1000-pts<=750000:
                return b''
        else:
            return b''
        if pts!=self.last_pts and (self.replay or time.monotonic()-self.last_encode>=.095):
            from PIL import Image
            fp = BytesIO()
            Image.frombytes('RGB',(448,448),rgb).save(fp,format='JPEG',quality=78)
            self.jpeg,self.last_pts,self.last_encode = fp.getvalue(),pts,time.monotonic()
        return self.jpeg

    def _serve(self):
        try:
            os.sched_setaffinity(0,{0,1,2,3})
        except (AttributeError,OSError):
            pass
        while not self.stop.is_set():
            try:
                conn,_ = self.server.accept()
            except socket.timeout:
                continue
            with conn:
                try:
                    conn.settimeout(.25)
                    cmd=conn.recv(1)
                    if cmd==b'F':
                        conn.sendall(self.frame())
                    elif cmd==b'S':
                        conn.sendall(json.dumps(self.snapshot(),ensure_ascii=False).encode())
                    elif cmd==b'C':
                        with self.lock:
                            self.rows.clear()
                        conn.sendall(b'ok')
                except (OSError,ValueError,ImportError):
                    continue

    def open(self,mode):
        if self.enabled:
            if mode not in MODES:
                raise ValueError('view not allowed in this mode')
            self.replay = mode in ('smoke','minicheck','sagecheck')
            self.native = mode not in ('live','smoke')
            self.server = socket.socket(socket.AF_UNIX)
            self.server.bind(self.address)
            self.server.listen(6)
            self.server.settimeout(.25)
            self.worker = threading.Thread(target=self._serve,daemon=True)
            self.worker.start()
        return self

    def __enter__(self):
        return self

    def __exit__(self,*_):
        if self.enabled:
            self.stop.set()
            self.worker.join(1.5)
            self.server.close()
            Path(self.address).unlink(missing_ok=True)
            self.rows.clear()
            self.still=self.jpeg=self.camera=self.link=None


feed = Feed(os.environ.get('OMNI_VIEW_ID',''))
