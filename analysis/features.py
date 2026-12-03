"""1-s log-mel segment features for the baseline (shared by both sensors).

Both sensors are brought to 16 kHz (the reference is resampled 44.1->16 kHz),
so a model can be trained on one sensor and tested on the other.
Array rows are the first two acoustic slots in results/array_layout.csv
(slot 0 and slot 1). Slot 0 is the channel the original baseline uses.
A take whose audio is not under CIO_DATA is skipped.
Writes results/features.npz with a slot axis.
"""
import csv, sys, warnings
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
warnings.filterwarnings("ignore")
import numpy as np
from scipy.signal import resample_poly, stft
from analysis.common import DATA, TAKES, load, sidecar

FS = 16000; NFFT = 1024; HOP = 512; NMEL = 64; FMIN, FMAX = 50.0, 8000.0
EDGE_S = 5            # drop the first and last 5 s (handling, take-off, landing)
OUT = Path("results")

def mel_fb():
    hz2m = lambda f: 2595*np.log10(1+f/700); m2hz = lambda m: 700*(10**(m/2595)-1)
    pts = m2hz(np.linspace(hz2m(FMIN), hz2m(FMAX), NMEL+2))
    f = np.fft.rfftfreq(NFFT, 1/FS); W = np.zeros((NMEL, len(f)))
    for i in range(NMEL):
        lo, c, hi = pts[i:i+3]
        W[i] = np.clip(np.minimum((f-lo)/(c-lo), (hi-f)/(hi-c)), 0, None)
    return W
W = mel_fb()

def seg_features(x):
    _, _, Z = stft(x, FS, nperseg=NFFT, noverlap=NFFT-HOP, boundary=None, padded=False)
    M = np.log10(W @ (np.abs(Z)**2) + 1e-12)          # (NMEL, frames)
    level = M.mean()
    M = M - level                                     # per-segment level normalisation
    return np.concatenate([M.mean(1), M.std(1)]), level

layout = {r["session_id"]: [int(c) for c in r["acoustic_channels"].split()]
          for r in csv.DictReader(open(OUT/"array_layout.csv"))}
X, y, take, dist, sensor, tsec, lev, slot = [], [], [], [], [], [], [], []

def emit(name, sig, slot_i, aircraft, distance, session):
    n = len(sig)//FS
    for k in range(EDGE_S, n-EDGE_S):
        s = sig[k*FS:(k+1)*FS]
        if np.max(np.abs(s)) <= 2/32768:   # reference dropout second
            continue
        f, L = seg_features(s)
        X.append(f); lev.append(L); y.append(aircraft); take.append(session)
        dist.append(distance); sensor.append(name); tsec.append(k); slot.append(slot_i)

for t in TAKES:
    if not (DATA / TAKES[t] / "synchronized_reference.wav").exists():
        print("skip", t, "(audio not under CIO_DATA)")
        continue
    if t not in layout:
        sys.exit(f"no array layout for {t}; run analysis/integrity.py first")
    fr, r = load(t, "synchronized_reference"); r16 = resample_poly(r, 160, 441)
    fa, a = load(t, "synchronized_array")
    sc = sidecar(t)
    emit("reference", r16, 0, sc["aircraft"], sc["distance"], t)
    for rank, ch in enumerate(layout[t][:2]):
        emit("array", a[:, ch-1], rank, sc["aircraft"], sc["distance"], t)
if not X:
    sys.exit("no audio found; set CIO_DATA to the unpacked Zenodo zips")
np.savez_compressed(OUT/"features.npz", X=np.array(X), y=np.array(y), take=np.array(take),
                    dist=np.array(dist), sensor=np.array(sensor), t=np.array(tsec),
                    level=np.array(lev), slot=np.array(slot, dtype=np.int8))
slot_a = np.array(slot); sensor_a = np.array(sensor)
print(len(X), "segments",
      "reference", int(np.sum(sensor_a == "reference")),
      "array slot0", int(np.sum((sensor_a == "array") & (slot_a == 0))),
      "array slot1", int(np.sum((sensor_a == "array") & (slot_a == 1))))
