"""Reference baseline for 3-class aircraft identification (Flip / Neo 2 / Mini 4 Pro).

Uses the nine fixed-distance takes. Protocols, all on the same 128-d log-mel
features:
  random            5-fold split over 1-s segments, ignoring take identity
                    (leaky: neighbouring seconds of one take land in train and test);
  LODO              leave-one-distance-out on one sensor and one array slot;
  LODO-cross-sensor LODO, train on one sensor and test on the other;
  LODO-cross-slot   LODO, train on one acoustic array slot and test on the other.

Slot 0 is the mono reference and, on the array, the first acoustic slot in
results/array_layout.csv (the channel the original baseline uses). Slot 1 is
the second acoustic slot. There is no noise class and no detection metric.

The 1 s segments inside a take are dependent, and each distance is one take,
so a segment-level interval is not reported. Per-distance scores and per-take
error runs are the uncertainty record this design can support.

Writes results/baseline.csv (pooled logistic regression and random forest on
slot 0, the paper table), results/baseline_by_distance.csv,
results/baseline_confusion.csv and results/baseline_dependence.csv.
results/baseline_free_flights.csv is rewritten only when those takes are in
the feature file.
"""
import csv, sys
from pathlib import Path
import numpy as np
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import RandomForestClassifier, HistGradientBoostingClassifier
from sklearn.model_selection import StratifiedKFold
from sklearn.metrics import balanced_accuracy_score, f1_score, confusion_matrix
import sklearn

OUT = Path("results")
D = np.load(OUT/"features.npz")
if "slot" not in D.files:
    sys.exit("results/features.npz has no slot axis; re-run analysis/features.py")
CLASSES = ["DJI Flip", "DJI Neo 2", "DJI Mini 4 Pro"]
DISTANCES = ("2m", "5m", "10m")
RECALL = (("flip", "DJI Flip"), ("neo2", "DJI Neo 2"), ("mini4pro", "DJI Mini 4 Pro"))
keep = np.isin(D["y"], CLASSES) & np.isin(D["dist"], list(DISTANCES))
X = D["X"][keep]
y = D["y"][keep]
dist = D["dist"][keep]
sensor = D["sensor"][keep]
slot = D["slot"][keep]
take = D["take"][keep]
tsec = D["t"][keep]
n_ref = int(((sensor == "reference") & (slot == 0)).sum())
n_a0 = int(((sensor == "array") & (slot == 0)).sum())
n_a1 = int(((sensor == "array") & (slot == 1)).sum())
print("sklearn", sklearn.__version__, "reference", n_ref, "array slot0", n_a0, "array slot1", n_a1)
if (n_ref, n_a0) != (1528, 1531):
    sys.exit(f"slot-0 counts {(n_ref, n_a0)} differ from the published 1528 and 1531")

def make_logreg():
    return make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=5000))

def make_rf():
    return RandomForestClassifier(n_estimators=300, min_samples_leaf=2, n_jobs=-1, random_state=0)

def make_hgb():
    # Defaults except a fixed iteration budget, no validation split, and a seed.
    # early_stopping=False keeps every training second in the fit.
    return HistGradientBoostingClassifier(max_iter=300, early_stopping=False, random_state=0)

MODELS = {"logreg": make_logreg, "rf": make_rf, "hgb": make_hgb}
by_dist, conf_rows, dep_rows = [], [], []
pooled = {}

def sel(s, sl, d=None, d_ne=None):
    m = (sensor == s) & (slot == sl)
    if d is not None:
        m = m & (dist == d)
    if d_ne is not None:
        m = m & (dist != d_ne)
    return m

def r6(v):
    return round(float(v), 6)

def class_counts(yt, yp):
    yt, yp = np.asarray(yt), np.asarray(yp)
    row = {}
    for key, c in RECALL:
        m = yt == c
        row[f"n_{key}"] = int(m.sum())
        row[f"recall_{key}"] = float(np.mean(yp[m] == c)) if m.any() else ""
    return row

def add_score(protocol, model, s_tr, s_te, sl_tr, sl_te, held, yt, yp, folds):
    rec = class_counts(yt, yp)
    row = dict(protocol=protocol, model=model, train_sensor=s_tr, test_sensor=s_te,
               train_slot=int(sl_tr), test_slot=int(sl_te), held_out_distance=held,
               folds=folds, n_test=int(len(yt)),
               balanced_accuracy=float(balanced_accuracy_score(yt, yp)),
               macro_f1=float(f1_score(yt, yp, average="macro", labels=CLASSES)), **rec)
    by_dist.append(row)
    if held == "pooled":
        pooled[(protocol, model, s_tr, s_te, sl_tr, sl_te)] = row
        print(protocol, model, f"{s_tr}:{sl_tr}->{s_te}:{sl_te}",
              row["balanced_accuracy"], "n", row["n_test"])
    return row

def add_confusion(protocol, model, s_tr, s_te, sl_tr, sl_te, held, yt, yp):
    C = confusion_matrix(yt, yp, labels=CLASSES)
    for i, a in enumerate(CLASSES):
        for j, b in enumerate(CLASSES):
            conf_rows.append(dict(protocol=protocol, model=model, train_sensor=s_tr, test_sensor=s_te,
                                  train_slot=int(sl_tr), test_slot=int(sl_te), held_out_distance=held,
                                  true=a, pred=b, count=int(C[i, j])))

def error_runs(ts, correct):
    order = np.argsort(np.asarray(ts))
    ts = np.asarray(ts)[order]
    correct = np.asarray(correct)[order]
    n_runs = longest = cur = 0
    prev = None
    for t, ok in zip(ts, correct):
        contig = prev is not None and int(t) == int(prev) + 1
        if ok:
            longest = max(longest, cur)
            cur = 0
        elif cur == 0 or not contig:
            longest = max(longest, cur)
            n_runs += 1
            cur = 1
        else:
            cur += 1
        prev = t
    return n_runs, max(longest, cur)

def add_dependence(protocol, model, s_tr, s_te, sl_tr, sl_te, held, te, yp):
    yt = y[te]
    for session in np.unique(take[te]):
        m = take[te] == session
        ok = yp[m] == yt[m]
        n_runs, longest = error_runs(tsec[te][m], ok)
        dep_rows.append(dict(protocol=protocol, model=model, train_sensor=s_tr, test_sensor=s_te,
                             train_slot=int(sl_tr), test_slot=int(sl_te), held_out_distance=held,
                             session_id=str(session), aircraft=str(yt[m][0]),
                             n=int(m.sum()), n_correct=int(ok.sum()),
                             n_error_runs=int(n_runs), longest_error_run=int(longest)))

def run_random(model, s, sl):
    mk = MODELS[model]
    idx = np.where(sel(s, sl))[0]
    yt, yp = [], []
    for tr, te in StratifiedKFold(5, shuffle=True, random_state=0).split(X[idx], y[idx]):
        pred = mk().fit(X[idx][tr], y[idx][tr]).predict(X[idx][te])
        yt.append(y[idx][te]); yp.append(pred)
    yt, yp = np.concatenate(yt), np.concatenate(yp)
    add_score("random", model, s, s, sl, sl, "pooled", yt, yp, 5)
    add_confusion("random", model, s, s, sl, sl, "pooled", yt, yp)

def run_lodo(protocol, model, s_tr, s_te, sl_tr, sl_te):
    mk = MODELS[model]
    yt, yp = [], []
    for d in DISTANCES:
        tr, te = sel(s_tr, sl_tr, d_ne=d), sel(s_te, sl_te, d=d)
        if tr.sum() == 0 or te.sum() == 0 or len(np.unique(take[te])) != 3:
            sys.exit(f"incomplete split {protocol} {model} {s_tr}:{sl_tr}->{s_te}:{sl_te} held {d}")
        pred = mk().fit(X[tr], y[tr]).predict(X[te])
        add_score(protocol, model, s_tr, s_te, sl_tr, sl_te, d, y[te], pred, 1)
        add_confusion(protocol, model, s_tr, s_te, sl_tr, sl_te, d, y[te], pred)
        add_dependence(protocol, model, s_tr, s_te, sl_tr, sl_te, d, te, pred)
        yt.append(y[te]); yp.append(pred)
    yt, yp = np.concatenate(yt), np.concatenate(yp)
    add_score(protocol, model, s_tr, s_te, sl_tr, sl_te, "pooled", yt, yp, 3)
    add_confusion(protocol, model, s_tr, s_te, sl_tr, sl_te, "pooled", yt, yp)

for model in MODELS:
    for s, sl in (("reference", 0), ("array", 0), ("array", 1)):
        run_random(model, s, sl)
    for s, sl in (("reference", 0), ("array", 0), ("array", 1)):
        run_lodo("LODO", model, s, s, sl, sl)
    for sl in (0, 1):
        run_lodo("LODO-cross-sensor", model, "reference", "array", 0, sl)
        run_lodo("LODO-cross-sensor", model, "array", "reference", sl, 0)
    run_lodo("LODO-cross-slot", model, "array", "array", 0, 1)
    run_lodo("LODO-cross-slot", model, "array", "array", 1, 0)

# Paper table: pooled logistic regression and random forest, slot 0 only.
legacy = []
for model in ("logreg", "rf"):
    for s in ("reference", "array"):
        legacy.append(pooled[("random", model, s, s, 0, 0)])
    for s_tr in ("reference", "array"):
        for s_te in ("reference", "array"):
            tag = "LODO" if s_tr == s_te else "LODO-cross-sensor"
            legacy.append(pooled[(tag, model, s_tr, s_te, 0, 0)])
legacy_out = [dict(protocol=r["protocol"], model=r["model"], train_sensor=r["train_sensor"],
                   test_sensor=r["test_sensor"], folds=r["folds"], n_test=r["n_test"],
                   balanced_accuracy=round(r["balanced_accuracy"], 3),
                   macro_f1=round(r["macro_f1"], 3)) for r in legacy]
with open(OUT/"baseline.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(legacy_out[0])); w.writeheader(); w.writerows(legacy_out)

def write(name, rows):
    score_keys = [k for k in rows[0] if k in ("balanced_accuracy", "macro_f1") or k.startswith("recall_")]
    out = []
    for r in rows:
        o = dict(r)
        for k in score_keys:
            if o[k] != "":
                o[k] = round(float(o[k]), 6)
        out.append(o)
    with open(OUT/name, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0])); w.writeheader(); w.writerows(out)

write("baseline_by_distance.csv", by_dist)
write("baseline_confusion.csv", conf_rows)
write("baseline_dependence.csv", dep_rows)

# Out-of-condition check, same logistic model as before. Multi-aircraft takes
# have no time labels, so only the share of predicted classes is reported.
# Absent takes leave the existing free-flight table untouched.
free_ids = ("mini4pro_noguard_free", "multi_neo2_mini4pro_free", "multi_flip_neo2_mini4pro_matrice_free")
if "slot" in D.files and all(np.any(D["take"] == t) for t in free_ids):
    ood = []
    for s in ("reference", "array"):
        tr = keep & (D["sensor"] == s) & (D["slot"] == 0)
        clf = MODELS["logreg"]().fit(D["X"][tr], D["y"][tr])
        for t in free_ids:
            te = (D["take"] == t) & (D["sensor"] == s) & (D["slot"] == 0)
            p = clf.predict(D["X"][te])
            row = dict(sensor=s, session_id=t, n=int(te.sum()))
            for c in CLASSES:
                row[c] = round(float(np.mean(p == c)), 3)
            ood.append(row); print(row)
    write("baseline_free_flights.csv", ood)
else:
    print("free-flight takes absent from features.npz; baseline_free_flights.csv left unchanged")
