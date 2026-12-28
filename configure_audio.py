"""Install the customer's own licensed components on the board. No networking."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent


def license_path(s):
    p = Path(s).resolve(strict=True)
    if not p.is_file() or p.stat().st_size == 0:
        raise argparse.ArgumentTypeError('missing or empty device license')
    return str(p)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hci', type=Path, required=True, help='HCI depends directory')
    parser.add_argument('--tts', type=Path, required=True, help='RockTTS V1 arm64 directory')
    parser.add_argument('--hci-license', type=license_path, required=True)
    parser.add_argument('--tts-license', type=license_path, required=True)
    args = parser.parse_args()
    if any((ROOT/name).exists() or (ROOT/name).is_symlink() for name in ['rocktts','hci']):
        raise SystemExit('Use a fresh install directory. Local SDK configuration already exists.')
    os.umask(0o077)
    t = args.tts.resolve()
    h = args.hci.resolve()
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        stage=Path(folder)
        voice, dsp=stage/'rocktts',stage/'hci'
        (voice/'lib').mkdir(parents=True)
        (voice/'demo').mkdir()
        (dsp/'para').mkdir(parents=True)
        for name in ('librocktts.so','librockx2.so','librockx_modules.so','librknnrt.so'):
            shutil.copyfile(t/'lib'/name,voice/'lib'/name)
        for sub in ('models','frontend_dicts'):
            shutil.copytree(t/'data'/sub,voice/'data'/sub)
        # Only reference existing, device-specific licenses. Do not copy them.
        auth=json.loads((t/'demo/rockx_auth_config.json').read_text())
        modules=[m for m in auth.get('rkauth_modules_config',[]) if m.get('module')=='tts']
        if len(modules)!=1:
            raise ValueError('expected one TTS entry in the supplied authorization configuration')
        modules[0]['license_path']=args.tts_license
        auth['rkauth_modules_config']=modules
        (voice/'demo/rockx_auth_config.json').write_text(json.dumps(auth))
        subprocess.run(['g++','-std=c++17','-O2','-pthread','-I'+str(t/'include'),
                        str(ROOT/'app/tts_adapter.cc'),'-L'+str(voice/'lib'),
                        '-Wl,-rpath-link,'+str(voice/'lib'),'-Wl,--no-as-needed',
                        '-lrocktts','-lrockx2','-lrockx_modules','-lrknnrt',
                        '-o',str(voice/'probe')],check=True)
        shutil.copyfile(h/'lib/aarch64/librk_audio_hci.so',dsp/'librk_audio_hci.so')
        cfg=json.loads((h/'para/rk_audio_hci.json').read_text())
        cfg['hci_configs'].update(para_path=str(ROOT/'hci/para'),license_path=args.hci_license)
        case=cfg['hci_configs']['case']
        if (case['mic_num'],case['far_num'],case['sample_rate']) != (8,2,16000):
            raise ValueError('expected HCI S3 for 8 microphones + 2 playback references')
        case.update(kws_level=0,command_level=0,vpi_level=0,aibf_level=0)
        (dsp/'frontend-s3.json').write_text(json.dumps(cfg,ensure_ascii=False,indent=2))
        shutil.copyfile(h/'para/rk_audio_hci.cfg',dsp/'para/rk_audio_hci.cfg')
        for i in range(1,7):
            suffix='_s3' if i<=2 else ''
            shutil.copyfile(h/'para'/('model%d%s.data'%(i,suffix)),dsp/'para'/('model%d.data'%i))
        for name in ('model7-xbxb.data','model8-8c35-30.data','model8-8c35-60.data','model9-4c35.data'):
            if (h/'para'/name).is_file():
                shutil.copyfile(h/'para'/name,dsp/'para'/name)
        dsp.rename(ROOT/'hci')
        try:
            voice.rename(ROOT/'rocktts')
        except BaseException:
            (ROOT/'hci').rename(dsp)
            raise
    print('Local audio components installed. Run bash check.sh --audio.')


if __name__=='__main__':
    main()
