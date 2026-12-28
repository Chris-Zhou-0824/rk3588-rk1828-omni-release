"""Board smoke test with generated video only. No microphone, camera or speaker."""
import json
from pathlib import Path
import subprocess
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

BASE = Path(__file__).resolve().parents[1]
http = build_opener(ProxyHandler({}))


def run():
    server = subprocess.Popen(
        ['bash', 'start.sh', '--video-test', '--port', '18766'],
        stdout=subprocess.PIPE, cwd=BASE, text=True)
    try:
        url, key = server.stdout.readline().strip().split('#')
        assert url == 'http://127.0.0.1:18766/' and len(key) == 43

        def request(path, status=200, method='GET', data=None, auth=True):
            req = Request(url+path, method=method, data=data)
            if auth:
                req.add_header('X-Omni-Key', key)
            if data:
                req.add_header('Content-Type', 'application/sdp')
            try:
                response = http.open(req, timeout=12)
            except HTTPError as e:
                response = e
            with response:
                assert response.code == status, (path, response.code, status)
                return response.read()

        for name in ('', 'omni.css', 'omni.js'):
            assert request(name, auth=False)
        request('api/state', 403, auth=False)
        request('api/start/pattern', 403, 'POST', auth=False)
        state = json.loads(request('api/state'))
        assert state['videotest'] and state['phase'] == 'idle'
        request('api/start/mini', 409, 'POST')
        request('api/start/pattern', 204, 'POST')
        assert json.loads(request('api/state'))['phase'] == 'running'
        request('api/rtc', 400, 'POST', b'bad offer')
        # A local synthetic offer without remote candidates tests the encoder
        # and WebRTC answer generation. It does not verify browser playback.
        offer = [
            'v=0', 'o=- 1 1 IN IP4 127.0.0.1', 's=-', 't=0 0', 'a=group:BUNDLE 0',
            'm=video 9 UDP/TLS/RTP/SAVPF 102', 'c=IN IP4 0.0.0.0', 'a=mid:0',
            'a=recvonly', 'a=rtcp-mux', 'a=setup:actpass', 'a=ice-ufrag:local',
            'a=ice-pwd:localofferforvideotestonly',
            'a=fingerprint:sha-256 '+':'.join(['00']*32),
            'a=rtpmap:102 H264/90000',
            'a=fmtp:102 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f',
        ]
        answer = request('api/rtc', 200, 'POST', ('\r\n'.join(offer)+'\r\n').encode())
        assert b'a=sendonly' in answer and b'H264/90000' in answer
        request('api/stop', 204, 'POST')
        assert json.loads(request('api/state'))['phase'] == 'idle'
        print('Static files, access control, H.264 test pattern, SDP and stop passed.')
    finally:
        server.terminate()
        server.wait(timeout=12)
        server.stdout.close()


if __name__ == '__main__':
    run()
