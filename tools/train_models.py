"""Train the LabSlot models on randomised booking history and save them as JSON.

    pip install numpy scikit-learn        (only needed here; the website itself needs neither)
    python tools/train_models.py          (add --csv history.csv to also save the history)

1. No-show prediction   logistic regression vs random forest vs gradient boosting
2. Slot recommendations collaborative filtering (matrix factorisation), vs simple baselines
3. Demand forecast      Poisson regression vs random forest vs gradient boosting

Splits follow time: models learn from the past and are scored on later weeks they never saw.
The best model on the validation weeks is chosen; the test weeks are only used to report.
"""

import argparse
import csv
import json
import os
import sys
import time
from bisect import bisect_right
from datetime import datetime, timedelta

import numpy as np
import sklearn
from sklearn.decomposition import TruncatedSVD
from sklearn.ensemble import (GradientBoostingClassifier, GradientBoostingRegressor, RandomForestClassifier,
                              RandomForestRegressor)
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression, PoissonRegressor
from sklearn.metrics import brier_score_loss, log_loss, mean_absolute_error, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from labbook import behaviour as B, ml  # noqa: E402

FIRST, LAST = datetime(2025, 1, 6), datetime(2026, 12, 18)
VALID_FROM, TEST_FROM = datetime(2026, 7, 6), datetime(2026, 9, 28)
CAPACITY = 240


# ---------- 1. Randomised history ----------

def make_history(seed, students):
    rng = np.random.default_rng(seed)
    ids = [f"S{i:04d}" for i in range(1, students + 1)]
    logw = np.log([[[B.slot_preference(s, d, h) for h in B.HOURS] for d in range(5)] for s in ids])
    past_end = [[] for _ in ids]   # finished slots per student, in time order
    past_miss = [[] for _ in ids]  # 1 = missed
    X, y, starts, who, demand, labs = [], [], [], [], [], []
    day = FIRST
    while day <= LAST:
        if day.weekday() < 5:
            pending = []
            for hi, hour in enumerate(B.HOURS):
                start = day + timedelta(hours=hour)
                mean = B.true_demand(start) * float(np.exp(rng.normal(0, 0.07)))
                asked = int(min(students, rng.poisson(mean)))
                demand.append((start, asked))
                n = min(asked, CAPACITY)
                chosen = np.argpartition(-(logw[:, day.weekday(), hi] + rng.gumbel(size=students)), n)[:n]
                leads = np.clip(np.exp(rng.normal(2.9, 1.2, n)), 0.5, 14 * 24)
                draws, home = rng.random(n), rng.random(n)
                for j, si in enumerate(chosen):
                    lead = float(leads[j])
                    booked_at = start - timedelta(hours=lead)
                    k = bisect_right(past_end[si], booked_at)  # only outcomes known when the booking was made
                    X.append(ml.no_show_features(past_miss[si][:k], start, lead, B.weather(start)))
                    miss = int(draws[j] < B.true_no_show(ids[si], start, lead))
                    y.append(miss)
                    starts.append(start)
                    who.append(si)
                    labs.append(B.traits(ids[si])["lab"] if home[j] < 0.6 else int(rng.integers(1, 7)))
                    pending.append((start + timedelta(hours=1), si, miss))
            for end, si, miss in pending:
                past_end[si].append(end)
                past_miss[si].append(miss)
        day += timedelta(days=1)
    return dict(ids=ids, X=np.array(X, float), y=np.array(y), start=np.array(starts, "datetime64[s]"),
                who=np.array(who), lab=np.array(labs), demand=demand, past_miss=past_miss)


# ---------- Export scikit-learn models to plain JSON ----------

def _tree(t, leaf, scale=1.0):
    r = lambda a: [round(float(v), 6) for v in a]  # noqa: E731
    return {"f": t.feature.tolist(), "t": r(t.threshold), "l": t.children_left.tolist(),
            "r": t.children_right.tolist(), "v": r(leaf(t) * scale)}


def export(model, X):
    if hasattr(model, "steps"):
        sc, lin = model.steps[0][1], model.steps[1][1]
        coef = np.ravel(lin.coef_) / sc.scale_
        link = "exp" if isinstance(lin, PoissonRegressor) else "logit"
        return {"type": "linear", "link": link, "coef": coef.tolist(),
                "bias": float(np.ravel(lin.intercept_)[0] - (coef * sc.mean_).sum())}
    if isinstance(model, RandomForestClassifier):
        def leaf(t):
            v = t.value[:, 0, :]
            return v[:, 1] / v.sum(axis=1)
        return {"type": "trees", "link": "none", "bias": 0.0,
                "trees": [_tree(e.tree_, leaf, 1 / len(model.estimators_)) for e in model.estimators_]}
    value = lambda t: t.value[:, 0, 0]  # noqa: E731
    if isinstance(model, RandomForestRegressor):
        return {"type": "trees", "link": "none", "bias": 0.0,
                "trees": [_tree(e.tree_, value, 1 / len(model.estimators_)) for e in model.estimators_]}
    trees = [_tree(e.tree_, value, model.learning_rate) for e in model.estimators_[:, 0]]
    raw = model.decision_function(X[:1])[0] if hasattr(model, "decision_function") else model.predict(X[:1])[0]
    out = {"type": "trees", "link": "logit" if hasattr(model, "decision_function") else "none", "bias": 0.0,
           "trees": trees}
    out["bias"] = float(raw - ml.raw_score(out, X[0].tolist()))
    return out


def check_export(exported, model, X, proba):
    want = model.predict_proba(X)[:, 1] if proba else model.predict(X)
    got = np.array([ml.predict(exported, row) for row in X.tolist()])
    gap = float(np.abs(want - got).max())
    assert gap < (0.002 if proba else 0.5), f"exported model differs from scikit-learn by {gap}"


# ---------- 2. No-show prediction ----------

def train_no_show(h, rng, log):
    X, y, start = h["X"], h["y"], h["start"]
    warm = start >= np.datetime64(FIRST + timedelta(weeks=6))  # students need some history first
    tr = np.flatnonzero(warm & (start < np.datetime64(VALID_FROM)))
    va = np.flatnonzero((start >= np.datetime64(VALID_FROM)) & (start < np.datetime64(TEST_FROM)))
    te = np.flatnonzero(start >= np.datetime64(TEST_FROM))
    fit = rng.choice(tr, min(len(tr), 100_000), replace=False)
    models = {
        "Logistic regression": lambda: make_pipeline(StandardScaler(), LogisticRegression(max_iter=500)),
        "Random forest": lambda: RandomForestClassifier(60, max_depth=9, min_samples_leaf=60, max_features=0.5,
                                                        n_jobs=-1, random_state=0),
        "Gradient boosting": lambda: GradientBoostingClassifier(n_estimators=150, max_depth=3, learning_rate=0.1,
                                                                subsample=0.6, random_state=0),
    }
    rate = y[tr].mean()
    rows = [{"model": "Always guess the average", "auc": 0.5, "accuracy": max(y[te].mean(), 1 - y[te].mean()),
             "brier": brier_score_loss(y[te], np.full(len(te), rate))}]
    valid, fitted = {}, {}
    for name, make in models.items():
        m = fitted[name] = make().fit(X[fit], y[fit])
        valid[name] = log_loss(y[va], m.predict_proba(X[va])[:, 1])
        p = m.predict_proba(X[te])[:, 1]
        rows.append({"model": name, "auc": roc_auc_score(y[te], p), "accuracy": ((p > 0.5) == y[te]).mean(),
                     "brier": brier_score_loss(y[te], p)})
        log(f"  {name:22s} valid logloss {valid[name]:.4f}  test AUC {rows[-1]['auc']:.3f}  acc {rows[-1]['accuracy']:.3f}")
    best = min(valid, key=valid.get)
    p = fitted[best].predict_proba(X[te])[:, 1]
    truth = np.array([B.true_no_show(h["ids"][w], s, float(np.expm1(x[0])))
                      for w, s, x in zip(h["who"][te], start[te].astype(datetime), X[te])])
    per_slot = {}
    for s, pi, yi in zip(start[te], p, y[te]):
        a = per_slot.setdefault(s, [0, 0])
        a[0] += pi
        a[1] += yi
    slot_err = float(np.mean([abs(a - b) for a, b in per_slot.values()]))
    bins = [{"predicted": float(p[ix].mean()), "actual": float(y[te][ix].mean()), "n": int(len(ix))}
            for ix in np.array_split(np.argsort(p), 10)]
    sub = rng.choice(te, 8000, replace=False)
    imp = permutation_importance(fitted[best], X[sub], y[sub], scoring="roc_auc", n_repeats=3, random_state=0)
    groups = {}
    for f, v in zip(ml.NO_SHOW_FEATURES, imp.importances_mean):
        g = ml.FEATURE_GROUPS[f]
        groups[g] = groups.get(g, 0) + max(0.0, float(v))
    final = models[best]()
    allrows = np.flatnonzero(warm)
    final.fit(X[(pick := rng.choice(allrows, min(len(allrows), 120_000), replace=False))], y[pick])
    out = export(final, X[pick])
    check_export(out, final, X[sub[:500]], True)
    metrics = {"best": best, "models": rows, "best_possible_auc": roc_auc_score(y[te], truth),
               "no_show_rate": float(y[te].mean()), "slot_count_error": slot_err,
               "avg_no_shows_per_slot": float(np.mean([b for _, b in per_slot.values()])),
               "calibration": bins, "importance": sorted(groups.items(), key=lambda g: -g[1]),
               "train_rows": int(len(tr)), "fit_rows": int(len(fit)), "test_rows": int(len(te))}
    return out, metrics


# ---------- 3. Recommendations ----------

def train_recommender(h, log):
    n, items = len(h["ids"]), len(B.HOURS) * 5 + 6
    start = h["start"].astype(datetime)
    slot_item = np.array([s.weekday() * 8 + s.hour - 9 for s in start])
    came = h["y"] == 0

    def counts(mask):
        C = np.zeros((n, items))
        np.add.at(C, (h["who"][mask], slot_item[mask]), 1)
        np.add.at(C, (h["who"][mask], 39 + h["lab"][mask]), 1)
        return C

    def factorise(C, k):
        rows = np.array([ml.taste_vector(r) for r in C.tolist()])
        return TruncatedSVD(k, random_state=0, n_iter=10).fit(rows).components_, rows

    def hit_rate(score, seen_from, seen_to, top=5):
        m = came & (h["start"] >= np.datetime64(seen_from)) & (h["start"] < np.datetime64(seen_to))
        best = np.argsort(-score[:, :40], axis=1)[:, :top]
        return float((best[h["who"][m]] == slot_item[m][:, None]).any(axis=1).mean())

    # Short histories (4 weeks) are where learning from similar students matters
    def recent(until):
        return came & (h["start"] >= np.datetime64(until - timedelta(weeks=4))) & (h["start"] < np.datetime64(until))
    learn = counts(came & (h["start"] < np.datetime64(VALID_FROM)))
    Cv, Ct = counts(recent(VALID_FROM)), counts(recent(TEST_FROM))
    scores = {}
    for k in (2, 3, 4, 6, 8, 12, 16):
        V, _ = factorise(learn, k)
        rows = np.array([ml.taste_vector(r) for r in Cv.tolist()])
        scores[k] = hit_rate(rows @ V.T @ V, VALID_FROM, TEST_FROM)
    k = max(scores, key=scores.get)
    V, _ = factorise(learn, k)
    rows = np.array([ml.taste_vector(r) for r in Ct.tolist()])
    end = LAST + timedelta(days=1)
    metrics = {
        "factors": k,
        "hit_rate": [
            {"method": "Random 5 slots", "value": 5 / 40},
            {"method": "Most popular slots", "value": hit_rate(np.tile(Ct.sum(0), (n, 1)), TEST_FROM, end)},
            {"method": "Student's own most-used slots", "value": hit_rate(Ct, TEST_FROM, end)},
            {"method": "Collaborative filtering", "value": hit_rate(rows @ V.T @ V, TEST_FROM, end)},
        ]}
    for r in metrics["hit_rate"]:
        log(f"  {r['method']:32s} next visit in top 5: {r['value']:.1%}")
    V, _ = factorise(counts(came), k)
    # Each student's last 12 weeks is their starting taste profile in the app
    C = counts(came & (h["start"] >= np.datetime64(LAST - timedelta(weeks=12))))
    popular = C.sum(0) / C.sum(0).max()
    return {"factors": [[round(float(x), 5) for x in v] for v in V],
            "popular": [round(float(x), 4) for x in popular]}, C.astype(int), metrics


# ---------- 4. Demand forecast ----------

def train_demand(h, log):
    starts = [s for s, _ in h["demand"]]
    X = np.array([ml.demand_features(s) for s in starts], float)
    y = np.array([d for _, d in h["demand"]], float)
    t = np.array(starts, "datetime64[s]")
    tr, va, te = t < np.datetime64(VALID_FROM), None, t >= np.datetime64(TEST_FROM)
    va = ~tr & ~te
    models = {
        "Poisson regression": lambda: make_pipeline(StandardScaler(), PoissonRegressor(alpha=1e-3, max_iter=1000)),
        "Random forest": lambda: RandomForestRegressor(80, min_samples_leaf=3, max_features=0.6, max_depth=10,
                                                       random_state=0, n_jobs=-1),
        "Gradient boosting": lambda: GradientBoostingRegressor(n_estimators=200, max_depth=4, learning_rate=0.07,
                                                               subsample=0.7, random_state=0),
    }
    busy = y[te] >= CAPACITY
    last_week = {s: d for s, d in h["demand"]}
    naive = np.array([last_week.get(s - timedelta(weeks=1), 0) for s, keep in zip(starts, te) if keep])

    def row(name, p):
        flag = p >= CAPACITY
        return {"model": name, "mae": mean_absolute_error(y[te], p), "mape": float(np.mean(np.abs(p - y[te]) / y[te])),
                "full_slots_found": float((flag & busy).sum() / max(1, busy.sum())),
                "full_alarm_correct": float((flag & busy).sum() / max(1, flag.sum()))}
    rows, valid = [row("Same slot last week", naive)], {}
    for name, make in models.items():
        m = make().fit(X[tr], y[tr])
        valid[name] = mean_absolute_error(y[va], m.predict(X[va]))
        rows.append(row(name, make().fit(X[tr | va], y[tr | va]).predict(X[te])))
        log(f"  {name:22s} valid MAE {valid[name]:.1f}  test MAE {rows[-1]['mae']:.1f}")
    best = min(valid, key=valid.get)
    final = models[best]().fit(X, y)
    out = export(final, X)
    check_export(out, final, X[-300:], False)
    return out, {"best": best, "models": rows, "avg_demand": float(y[te].mean()), "test_slots": int(te.sum()),
                 "full_slots": int(busy.sum())}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--students", type=int, default=2000)
    ap.add_argument("--csv", help="also save the randomised history to this file")
    ap.add_argument("--out", default=ml.MODEL_DIR)
    a = ap.parse_args()
    t0 = time.time()
    rng = np.random.default_rng(a.seed)
    print("Creating randomised history...")
    h = make_history(a.seed, a.students)
    print(f"  {len(h['y']):,} bookings by {a.students:,} students, {h['y'].mean():.1%} missed ({time.time() - t0:.0f}s)")
    if a.csv:
        with open(a.csv, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["student_id", "slot_start", "lab"] + ml.NO_SHOW_FEATURES + ["no_show"])
            for i in range(len(h["y"])):
                w.writerow([h["ids"][h["who"][i]], h["start"][i], h["lab"][i]] + h["X"][i].round(3).tolist() + [h["y"][i]])
    print("No-show prediction")
    no_show, m1 = train_no_show(h, rng, print)
    print("Recommendations")
    rec, tastes, m2 = train_recommender(h, print)
    print("Demand forecast")
    demand, m3 = train_demand(h, print)
    os.makedirs(a.out, exist_ok=True)
    profiles = {s: {"booked": len(m), "missed": int(sum(m)), "recent": [int(x) for x in m[-5:]],
                    "taste": {str(i): int(c) for i, c in enumerate(tastes[k]) if c}}
                for k, (s, m) in enumerate(zip(h["ids"], h["past_miss"]))}
    meta = {"history": {"bookings": int(len(h["y"])), "students": a.students, "from": FIRST.date().isoformat(),
                        "to": LAST.date().isoformat(), "test_from": TEST_FROM.date().isoformat(), "randomised": True},
            "library": f"scikit-learn {sklearn.__version__}", "seed": a.seed,
            "no_show": m1, "recommend": m2, "demand": m3}
    for name, obj in (("no_show", no_show), ("recommend", rec), ("demand", demand), ("students", profiles), ("metrics", meta)):
        path = os.path.join(a.out, name + ".json")
        with open(path, "w") as f:
            json.dump(obj, f, separators=(",", ":"), default=float)
        print(f"  saved {name}.json ({os.path.getsize(path) // 1024} KB)")
    print(f"Best: no-show = {m1['best']}, demand = {m3['best']}. Done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
