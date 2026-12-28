"""One authenticated, video-only WebRTC sender. No camera ownership or public signalling port."""
import ipaddress
import json
import os
from pathlib import Path
import re
import select
import socket
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent


def payload(sdp):
    # One recvonly video m-line; only the numeric PT ever enters a Gst pipeline.
    if not isinstance(sdp,str) or len(sdp)>32768 or '\0' in sdp:
        raise ValueError('invalid SDP')
    lines=sdp.replace('\r','').splitlines()
    media=[line for line in lines if line.startswith('m=')]
    if (len(media)!=1 or not media[0].startswith('m=video ') or 'a=recvonly' not in lines
            or any(line in ('a=sendrecv','a=sendonly','a=inactive') for line in lines)):
        raise ValueError('expected a single video receiver')
    for line in lines:
        match=re.fullmatch(r'a=rtpmap:(\d{1,3}) H264/90000',line,re.I)
        if match and match[1] in media[0].split()[3:] and 96<=int(match[1])<128:
            if any(x.startswith('a=fmtp:'+match[1]+' ') and 'packetization-mode=1' in x for x in lines):
                return int(match[1])
    raise ValueError('expected H.264')


def local_offer(offer,ip):
    # GStreamer 1.18 compares the literal profile strings. MPP emits 42c01f
    # and Chromium advertises the equivalent constrained-baseline 42e01f.
    offer=re.sub(r'(?im)^(a=fmtp:\d+ [^\r\n]*profile-level-id=)42e01f\b',r'\g<1>42c01f',offer)
    if ip:
        host=ipaddress.IPv4Address(ip)
        if host.is_private and not host.is_loopback and not host.is_unspecified:
            # A loopback-only launcher knows its own route. Never guess a remote viewer's IP.
            offer=re.sub(r'(?im)^(a=candidate:\S+ 1 udp \d+ )[\w.-]+\.local ',
                         lambda m:m[1]+str(host)+' ',offer)
    return offer


class Peer:
    def __init__(self,owner,test,viewer):
        self.path=Path('/dev/shm/omni-c27')/('rtc-'+owner+'.sock')
        env=dict(os.environ,OMNI_VIEW_ID=owner,OMNI_WEB_IPV4=viewer,
                 GST_PLUGIN_PATH=str(HERE/'gst'),
                 GST_REGISTRY=str(Path(os.environ['OMNI_RUNTIME'])/'gst.bin'))
        self.proc=subprocess.Popen([sys.executable,'-Bu',str(HERE/'rtc36.py')]+(['--pattern'] if test else []),
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,cwd=HERE,env=env)

    def answer(self,offer):
        self.proc.stdin.write(json.dumps(offer).encode()+b'\n')
        self.proc.stdin.flush()
        if not select.select([self.proc.stdout],[],[],6)[0]:
            raise TimeoutError('negotiation')
        line=self.proc.stdout.readline(65536)
        if not line:
            raise OSError('negotiation')
        return json.loads(line)

    def close(self):
        p=self.proc
        try:
            p.stdin.close()
        except BrokenPipeError:
            pass
        try:
            p.wait(2)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        p.stdout.close()
        self.path.unlink(missing_ok=True)


def serve():
    out=os.fdopen(os.dup(1),'w')
    os.dup2(2,1)
    offer=json.loads(sys.stdin.readline(65536))
    pt=payload(offer)
    offer=local_offer(offer,os.environ.get('OMNI_WEB_IPV4',''))
    import gi
    for name in ('Gst','GstWebRTC','GstSdp','GstApp'):
        gi.require_version(name,'1.0')
    from gi.repository import Gst, GstWebRTC, GstSdp, GLib
    Gst.init(None)
    loop=GLib.MainLoop()
    threading.Thread(target=loop.run,daemon=True).start()
    owner=os.environ['OMNI_VIEW_ID']
    if not re.fullmatch('[a-f0-9]{32}',owner):
        raise ValueError('invalid owner')
    path=Path('/dev/shm/omni-c27')/('rtc-'+owner+'.sock')
    receiver=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
    receiver.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,1024*1024)
    receiver.bind(str(path))
    pattern=None
    pipe=Gst.parse_launch(
        'webrtcbin name=peer bundle-policy=max-bundle latency=0 '
        'appsrc name=input is-live=true block=false format=time do-timestamp=true '
        'caps=video/x-h264,stream-format=byte-stream,alignment=au ! '
        'queue max-size-buffers=3 leaky=downstream ! h264parse ! '
        f'rtph264pay name=pay config-interval=-1 pt={pt} mtu=1100 ! '
        f'application/x-rtp,media=video,encoding-name=H264,payload={pt},clock-rate=90000,packetization-mode=(string)1 ! peer.')
    peer=pipe.get_by_name('peer')
    src=pipe.get_by_name('input')
    bus=pipe.get_bus()
    candidates=[]
    peer.connect('on-ice-candidate',lambda obj,index,value: candidates.append(value) if value else None)

    def submit():
        frame=receiver.recv(1024*1024)
        if src.get_property('current-level-bytes')<512*1024:
            buf=Gst.Buffer.new_wrapped(frame)
            buf.duration=Gst.SECOND//25
            if src.emit('push-buffer',buf)!=Gst.FlowReturn.OK:
                raise RuntimeError('video input')

    def negotiate(action,*args):
        p=Gst.Promise.new()
        peer.emit(action,*args,p)
        if p.wait()!=Gst.PromiseResult.REPLIED:
            raise RuntimeError(action)
        reply=p.get_reply()
        if reply and reply.has_field('error'):
            raise RuntimeError(reply.get_value('error'))
        # PyGObject 1.18 borrows the boxed answer from the promise.
        return reply.get_value('answer').copy() if action=='create-answer' else None

    try:
        if pipe.set_state(Gst.State.PLAYING)==Gst.StateChangeReturn.FAILURE:
            raise RuntimeError('pipeline')
        if sys.argv[1:]==['--pattern']:
            pattern=subprocess.Popen([str(HERE/'video36'),'--pattern'],stdin=subprocess.DEVNULL)
        # On 1.18 the sender pad must have real H.264 caps before create-answer.
        # A reloaded page can join mid-GOP, so wait for SPS/PPS, not a fixed sleep.
        pad=pipe.get_by_name('pay').get_static_pad('src')
        deadline=time.monotonic()+2.5
        while time.monotonic()<deadline:
            ready=select.select([sys.stdin,receiver],[],[],.08)[0]
            if sys.stdin in ready:
                return
            if receiver in ready:
                submit()
            caps=pad.get_current_caps()
            if caps and caps.get_structure(0).has_field('sprop-parameter-sets'):
                break
        else:
            raise TimeoutError('H.264 configuration')
        _,sdp=GstSdp.SDPMessage.new()
        if GstSdp.sdp_message_parse_buffer(offer.encode(),sdp)!=GstSdp.SDPResult.OK:
            raise ValueError('SDP')
        desc=GstWebRTC.WebRTCSessionDescription.new(GstWebRTC.WebRTCSDPType.OFFER,sdp)
        negotiate('set-remote-description',desc)
        answer=negotiate('create-answer',None)
        negotiate('set-local-description',answer)
        until=time.monotonic()+1.6
        while time.monotonic()<until:
            if peer.get_property('ice-gathering-state')==GstWebRTC.WebRTCICEGatheringState.COMPLETE:
                break
            time.sleep(.02)
        text=answer.sdp.as_text()
        if not candidates or 'a=sendonly' not in text or 'm=video 0 ' in text:
            raise RuntimeError('no video candidates')
        for c in candidates:
            if c not in text:
                text+='a='+c+'\r\n'
        print(json.dumps(text),file=out,flush=True)
        start=time.monotonic()
        while True:
            ready=select.select([sys.stdin,receiver],[],[],.25)[0]
            if sys.stdin in ready or (pattern and pattern.poll() is not None):
                break
            err=bus.pop_filtered(Gst.MessageType.ERROR)
            if err:
                raise RuntimeError(err.parse_error())
            state=peer.get_property('ice-connection-state').value_nick
            if state in ('failed','closed') or (time.monotonic()-start>14 and state not in ('connected','completed')):
                break
            if receiver in ready:
                submit()
    finally:
        if pattern:
            pattern.terminate()
            try:
                pattern.wait(1)
            except subprocess.TimeoutExpired:
                pattern.kill()
                pattern.wait()
        pipe.set_state(Gst.State.NULL)
        loop.quit()
        receiver.close()
        path.unlink(missing_ok=True)


if __name__=='__main__':
    serve()
