"""Unit tests without Rockchip drivers, devices, SDKs or model files."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))

from example import blocks
from model import MiniAV
from recurrent41 import Recurrent41
from rtc36 import payload
from session import Session, packet


class Contract(unittest.TestCase):
    def test_release_inventory(self):
        def names(file):
            return [line.split('  ', 1)[1] for line in
                    (ROOT / 'checksums' / file).read_text().splitlines()]
        self.assertCountEqual(names('SHA256SUMS'), ['miniav-rk3588-arm64.tar.gz'] +
                              ['minicpmo45-rknn.tar.part%02d' % i for i in range(5)])
        self.assertEqual(len(names('model.sha256')), 21)
        self.assertEqual(len(names('runtime.sha256')), 8)
        for name in names('model.sha256') + names('runtime.sha256'):
            self.assertNotRegex(name.lower(), r'hci|rocktts|\.lic$|auth_config|frontend_dicts')

    def test_pcm_tail(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'sample.pcm'
            p.write_bytes(bytes(32000)+b'\x01\x00')
            result = list(blocks(p, 1))
            self.assertEqual([len(b) for b in result], [32000]*3)
            self.assertEqual(result[1], b'\x01'+bytes(31999))
            self.assertEqual(result[2], bytes(32000))
            p.write_bytes(b'x')
            with self.assertRaises(ValueError):
                list(blocks(p, 0))

    def test_tensor_order(self):
        pcm_rows, rgb_rows = bytes(81920), b'\x00\x3c' * 262144
        tokens, rows = packet([], pcm_rows, rgb_rows, bare=True)
        self.assertEqual(len(tokens), 77)
        self.assertEqual(rows, rgb_rows + pcm_rows)
        with self.assertRaises(ValueError):
            packet([], b'\x00\x7c' * 40960)
        with self.assertRaises(ValueError):
            packet([], pcm_rows, b'wrong')

    def test_recurrent_prefix_and_reset(self):
        class Fake:
            model = 'mini'
            context = 4096
            def reset(self):
                self.session = Session(None)
        fake = Fake()
        fake.reset()
        prefix = fake.session.system[:]
        adapter = Recurrent41(fake)
        self.assertEqual(adapter.context, 16384)
        self.assertEqual(adapter.session.system, prefix + [0]*24)
        adapter.reset()
        self.assertEqual(adapter.session.system, prefix + [0]*24)

    def test_cancel_suppresses_text(self):
        def step(seq, ids, rows):
            return dict(seq=seq, kv_before=0, kv=len(ids), rows=10, action='speak',
                        interrupted=True, text='old answer', end=True)
        ev = Session(SimpleNamespace(step=step)).step(bytes(81920))
        self.assertTrue(ev['cancel'])
        self.assertFalse(ev['flush'])
        self.assertEqual(ev['tts_delta'], '')

    def test_api_boundary(self):
        model = MiniAV(video=False)
        with self.assertRaises(RuntimeError):
            model.step(bytes(32000))
        model.stack, model.vision = object(), None
        with self.assertRaises(ValueError):
            model.step(bytes(31999))
        with self.assertRaises(ValueError):
            model.step(bytes(32000), bytes(602112))
        model.online = SimpleNamespace(step=lambda *_: dict(
            seq=1, kv=43, action='delegate', tts_delta='', end=False, cancel=True))
        self.assertTrue(model.step(bytes(32000))['reset_required'])

    def test_video_only(self):
        offer = ('m=video 9 UDP/TLS/RTP/SAVPF 102\r\na=recvonly\r\n'
                 'a=rtpmap:102 H264/90000\r\na=fmtp:102 packetization-mode=1\r\n')
        self.assertEqual(payload(offer), 102)
        for wrong in (offer.replace('recvonly', 'sendrecv'),
                      offer.replace('H264', 'VP8'), offer + 'm=audio 9 RTP/AVP 0\r\n'):
            with self.assertRaises(ValueError):
                payload(wrong)


if __name__ == '__main__':
    unittest.main()
