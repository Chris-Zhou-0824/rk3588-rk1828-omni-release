"""Single-user browser bridge. No external inference requests or recording."""
import argparse
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import select
import socket
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ['OMNI_RUNTIME'])
LIVE = {'mini':'miniav'}
REPLAY = {}
STATIC = {'/':('index.html','text/html; charset=utf-8'),
          '/omni.css':('omni.css','text/css; charset=utf-8'),
          '/omni.js':('omni.js','text/javascript; charset=utf-8')}


def read(file):
    try:
        return file.read_text().strip()
    except FileNotFoundError:
        return ''


def busy(path):
    with path.open('a') as f:
        try:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


class Controller:
    def __init__(self,replay,root=ROOT,here=HERE,videotest=False):
        self.videotest = videotest
        self.peer = None
        self.root,self.here = root,here
        self.replay = replay
        self.internal_rope = os.environ.get('OMNI_C41') == '1'
        self.modes = REPLAY if replay else LIVE
        if self.internal_rope:
            self.modes = {'mini':self.modes['mini']}
        self.lock = threading.RLock()
        self.owner = ''
        self.model = ''
        self.guard = ''
        self.started = self.beat = 0
        self.closing = False

    def command(self,action):
        return subprocess.run(['bash','control.sh',action],cwd=self.here,
            env=dict(os.environ,OMNI_VIEW_ID=self.owner),stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=12,check=False)

    def running(self):
        return busy(self.here/'run.lock')

    def own(self):
        return self.owner and read(self.root/'web-owner')==self.owner

    def touch(self):
        self.beat=time.monotonic()
        (self.root/('pulse-'+self.owner)).touch(mode=0o600)

    def drop_peer(self):
        if self.peer:
            self.peer.close()
            self.peer=None

    def rtc(self,offer,viewer):
        from rtc36 import Peer, payload
        payload(offer)
        with self.lock:
            if self.closing or self.replay or not self.owner:
                return None
            if not self.videotest and (not self.own() or not self.running() or
                    read(self.root/'phase')!='SERVING' or (self.here/'STOP').exists()):
                return None
            self.drop_peer()
            self.peer=Peer(self.owner,self.videotest,viewer)
            try:
                return self.peer.answer(offer)
            except BaseException:
                self.drop_peer()
                raise

    def release(self):
        self.drop_peer()
        if self.owner:
            (self.root/('pulse-'+self.owner)).unlink(missing_ok=True)
            self.owner=''

    def start(self,model):
        with self.lock:
            if self.videotest:
                if self.closing or self.owner or model!='pattern' or self.running():
                    return False
                self.owner=secrets.token_hex(16)
                self.started=self.beat=time.monotonic()
                self.model='pattern'
                return True
            if self.closing or model not in self.modes or self.running():
                return False
            self.release()
            self.owner=secrets.token_hex(16)
            self.model=model
            self.started=time.monotonic()
            self.guard=''
            self.touch()
            result=self.command(self.modes[model])
            if result.returncode or not self.own():
                self.release()
                return False
            return True

    def stop(self):
        with self.lock:
            self.drop_peer()
            if self.videotest:
                self.release()
                return True
            if not self.own():
                return False
            return self.command('webstop').returncode==0

    def close(self):
        with self.lock:
            self.closing=True
            try:
                if not self.videotest and self.own() and self.running():
                    self.stop()
            finally:
                self.release()

    def fetch(self,cmd):
        if not self.own():
            return b''
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(.45)
            try:
                client.connect(str(self.root/('view-'+self.owner+'.sock')))
                client.sendall(cmd)
                with client.makefile('rb') as stream:
                    return stream.read(400000)
            except OSError:
                return b''

    def state(self):
        with self.lock:
            info=dict(replay=self.replay,mode=self.model,phase='idle',rows=[],activity='idle',epoch=0)
            info['videotest']=self.videotest
            info['internalRope']=self.internal_rope
            info['speech']=next((label for key,label in (
                ('OMNI_QUICK','quick'),('OMNI_VOICE45','native'),('OMNI_EARLY','early'))
                if os.environ.get(key)=='1'),'standard')
            if self.videotest:
                if self.owner and time.monotonic()-self.beat>45:
                    self.release()
                if self.owner:
                    self.beat=time.monotonic()
                    info.update(phase='running',activity='video',elapsed=int(self.beat-self.started))
                elif self.running():
                    info['phase']='busy'
                return info
            if not self.running():
                if self.own():
                    rc=read(self.root/'exit')
                    self.guard={'exit=0':'finished','exit=3':'cancelled'}.get(rc,'failed')
                    self.release()
                info['result']=self.guard
                return info
            if not self.own():
                info['phase']='busy'
                return info
            if time.monotonic()-self.beat>45:
                self.stop()
            self.touch()
            phase=read(self.root/'phase')
            info['elapsed']=int(time.monotonic()-self.started)
            if (self.here/'STOP').exists() or phase=='STOPPING':
                info['phase']='stopping'
            elif phase in ('SERVING','CHECKING'):
                info['phase']='running'
                payload=self.fetch(b'S')
                if payload:
                    current=json.loads(payload)
                    if self.model!='standard':
                        for row in current['rows']:
                            row.pop('heard',None)
                    info.update(current)
                else:
                    info['activity']='connecting'
            else:
                info['phase']='loading'
            return info

    def frame(self):
        with self.lock:
            if self.closing or not self.own() or (self.here/'STOP').exists():
                return b''
            return self.fetch(b'F')


class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    server_version='Omni'
    sys_version=''

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self,*args):
        pass

    def send(self,code,data=b'',mime='application/json'):
        self.send_response(code)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'self'; img-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def auth(self):
        key=self.headers.get('X-Omni-Key','')
        return key.isascii() and secrets.compare_digest(key,self.server.key)

    def do_GET(self):
        if self.path in STATIC:
            path,mime=STATIC[self.path]
            return self.send(200,(HERE/path).read_bytes(),mime)
        if not self.auth():
            return self.send(403)
        ctl=self.server.ctl
        if self.path=='/api/state':
            return self.send(200,json.dumps(ctl.state(),ensure_ascii=False).encode())
        if self.path=='/api/frame':
            frame=ctl.frame()
            return self.send(200 if frame else 204,frame,'image/jpeg')
        return self.send(404)

    def do_POST(self):
        if self.path=='/api/rtc':
            self.close_connection=True
            if not self.auth():
                return self.send(403)
            size=self.headers.get('Content-Length','')
            if (self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length',[]))!=1
                    or len(size)>5 or not size.isascii() or not size.isdecimal() or not 1<=int(size)<=32768):
                return self.send(400)
            try:
                body=self.rfile.read(int(size))
                if len(body)!=int(size):
                    return self.send(400)
                answer=self.server.ctl.rtc(body.decode('ascii'),self.client_address[0])
                if not answer:
                    return self.send(409)
                return self.send(200,answer.encode('ascii'),'application/sdp')
            except ValueError:
                return self.send(400)
            except (subprocess.SubprocessError,OSError):
                return self.send(503)
        if self.headers.get('Content-Length','0')!='0' or self.headers.get('Transfer-Encoding'):
            self.close_connection=True
            return self.send(400)
        if not self.auth():
            return self.send(403)
        ctl=self.server.ctl
        try:
            if self.path.startswith('/api/start/'):
                ok=ctl.start(self.path[len('/api/start/'):])
            elif self.path=='/api/stop':
                ok=ctl.stop()
            elif self.path=='/api/clear':
                with ctl.lock:
                    ok=ctl.fetch(b'C')==b'ok'
            else:
                return self.send(404)
        except (subprocess.SubprocessError,OSError):
            return self.send(503)
        return self.send(204 if ok else 409)


class Server(ThreadingHTTPServer):
    daemon_threads=True
    def handle_error(self,request,client_address):
        # Client disconnects must not write request or session information to logs.
        pass



def main():
    import signal, ipaddress
    args=argparse.ArgumentParser()
    args.add_argument('--bind',default='127.0.0.1')
    args.add_argument('--port',type=int,default=8765)
    args.add_argument('--video-test',action='store_true')
    opts=args.parse_args()
    addr=ipaddress.IPv4Address(opts.bind)
    networks=['10.0.0.0/8','172.16.0.0/12','192.168.0.0/16']
    if not (addr.is_loopback or any(addr in ipaddress.ip_network(n) for n in networks)):
        args.error('choose a specific local or private LAN IPv4 address')
    if not 1024<=opts.port<=65535:
        args.error('invalid port')
    os.umask(0o077)
    stop=threading.Event()
    for sig in (signal.SIGINT,signal.SIGTERM):
        signal.signal(sig,lambda *_:stop.set())
    with (ROOT/'web.lock').open('a') as lock, Server((str(addr),opts.port),Handler) as server:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        server.key=secrets.token_urlsafe(32)
        server.ctl=Controller(False,videotest=opts.video_test)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        (ROOT/'web.pid').write_text(str(os.getpid()))
        try:
            print('http://%s:%d/#%s'%(addr,opts.port,server.key),flush=True)
            while not stop.wait(1):
                with server.ctl.lock:
                    if server.ctl.owner and time.monotonic()-server.ctl.beat>45:
                        server.ctl.stop()
                        server.ctl.release()
        finally:
            (ROOT/'web.pid').unlink(missing_ok=True)
            server.shutdown()
            server.ctl.close()
            thread.join(3)


if __name__=='__main__':
    main()
