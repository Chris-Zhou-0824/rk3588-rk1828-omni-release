"""Generation fence between continuous capture, a single model and PCM playback."""
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import numpy as np
from playback import Player
import front
from front import check

clock = time.monotonic
here = Path(__file__).resolve().parent


class PlayerTurn(Player):
    def __init__(self, link, epoch):
        super().__init__(audible=link.live)
        self.link = link
        self.epoch = epoch
        self.ended = self.cut_at = None

    def plan(self, count):
        if (os.environ.get('C16_DIT')=='54' and count is not None and
                25<=count<=75 and (count%25==24 or (os.environ.get('C16_MATRIX')=='1' and count%25 in (8,14)))):
            self.buffer_s = .35
            print('BUFFER', 'known_codes',count,'tail_frames',2*(3+count%25),'seconds',self.buffer_s)
        else:
            super().plan(count)

    def _enqueue(self, packet, timeout):
        # A cut terminates the reader even if the bounded queue is full.
        # The producer must stop waiting for space on both data and EOF.
        deadline = clock()+timeout
        while not self.cancelled.is_set():
            if self.failure:
                raise self.failure
            left = deadline-clock()
            if left<=0:
                raise TimeoutError('playback queue stalled')
            try:
                self.packets.put(packet, timeout=min(.01,left))
                return not self.cancelled.is_set()
            except queue.Full:
                continue
        return False

    def push(self, pcm):
        return self._enqueue(pcm,3)

    def cut(self, detected):
        self.cut_at = detected
        self.cancelled.set()
        try:
            self.packets.put_nowait(None)
        except queue.Full:
            pass  # The consumer is not blocked on a get.

    def play(self):
        try:
            super().play()
        finally:
            self.ended = clock()

    def __enter__(self):
        with self.link.lock:
            if self.link.epoch != self.epoch or self.link.error:
                self.cut(clock())
            self.link.active = self
            self.thread.start()
        return self

    def __exit__(self, kind, exc, tb):
        try:
            if kind:
                self.cut(clock())
            if not self.cancelled.is_set() and self.thread.is_alive():
                try:
                    self._enqueue(None,4)
                except BaseException:
                    self.cut(clock())
                    self.thread.join(timeout=3)
                    raise
            self.thread.join(timeout=18)
            if self.thread.is_alive():
                self.cut(clock())
                if self.proc and self.proc.poll() is None:
                    self.proc.kill()
                self.thread.join(timeout=3)
                raise TimeoutError('playback did not drain')
            if self.failure and not kind:
                raise self.failure
        finally:
            with self.link.lock:
                self.link.active = None
            ms = None if self.cut_at is None else round((self.ended-self.cut_at)*1000,2) if self.ended else None
            if ms is not None and self.frames and ms >= 0:
                self.link.cuts.append(ms)
            print('PLAYBACK', self.epoch, 'frames', self.frames, 'gaps', self.gaps,
                  'first_s', round(self.first or 0.,3), 'stop_ms', ms, flush=True)


class Link:
    def accept(self,epoch):
        if epoch>0 and self.epoch==epoch:
            self.send(bytes([128+epoch%128]))

    def __init__(self, live):
        self.live = live
        self.active = self.error = self.proc = None
        self.lock = threading.Lock()
        self.epoch = 0
        self.bounds = {}
        self.cuts = []
        self.pending = queue.Queue(maxsize=2)
        self.init = threading.Event()
        self.ready = threading.Event()
        self.closing = threading.Event()
        self.route = False

    def send(self, cmd):
        self.proc.stdin.write(cmd)
        self.proc.stdin.flush()

    def events(self, pipe):
        try:
            with pipe:
                while True:
                    row = pipe.readline(160)
                    if not row:
                        check(self.closing.is_set(), 'listener closed unexpectedly')
                        return
                    fields = row.decode('ascii').split()
                    action = fields[0]
                    if action == 'START':
                        with self.lock:
                            self.epoch = int(fields[1])
                            self.bounds[self.epoch] = [int(fields[4])]
                            playing = self.active
                            if playing and playing.ended is None:
                                playing.cut(float(fields[2]))
                        print('BARGE', self.epoch, 'frame', fields[3], 'output_frames',
                              playing.frames if playing else 0, flush=True)
                    elif action == 'DATA':
                        n = int(fields[3])
                        self.bounds[int(fields[1])].append(int(fields[4]))
                        check(1600 <= n <= 210000, 'bad capture length')
                        raw = pipe.read(n*4)
                        check(len(raw) == n*4, 'short utterance')
                        item = (int(fields[1]), float(fields[2]), np.frombuffer(raw,'<f4'))
                        print('COLLECTED', item[0], 'seconds', round(n/16000,3), flush=True)
                        if self.pending.full():
                            try:
                                self.pending.get_nowait()
                            except queue.Empty:
                                pass
                        self.pending.put_nowait(item)
                    elif action == 'INIT':
                        self.init.set()
                    elif action == 'READY':
                        print('READY', 'live' if self.live else 'replay', 'gate_db', fields[1], flush=True)
                        self.ready.set()
                    elif action in ('INJECT','STATS','REJECT','SUPPRESS','CONFIRM'):
                        print('EAR', *fields, flush=True)
                    else:
                        raise RuntimeError('capture error '+row.decode('ascii').strip())
        except BaseException as exc:
            with self.lock:
                self.error = exc
                if self.active:
                    self.active.cut(clock())
            self.init.set()
            self.ready.set()

    def check(self):
        if self.error:
            raise self.error

    def get(self, deadline):
        while clock() < deadline:
            self.check()
            try:
                item = self.pending.get(timeout=.1)
                if item[0] == self.epoch:
                    return item
            except queue.Empty:
                pass
        raise TimeoutError('no complete question')

    def __enter__(self):
        if not self.live:
            raise RuntimeError('capture requires live mode')
        front.check_board()
        self.before = front.digest()
        r, w = os.pipe()
        try:
            self.proc = subprocess.Popen(['taskset','-c','7',sys.executable,'-Bu',here/'capture.py',
                                          str(w),'--live-rk730' if self.live else 'replay'],
                                         cwd=here.parent/'hci',pass_fds=(w,),stdin=subprocess.PIPE,
                                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except BaseException:
            os.close(r)
            raise
        finally:
            os.close(w)
        self.reader = threading.Thread(target=self.events, args=(os.fdopen(r,'rb'),),daemon=True)
        self.reader.start()
        try:
            check(self.init.wait(12), 'HCI startup timeout')
            self.check()
            if self.live:
                check(front.idle() and 'values=off' in front.get(46) and
                      front.digest()==self.before, 'audio route changed')
                self.route = True
                front.change('on')
            self.send(b'!')
            check(self.ready.wait(5), 'HCI warmup timeout')
            self.check()
            return self
        except BaseException:
            self.close()
            raise


    def close(self):
        self.closing.set()
        try:
            try:
                self.proc.stdin.close()
            except BrokenPipeError:
                pass
            try:
                self.proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                self.proc.wait(timeout=4)
            self.reader.join(timeout=3)
        finally:
            if self.route:
                front.change('off')
                time.sleep(.35)
            check(front.idle() and front.digest()==self.before, 'audio route not restored')

    def __exit__(self, kind, exc, tb):
        self.close()
        if not kind:
            self.check()
            check(self.proc.returncode == 0 and not self.reader.is_alive(), 'listener did not exit')
