"""The sync blip (blip.py) on synthetic sound: three codes read back through speech, noise and two echoes; nothing read
in two minutes of speech and steady tones; a code through a 48 kHz AAC file via the real decode path (and its cache).
Run: .venv/bin/python dev/blip_check.py   (numpy + ffmpeg; ~5 s; writes only to a temp folder)"""
import sys, subprocess, pathlib, time, tempfile
import numpy as np
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
TMP = pathlib.Path(tempfile.mkdtemp(prefix="kv-blip-"))
from krisvideos import blip
rng = np.random.default_rng(7)
SR = blip.SR
def speechy(n):          # bursts of band-limited noise, like talking
    x = rng.normal(0, 1, n).astype(np.float32)
    env = np.abs(np.convolve(rng.normal(0, 1, n), np.ones(int(0.08 * SR)) / (0.08 * SR), mode="same")).astype(np.float32)
    x *= env * 3
    k = np.exp(-np.arange(40) / 8).astype(np.float32); k /= k.sum()
    return np.convolve(x, k, mode="same").astype(np.float32)
def place(x, w, t): i = int(t * SR); x[i:i + len(w)] += w[: len(x) - i]
codes = [0xA37F, 0x0001, 0x5555]
x = speechy(60 * SR) * 0.1 + rng.normal(0, 0.01, 60 * SR).astype(np.float32)
for c, t in zip(codes, (13.37, 31.004, 45.5)):
    place(x, blip.synth(c, SR, gain=0.15), t)
place(x, blip.synth(0xA37F, SR, gain=0.15, end=True), 25.0)         # the first take's end blip
# room: two echoes
y = x.copy(); y[int(0.023 * SR):] += 0.4 * x[:-int(0.023 * SR)]; y[int(0.061 * SR):] += 0.25 * x[:-int(0.061 * SR)]
t0 = time.time(); got = blip.decode_samples(y); dt = time.time() - t0
print("decoded (reverb, speech, noise):", [(blip.code_str(g["code"]), g["at"]) for g in got], f"{dt*1000:.0f} ms for 60 s")
assert [(g["code"], g["kind"]) for g in got] == [(0xA37F, "start"), (0xA37F, "end"), (0x0001, "start"), (0x5555, "start")], got
for g, t in zip(got, (13.37, 25.0, 31.004, 45.5)): assert abs(g["at"] - t) < 0.004, (g, t)
# nothing in plain speech + music-like tones
z = speechy(120 * SR) * 0.3
tt = np.arange(120 * SR) / SR
for f in (440, 660, 880, 1000, 1150, 3600):   # steady tones (music) must not read as a blip
    z[int(60 * SR):int(70 * SR)] += 0.2 * np.sin(2 * np.pi * f * tt[: 10 * SR]).astype(np.float32)
assert blip.decode_samples(z) == [], blip.decode_samples(z)
print("no false reads in 2 min of speech + tones")
# the real path: 48 kHz synth into an AAC "camera" file via ffmpeg, read back through pcm at 8 kHz
cam = TMP / "cam_blip.m4a"; wav = TMP / "cam_blip.wav"
w = (rng.normal(0, 0.02, 48000 * 40)).astype(np.float32)
w48 = blip.synth(0xBEEF, 48000, gain=0.3); i = int(22.222 * 48000); w[i:i + len(w48)] += w48
import wave
with wave.open(str(wav), "wb") as f:
    f.setnchannels(1); f.setsampwidth(2); f.setframerate(48000); f.writeframes((np.clip(w, -1, 1) * 32767).astype("<i2").tobytes())
subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-c:a", "aac", "-b:a", "96k", str(cam)], check=True)
got = blip.decode(cam, TMP / "cache")
print("through AAC 48k:", got)
assert len(got) == 1 and got[0]["code"] == 0xBEEF and abs(got[0]["at"] - 22.222) < 0.004, got
assert blip.decode(cam, TMP / "cache") == got           # cached
print("BLIP OK")
