"""Mini-only internal RoPE adapter. RKNN3 owns the 4096-slot recurrent KV."""
class Recurrent41:
    def __init__(self, online):
        if online.model != 'mini' or online.context != 4096:
            raise ValueError('expected Mini with a 4096-slot cache')
        self.online = online
        self.context = 16384
        self._prepare()
        # Only the application limit changes. The physical size was checked at load.
        self.online.context = self.context

    @property
    def session(self):
        return self.online.session

    def _prepare(self):
        s = self.session
        if s.kv or s.seq or s.closed or s.system != [151644,8948,198,76509,85225,50830,13,151645]:
            raise ValueError('expected a fresh eight-token Mini prefix')
        # The engine supplies the eight real hidden rows and masks the remaining 24.
        s.system = s.system + [0]*24

    def reset(self):
        self.online.reset()
        self._prepare()

    def step(self, pcm, image=None):
        return self.online.step(pcm,image)
