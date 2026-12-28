"""Single-owner RockTTS V1 adapter. Never log text, PCM or exception messages."""
import struct
import subprocess


class VoiceUnavailable(RuntimeError):
    def __init__(self,cause,emitted):
        super().__init__('V1 unavailable')
        self.cause = cause
        self.emitted = bool(emitted)


def _cause(exc,worker):
    if isinstance(exc,TimeoutError):
        return 'timeout'
    if isinstance(exc,BrokenPipeError):
        return 'pipe'
    p = getattr(worker,'p',None)
    if isinstance(exc,EOFError) or (p is not None and p.poll() is not None):
        return 'exit'
    if isinstance(exc,struct.error):
        return 'protocol'
    return 'sdk'


def voice_class(RawVoice,speech_chunks,*,shutdown=lambda:False):
    """Use a separate owner per child. The C19 constructor can call its own close()."""
    class Voice(RawVoice):
        @property
        def p(self):
            return getattr(self._worker,'p',None)

        def __init__(self):
            self._worker = None
            self._closed = False
            for attempt in range(2):
                try:
                    self._worker = RawVoice()
                    return
                except Exception:
                    if attempt:
                        raise VoiceUnavailable('startup',False) from None
                    print('V1_RESET startup 0',flush=True)

        def _retire(self):
            owner,self._worker = self._worker,None
            if owner is None:
                return
            try:
                owner.close()
            except (OSError,subprocess.SubprocessError):
                # C19 closes the read end first. A broken stdin must not
                # bypass wait() and leave the dead SDK process unreaped.
                child = getattr(owner,'p',None)
                if child is not None:
                    if child.stdin is not None and not child.stdin.closed:
                        try:
                            child.stdin.close()
                        except OSError:
                            pass
                    if child.poll() is None:
                        child.kill()
                    child.wait()

        def close(self):
            self._closed = True
            self._retire()

        def render_text(self,text,push,stopped):
            if self._closed:
                raise VoiceUnavailable('closed',False)
            emitted = aborted = callback_error = False

            def cancelled():
                nonlocal aborted,callback_error
                try:
                    aborted = aborted or shutdown() or stopped()
                    return aborted
                except BaseException:
                    callback_error = True
                    raise

            def deliver(pcm):
                nonlocal emitted,aborted,callback_error
                if cancelled():
                    return False
                try:
                    # Even a sink returning False may have consumed the chunk.
                    emitted = emitted or bool(pcm)
                    if not push(pcm):
                        aborted = True
                    return not aborted
                except BaseException:
                    callback_error = True
                    raise

            restarted = False
            for part in speech_chunks(text):
                # V1.1 crashes on 嗯. Change only the ephemeral spoken copy.
                spoken = part.replace('嗯','恩')
                while not cancelled():
                    owner = self._worker
                    try:
                        if owner is None:
                            owner = self._worker = RawVoice()
                        owner.render_text(spoken,deliver,cancelled)
                        break
                    except Exception as exc:
                        if callback_error:
                            self._retire()
                            raise
                        cause = _cause(exc,owner) if owner is not None else 'startup'
                        self._retire()
                        if cancelled():
                            return
                        if restarted:
                            raise VoiceUnavailable(cause,emitted) from None
                        restarted = True
                        print('V1_RESET',cause,int(emitted),flush=True)
                        try:
                            self._worker = RawVoice()
                        except Exception:
                            raise VoiceUnavailable('startup',emitted) from None
                        if emitted:
                            # Fresh child is for the next user turn only.
                            raise VoiceUnavailable(cause,True) from None
                    except BaseException:
                        self._retire()
                        raise
                if cancelled():
                    return
    return Voice
