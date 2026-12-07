"""The sync blip: a short tone sequence the page plays through the speakers the moment a take starts recording,
carrying a code unique to that take, and again (the markers the other way round) as the take ends. A camera rolling
on its own in the room records both, so when its file is imported later the take it belongs to and the exact moments
the take started and ended in the camera's file are read straight off its sound: the camera's file is cut up to the
takes and lined up to them (pairing.find tries this first; the loudness search is the fallback for takes made without
the blip). The take itself starts just after its start blip and ends just before its end blip.

The signal (the page's `playBlip` in recorder.js makes the same one): seven tones of SYM seconds each — a low then
a high marker (PRE, PRE2; high then low for the end blip), four symbols carrying 4 bits each (a 16-bit code, high
nibble first) on 16 frequencies 150 Hz apart between 1000 and 3250 Hz, and a check symbol (the xor of the four
nibbles, flipped by 0x5). Everything
stays under 4 kHz so it survives the 8 kHz mono pass every file goes through here (pairing.pcm), a camera's
compressed sound, and a speaker + room between the two microphones.

Reading it: Goertzel energy of the 18 tones every 10 ms (20 ms windows); a marker is where PRE then PRE2 each hold
most of the energy for several frames in a row; the symbols are read in the middle of their slots and the check
must agree. Anything that is not the blip (speech, music) never puts most of its energy on one of these exact bins
for 50 ms and then on another; a false code also has to pass the check (1 in 16).
"""
from __future__ import annotations

import json
import secrets
from pathlib import Path

SR = 8000                    # the analysis rate (pairing.pcm)
SYM = 0.08                   # seconds per tone
PRE, PRE2 = 600.0, 3600.0    # the two markers
F0, DF, NSYM = 1000.0, 150.0, 16
FREQS = [F0 + k * DF for k in range(NSYM)]
TONES = [PRE, PRE2] + FREQS                     # bins 0 and 1 are the markers, 2.. the symbols
BLIP_LEN = 7 * SYM           # 0.56 s
CHECK_FLIP = 0x5
WIN, HOP = 160, 80           # 20 ms windows every 10 ms at SR
MIN_HOLD = 4                 # frames a marker must dominate (40 ms of its 80)
DOMINANCE = 0.45             # share of the 18 bins' energy one bin must hold to count as a tone
GAP = 1.0                    # two readings closer than this are the same blip


def new_code(taken: set[int] | None = None) -> int:
    """A fresh 16-bit code (never 0, never one in `taken`)."""
    while True:
        c = secrets.randbits(16)
        if c and (not taken or c not in taken):
            return c


def code_str(code: int) -> str:
    return f"{code:04x}"


def symbols(code: int) -> list[int]:
    """The five data tones' indices into FREQS: four nibbles, high first, then the check."""
    nib = [(code >> s) & 0xF for s in (12, 8, 4, 0)]
    chk = (nib[0] ^ nib[1] ^ nib[2] ^ nib[3]) ^ CHECK_FLIP
    return nib + [chk]


def sequence(code: int, end: bool = False) -> list[float]:
    """The seven frequencies played, in order (`end`: the end blip, markers reversed)."""
    return ([PRE2, PRE] if end else [PRE, PRE2]) + [FREQS[k] for k in symbols(code)]


def synth(code: int, sr: int = 48000, gain: float = 0.5, end: bool = False):
    """The blip as a float32 waveform (what the page plays; here for tests and the CLI)."""
    import numpy as np
    n = int(round(SYM * sr))
    ramp = int(0.005 * sr)
    env = np.ones(n, dtype=np.float32)
    env[:ramp] = np.linspace(0, 1, ramp, dtype=np.float32)
    env[-ramp:] = np.linspace(1, 0, ramp, dtype=np.float32)
    t = np.arange(n, dtype=np.float32) / sr
    return np.concatenate([(np.sin(2 * np.pi * f * t) * env * gain).astype(np.float32) for f in sequence(code, end)])


def _powers(x):
    """Goertzel power of the 18 tones in 20 ms windows every 10 ms: (frames, 18)."""
    import numpy as np
    n = len(x) // HOP - 1
    if n < 1:
        return np.zeros((0, len(TONES)), dtype=np.float32)
    t = np.arange(WIN, dtype=np.float32) / SR
    w = np.hanning(WIN).astype(np.float32)
    f = np.array(TONES, dtype=np.float32)
    C = (np.cos(2 * np.pi * np.outer(t, f)) * w[:, None]).astype(np.float32)      # (WIN, 18)
    S = (np.sin(2 * np.pi * np.outer(t, f)) * w[:, None]).astype(np.float32)
    h = x[: (n + 1) * HOP].reshape(n + 1, HOP)                                    # half-windows; frame i = h[i] + h[i+1]
    re = h[:-1] @ C[:HOP] + h[1:] @ C[HOP:]
    im = h[:-1] @ S[:HOP] + h[1:] @ S[HOP:]
    return re * re + im * im


def decode_samples(x, offset: float = 0.0) -> list[dict]:
    """Every blip in the 8 kHz mono signal `x`: [{code, at, kind}] with `at` the start of its first tone (seconds,
    + `offset`) to a millisecond or two, `kind` "start" or "end" (which way round the markers were)."""
    import numpy as np
    P = _powers(x)
    if not len(P):
        return []
    tot = P.sum(axis=1) + 1e-12
    share = P / tot[:, None]
    dom = np.where(share.max(axis=1) >= DOMINANCE, share.argmax(axis=1), -1)      # the dominating tone per frame, -1 = none
    noise = float(np.median(tot))                                                 # a tone must also stand out of the room
    out: list[dict] = []
    per = int(round(SYM * SR / HOP))                                              # frames per tone (8)
    i, n = 0, len(dom)
    while i < n:
        if dom[i] not in (0, 1) or tot[i] < 0.02 * noise:          # (not digital silence; the room's hum sits on 600 Hz when nothing else is heard)
            i += 1
            continue
        m1 = int(dom[i])                                                          # the first marker: PRE = a start, PRE2 = an end
        j = i
        while j < n and dom[j] == m1:
            j += 1
        if j - i < MIN_HOLD:
            i = j
            continue
        # the other marker must follow right after (allow a frame or two of neither)
        k = j
        while k < n and k - j <= 2 and dom[k] == -1:
            k += 1
        k2 = k
        while k2 < n and dom[k2] == 1 - m1:
            k2 += 1
        if k2 - k < MIN_HOLD:
            i = j
            continue
        # the clock of the reading is the change from the first marker to the second (k): a quiet room's hum
        # also sits on 600 Hz and would make the first marker look longer than it is
        start = k - per                                                           # the first marker's nominal first frame
        # the tone of each symbol slot: the bins' energy summed over the middle of the slot
        syms = []
        for s in range(5):
            c = k + int(round((1 + s + 0.5) * per))
            a, b = max(0, c - 2), min(n, c + 3)
            if b <= a:
                break
            e = P[a:b, 2:].sum(axis=0)
            if e.max() < 0.5 * e.sum():                   # one symbol tone must carry half the symbol bins' energy (a marker's room tail may still ring)
                break
            syms.append(int(e.argmax()))
        if len(syms) == 5:
            nib = syms[:4]
            if ((nib[0] ^ nib[1] ^ nib[2] ^ nib[3]) ^ CHECK_FLIP) == syms[4]:
                code = (nib[0] << 12) | (nib[1] << 8) | (nib[2] << 4) | nib[3]
                at = max(0.0, start * HOP / SR)
                # the onset to a millisecond: where the first marker's energy first reaches half of its level over
                # its slot (looked for from a frame before its nominal start up to the second marker)
                lo = max(0, (start - 1) * HOP)
                seg = x[lo: k * HOP]
                at = _onset(seg, lo / SR, TONES[m1]) if len(seg) > 200 else at
                kind = "start" if m1 == 0 else "end"
                if not out or at - out[-1]["at"] > GAP or out[-1]["code"] != code or out[-1]["kind"] != kind:
                    out.append({"code": code, "at": round(at + offset, 4), "kind": kind})
                i = start + 7 * per
                continue
        i = j
    return out


def _onset(seg, t0: float, freq: float = PRE) -> float:
    """Where the marker tone `freq` starts inside `seg` (seconds from the file's start, `t0` = where seg begins): its
    energy in 1 ms steps, the first time it reaches half the median of the tone's plateau."""
    import numpy as np
    step = SR // 1000                    # 8 samples
    n = len(seg) // step
    if n < 20:
        return t0
    t = np.arange(4 * step, dtype=np.float32) / SR
    c, s = np.cos(2 * np.pi * freq * t).astype(np.float32), np.sin(2 * np.pi * freq * t).astype(np.float32)
    e = np.array([((seg[i * step: i * step + 4 * step] * c[: min(4 * step, len(seg) - i * step)]).sum()) ** 2
                  + ((seg[i * step: i * step + 4 * step] * s[: min(4 * step, len(seg) - i * step)]).sum()) ** 2
                  for i in range(n - 4)])
    if not len(e):
        return t0
    plateau = float(np.median(e[len(e) // 4: len(e) * 3 // 4])) if len(e) > 8 else float(e.max())
    hit = np.nonzero(e >= 0.5 * plateau)[0]
    return t0 + (int(hit[0]) * step) / SR if len(hit) else t0


def decode(path: Path, cache_dir: Path | None = None, limit: float | None = None) -> list[dict]:
    """Every blip in the file's sound, in order (cached next to the other analyses as `<name>.blips.json`; `limit`
    reads only the first seconds)."""
    from . import pairing
    cf = None
    if cache_dir is not None and limit is None:
        st = path.stat()
        cf = cache_dir / f"{path.name}.blips.json"
        try:
            d = json.loads(cf.read_text())
            if d.get("stamp") == [st.st_size, int(st.st_mtime)]:
                return d["blips"]
        except Exception:
            pass
    x = pairing.pcm(path, 0.0, limit, cache_dir)
    out = []
    chunk, lap = 600 * SR, int(2 * SR)                   # ten minutes at a time, overlapping by two seconds
    for a in range(0, max(1, len(x)), chunk):
        part = x[a: a + chunk + lap]
        for b in decode_samples(part, a / SR):
            if not out or b["at"] - out[-1]["at"] > GAP or out[-1]["code"] != b["code"] or out[-1]["kind"] != b["kind"]:
                out.append(b)
    if cf is not None:
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            cf.write_text(json.dumps({"stamp": [st.st_size, int(st.st_mtime)], "blips": out}))
        except OSError:
            pass
    return out
