"""
Predictions for the website: no-show risk, slot recommendations, demand forecast.

The models are trained offline by tools/train_models.py and saved as JSON in labbook/models/.
This file only reads that JSON, so the server still needs nothing beyond standard Python.
Predictions advise people. They never change who gets a machine: the engine's rules do that.
"""

import json
import math
import os
from datetime import timedelta
from functools import lru_cache

from . import behaviour as B, config, engine, queries
from .db import parse, ts

MODEL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"]
PRIOR_RATE, PRIOR_WEIGHT = 0.45, 4  # what we assume about a student with little or no history
TIME_ITEMS = 40                     # 5 weekdays x 8 hours, followed by 6 labs


@lru_cache(maxsize=None)
def load(name):
    with open(os.path.join(MODEL_DIR, name + ".json")) as f:
        return json.load(f)


def available():
    return all(os.path.isfile(os.path.join(MODEL_DIR, n + ".json"))
               for n in ("no_show", "recommend", "demand", "students", "metrics"))


# ---------- Running an exported model ----------

def raw_score(m, x):
    if m["type"] == "linear":
        return m["bias"] + sum(c * v for c, v in zip(m["coef"], x))
    total = m["bias"]
    for t in m["trees"]:
        f, th, left, right = t["f"], t["t"], t["l"], t["r"]
        i = 0
        while left[i] != -1:
            i = left[i] if x[f[i]] <= th[i] else right[i]
        total += t["v"][i]
    return total


def predict(m, x):
    z = raw_score(m, x)
    if m["link"] == "logit":
        return 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))
    return math.exp(min(30.0, z)) if m["link"] == "exp" else z


# ---------- Features (shared with training, so both always agree) ----------

NO_SHOW_FEATURES = (["lead_log_hours", "past_bookings_log", "past_miss_rate", "last5_miss_rate", "rain_mm", "temp_c",
                     "exam_week", "hour"] + [f"day_{d}" for d in WEEKDAYS] + ["first_slot"])
FEATURE_GROUPS = {"lead_log_hours": "How far ahead it was booked", "past_bookings_log": "Past attendance",
                  "past_miss_rate": "Past attendance", "last5_miss_rate": "Past attendance", "rain_mm": "Weather",
                  "temp_c": "Weather", "exam_week": "Exam weeks", "hour": "Time of day", "first_slot": "Time of day",
                  **{f"day_{d}": "Day of the week" for d in WEEKDAYS}}


def smooth_rate(missed, n):
    return (missed + PRIOR_RATE * PRIOR_WEIGHT) / (n + PRIOR_WEIGHT)


def _feature_row(n, missed, recent, start, lead_hours, weather):
    wd = start.weekday()
    return ([math.log1p(max(0.0, lead_hours)), math.log1p(n), smooth_rate(missed, n), smooth_rate(sum(recent), len(recent)),
             weather["rain_mm"], weather["temp_c"], float(B.week_kind(start) in ("midterm", "final")), start.hour]
            + [float(wd == i) for i in range(5)] + [float(start.hour == 9)])


def no_show_features(past, start, lead_hours, weather):
    """past = 0/1 outcomes (1 = missed) already known when the booking was made."""
    return _feature_row(len(past), sum(past), past[-5:], start, lead_hours, weather)


def demand_features(start):
    w, k = B.semester_week(start), B.week_kind(start)
    return ([w, float(k == "break"), float(k == "midterm"), float(k == "final"), float(0 < w <= 2), start.hour]
            + [float(start.weekday() == i) for i in range(5)] + [float(start.hour == h) for h in B.HOURS])


def taste_vector(counts):
    """Scale time slots and labs separately so neither drowns the other."""
    out = []
    for part in (counts[:TIME_ITEMS], counts[TIME_ITEMS:]):
        root = [math.sqrt(c) for c in part]
        norm = math.sqrt(sum(c * c for c in root)) or 1.0
        out += [c / norm for c in root]
    return out


# ---------- A student's record: demo history + what really happened in this app ----------

def _record(conn, student_ids, now):
    base = load("students")
    out = {}
    for s in student_ids:
        p = base.get(s) or {"booked": 0, "missed": 0, "recent": [], "taste": {}}
        out[s] = {"booked": p["booked"], "missed": p["missed"], "recent": list(p["recent"]), "taste": dict(p["taste"])}
    ids = list(out)
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        for r in conn.execute(
                "SELECT b.student_id, b.status, b.machine_id, s.start_at FROM bookings b JOIN slots s ON s.id = b.slot_id "
                f"WHERE b.student_id IN ({','.join('?' * len(part))}) AND b.status IN ('CHECKED_IN','NO_SHOW') "
                "AND s.end_at <= ? ORDER BY s.start_at", (*part, ts(now))):
            rec, start = out[r["student_id"]], parse(r["start_at"])
            miss = int(r["status"] == "NO_SHOW")
            rec["booked"] += 1
            rec["missed"] += miss
            rec["recent"] = (rec["recent"] + [miss])[-5:]
            if not miss:
                lab = r["machine_id"].split("-")[0][1:]
                items = [_time_item(start)] + ([TIME_ITEMS + int(lab) - 1] if lab.isdigit() and int(lab) <= 6 else [])
                for item in items:
                    if item is not None:
                        rec["taste"][str(item)] = rec["taste"].get(str(item), 0) + 1
    return out


def _time_item(start):
    if start.weekday() > 4 or start.hour not in B.HOURS:
        return None
    return start.weekday() * 8 + start.hour - 9


# ---------- No-show risk ----------

def _risk(rec, start, booked_at, now):
    lead = max(0.0, (start - booked_at).total_seconds() / 3600)
    x = _feature_row(rec["booked"], rec["missed"], rec["recent"], start, lead, B.weather_outlook(start, now))
    return min(0.99, max(0.01, predict(load("no_show"), x)))


def risk_level(p):
    return "high" if p >= 0.6 else "medium" if p >= 0.4 else "low"


def _risk_reasons(rec, start, booked_at, now):
    why, rate = [], smooth_rate(rec["missed"], rec["booked"])
    if rate >= 0.5:
        why.append(f"missed {rec['missed']} of {rec['booked']} past bookings")
    elif rate <= 0.3:
        why.append(f"usually turns up ({rec['booked'] - rec['missed']} of {rec['booked']})")
    if (start - booked_at) > timedelta(hours=48):
        why.append(f"booked {(start - booked_at).days} days ahead")
    if B.weather_outlook(start, now)["rain_mm"] >= 10:
        why.append("rain expected")
    if start.hour == 9:
        why.append("first slot of the day")
    if start.weekday() == 4:
        why.append("Friday")
    return why or ["nothing unusual"]


def _waiting_risks(conn, slot, now):
    rows = conn.execute("SELECT student_id, machine_id, booked_at FROM bookings WHERE slot_id = ? AND status = 'BOOKED'",
                        (slot["id"],)).fetchall()
    recs, start = _record(conn, [r["student_id"] for r in rows], now), parse(slot["start_at"])
    return [(r, recs[r["student_id"]], _risk(recs[r["student_id"]], start, parse(r["booked_at"]), now)) for r in rows]


def slot_risks(conn, slot, now):
    """For lab assistants: every booking still waiting for check-in, riskiest first."""
    start = parse(slot["start_at"])
    items = [{"student_id": r["student_id"], "machine_id": r["machine_id"], "risk": round(p, 3), "level": risk_level(p),
              "why": _risk_reasons(rec, start, parse(r["booked_at"]), now)} for r, rec, p in _waiting_risks(conn, slot, now)]
    items.sort(key=lambda i: -i["risk"])
    exp = sum(i["risk"] for i in items)
    sd = math.sqrt(sum(i["risk"] * (1 - i["risk"]) for i in items))
    return {"bookings": items, "expected_no_shows": round(exp, 1),
            "range": [max(0, round(exp - 1.64 * sd)), min(len(items), round(exp + 1.64 * sd))],
            "weather": B.weather_outlook(start, now)}


def waitlist_chance(conn, slot, position, now):
    """Chance that at least `position` booked students miss the slot (normal approximation)."""
    ps = [p for _, _, p in _waiting_risks(conn, slot, now)]
    mean, var = sum(ps), sum(p * (1 - p) for p in ps)
    if position > len(ps):
        return {"chance": 0.0, "expected_no_shows": round(mean, 1)}
    z = (position - 0.5 - mean) / math.sqrt(max(var, 1e-9))
    return {"chance": round(0.5 * math.erfc(z / math.sqrt(2)), 3), "expected_no_shows": round(mean, 1)}


# ---------- Demand forecast ----------

def expected_requests(start):
    return max(0.0, predict(load("demand"), demand_features(start)))


def busy_level(requests, capacity):
    r = requests / capacity if capacity else 0
    return "full" if r >= 1 else "busy" if r >= 0.8 else "normal" if r >= 0.4 else "quiet"


def slot_outlook(start, booked, waiting, capacity):
    req = max(expected_requests(start), booked + waiting)
    return {"expected": round(req), "level": busy_level(req, capacity)}


def day_outlook(conn, day):
    cap = queries.machine_count(conn)
    out = []
    for s in conn.execute("SELECT id, start_at FROM slots WHERE substr(start_at, 1, 10) = ? ORDER BY start_at", (day,)).fetchall():
        booked = conn.execute("SELECT COUNT(*) FROM bookings WHERE slot_id = ? AND status IN ('BOOKED','CHECKED_IN')", (s["id"],)).fetchone()[0]
        waiting = conn.execute("SELECT COUNT(*) FROM waitlist WHERE slot_id = ? AND status = 'WAITING'", (s["id"],)).fetchone()[0]
        out.append({"slot_id": s["id"], "start_at": s["start_at"], "booked": booked, "waiting": waiting,
                    **slot_outlook(parse(s["start_at"]), booked, waiting, cap)})
    return out


def forecast(conn, now, weeks=12):
    cap = queries.machine_count(conn)
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for w in range(max(1, min(26, weeks))):
        first = monday + timedelta(weeks=w)
        grid = [[round(expected_requests(first + timedelta(days=d, hours=h))) for h in B.HOURS] for d in range(5)]
        flat = [v for row in grid for v in row]
        top = max(range(40), key=flat.__getitem__)
        over = sum(v >= cap for v in flat)
        share = sum(min(v, cap) for v in flat) / (cap * len(flat)) if cap else 0
        out.append({"start": ts(first)[:10], "semester_week": B.semester_week(first), "kind": B.week_kind(first),
                    "requests": sum(flat), "fill": round(100 * share, 1), "over_capacity_slots": over,
                    "unmet_requests": sum(max(0, v - cap) for v in flat),
                    "level": "peak" if over >= 15 else "busy" if over >= 5 else "quiet" if share < 0.4 else "normal",
                    "busiest": {"day": WEEKDAYS[top // 8], "hour": f"{B.HOURS[top % 8]:02d}:00", "requests": flat[top]},
                    "grid": grid})
    return {"capacity": cap, "hours": [f"{h:02d}:00" for h in B.HOURS], "days": WEEKDAYS, "weeks": out}


# ---------- Recommendations (collaborative filtering) ----------

def taste_scores(rec):
    """0-1 match for each time slot and each lab, learnt from students with similar habits."""
    m = load("recommend")
    if not rec["taste"]:
        return list(m["popular"][:TIME_ITEMS]), list(m["popular"][TIME_ITEMS:]), False
    x = taste_vector([rec["taste"].get(str(i), 0) for i in range(TIME_ITEMS + 6)])
    user = [sum(f * v for f, v in zip(row, x)) for row in m["factors"]]
    raw = [sum(u * row[i] for u, row in zip(user, m["factors"])) for i in range(TIME_ITEMS + 6)]

    def scale(v):
        lo, hi = min(v), max(v)
        return [(a - lo) / (hi - lo) if hi > lo else 0.5 for a in v]
    return scale(raw[:TIME_ITEMS]), scale(raw[TIME_ITEMS:]), True


@lru_cache(maxsize=64)
def _class_regulars(course, year):
    """For each weekly time slot, the classmates who came at least 3 times in the last 12 weeks of history."""
    out = [set() for _ in range(TIME_ITEMS)]
    for s, p in load("students").items():
        if B.cohort(s) == (course, year):
            for item, n in p["taste"].items():
                if int(item) < TIME_ITEMS and n >= 3:
                    out[int(item)].add(s)
    return out


DAY_NAMES = ["Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays"]
MIN_CLASSMATES = 3  # smaller groups are not mentioned, so nobody can be singled out


def _reasons(rec, student_id, start, booked_ids, match, personal, outlook, top_lab, cap, now):
    """Plain sentences for the student, strongest first. Every number is counted, none is made up here."""
    item, when = _time_item(start), f"{DAY_NAMES[start.weekday()]} at {start.hour:02d}:00"
    subj, mine = B.subject(student_id, start.weekday(), start.hour), rec["taste"].get(str(item), 0)
    course, year = B.cohort(student_id)
    regulars = len(_class_regulars(course, year)[item] - {student_id})
    going = sum(1 for s in booked_ids if s != student_id and B.cohort(s) == (course, year))
    out = []
    if mine >= 3:
        line = f"You usually study {subj} on {when}"
        out.append(line + (f", and so do {regulars} of your classmates." if regulars >= MIN_CLASSMATES else "."))
    elif regulars >= MIN_CLASSMATES:
        out.append(f"{regulars} of your classmates usually study {subj} on {when}.")
    elif personal and match >= 0.35:
        out.append("Students with habits like yours often pick this time.")
    elif not personal:
        out.append("A popular time with other students.")
    if going >= MIN_CLASSMATES:
        out.append(f"{going} classmates have already booked this slot.")
    kind = B.week_kind(start)
    if kind in ("midterm", "final"):
        out.append(f"It's {'mid-term' if kind == 'midterm' else 'final'} exam week, so machines go quickly.")
    out.append({"quiet": "Usually quiet, good for focused work.",
                "normal": f"Usually has room: about {outlook['expected']} students for {cap} machines.",
                "busy": "Gets busy, so book early.",
                "full": "Expected to fill up, so book now."}[outlook["level"]])
    if top_lab and rec["taste"].get(str(TIME_ITEMS + int(top_lab[3:]) - 1), 0) >= 3:
        out.append(f"Lab {top_lab[3:]} is one you use often.")
    if B.weather_outlook(start, now)["rain_mm"] >= 10:
        out.append("Rain expected, so leave a little early.")
    return out[:3]


def _varied(cands, rec, student_id, cap, now):
    """Three suggestions of different kinds: best match, with classmates, quiet. Different days, and
    different hours when possible. Each kind has its own reasons, and every number is counted."""
    course, year = B.cohort(student_id)
    regulars, picked = _class_regulars(course, year), []

    def facts(c):
        start = parse(c["start_at"])
        item = _time_item(start)
        return {"start": start, "mine": rec["taste"].get(str(item), 0), "regulars": len(regulars[item] - {student_id}),
                "going": sum(1 for s in c["booked_ids"] if s != student_id and B.cohort(s) == (course, year))}
    fs = {c["slot_id"]: facts(c) for c in cands}

    def choose(tag, key, ok=lambda c: True):
        days = {p["start_at"][:10] for p, _ in picked}
        hours = {p["start_at"][11:16] for p, _ in picked}
        pool = [c for c in cands if c["start_at"][:10] not in days and ok(c)]
        pool = [c for c in pool if c["start_at"][11:16] not in hours] or pool
        if pool:
            picked.append((min(pool, key=key), tag))
        return bool(pool)
    choose("Best match", lambda c: -c["score"])
    good = lambda c: c["match"] >= 0.3  # noqa: E731
    group = lambda c: max(fs[c["slot_id"]]["going"], fs[c["slot_id"]]["regulars"])  # noqa: E731
    choose("With classmates", lambda c: (-fs[c["slot_id"]]["going"], -fs[c["slot_id"]]["regulars"], -c["score"]),
           lambda c: good(c) and group(c) >= MIN_CLASSMATES)
    choose("Quiet pick", lambda c: (c["expected"], -c["score"]), good)
    while len(picked) < 3 and choose("Another option", lambda c: -c["score"]):
        pass

    quietest = min((c["expected"] for c, _ in picked), default=0)
    out = []
    for c, tag in picked:
        f, subj = fs[c["slot_id"]], c["subject"]
        day = DAY_NAMES[f["start"].weekday()]
        lab = c["labs"][0]["id"] if c["labs"] else None
        used_lab = lab and rec["taste"].get(str(TIME_ITEMS + int(lab[3:]) - 1), 0) >= 3
        if tag == "Best match":
            why = [f"You usually study {subj} at this time on {day}." if f["mine"] >= 3
                   else "Students with habits like yours often pick this time." if rec["taste"]
                   else "The most popular time that still has room."]
            why.append(f"You've come {f['mine']} times at this hour lately." if f["mine"] >= 3
                       else f"Lab {lab[3:]} is one you use often." if used_lab else f"Good for {subj}.")
        elif tag == "With classmates":
            why = []
            if f["going"] >= MIN_CLASSMATES:
                why.append(f"{f['going']} classmates have already booked this slot.")
            if f["regulars"] >= MIN_CLASSMATES:
                why.append(f"{f['regulars']} classmates usually work on {subj} then." if why
                           else f"{f['regulars']} classmates usually work on {subj} at this time.")
            if len(why) < 2:
                why.append("Handy for group work or asking a friend.")
        elif tag == "Quiet pick" and c["expected"] == quietest and c["level"] in ("quiet", "normal"):
            why = ["Usually quiet, good for focused work." if c["level"] == "quiet" else "The calmest of these three slots.",
                   f"About {c['expected']} students for {cap} machines."]
        else:
            why = [f"A good alternative for {subj}.", f"{c['free']} machines are free right now."]
        kind = B.week_kind(f["start"])
        if c["level"] in ("busy", "full"):
            why.append("Expected to fill up, so book now." if c["level"] == "full" else "Gets busy, so book early.")
        elif kind in ("midterm", "final"):
            why.append(f"{'Mid-term' if kind == 'midterm' else 'Final'} exam week, so machines go quickly.")
        elif B.weather_outlook(f["start"], now)["rain_mm"] >= 10:
            why.append("Rain expected, so leave a little early.")
        out.append({**c, "tag": tag, "why": why})
    return out


def slot_subjects(conn, slot):
    """For lab assistants: what the students in a slot are working on."""
    start, count, by_machine = parse(slot["start_at"]), {}, {}
    for r in conn.execute("SELECT student_id, machine_id FROM bookings WHERE slot_id = ? AND status IN ('BOOKED','CHECKED_IN')",
                          (slot["id"],)):
        subj = B.subject(r["student_id"], start.weekday(), start.hour)
        course, year = B.cohort(r["student_id"])
        count[subj] = count.get(subj, 0) + 1
        by_machine[r["machine_id"]] = {"subject": subj, "course": course, "year": year}
    return {"subjects": [{"name": k, "students": v} for k, v in sorted(count.items(), key=lambda x: (-x[1], x[0]))],
            "by_machine": by_machine}


def recommend(conn, student_id, now, days=7, top=3, day=None):
    """Open slots that suit this student, are likely to have room, and that they are likely to attend."""
    if not conn.execute("SELECT 1 FROM students WHERE id = ?", (student_id,)).fetchone():
        raise ValueError("Unknown student")
    rec = _record(conn, [student_id], now)[student_id]
    times, labs, personal = taste_scores(rec)
    cap = queries.machine_count(conn)
    lab_names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM labs")}
    sizes = dict(conn.execute("SELECT lab_id, COUNT(*) FROM machines WHERE active = 1 GROUP BY lab_id").fetchall())
    if day:
        where, args = "substr(s.start_at, 1, 10) = ? AND s.start_at > ?", (day, ts(now))
    else:
        where, args = "s.start_at > ? AND s.start_at <= ?", (ts(now), ts(now + timedelta(days=days)))
    slots = conn.execute(
        f"SELECT s.* FROM slots s WHERE {where} "
        "AND NOT EXISTS (SELECT 1 FROM bookings b WHERE b.slot_id = s.id AND b.student_id = ? AND b.status IN ('BOOKED','CHECKED_IN')) "
        "AND NOT EXISTS (SELECT 1 FROM waitlist w WHERE w.slot_id = s.id AND w.student_id = ? AND w.status = 'WAITING') "
        "ORDER BY s.start_at", (*args, student_id, student_id)).fetchall()
    cands = []
    for s in slots:
        start = parse(s["start_at"])
        item = _time_item(start)
        if item is None:
            continue
        taken = dict(conn.execute("SELECT m.lab_id, COUNT(*) FROM bookings b JOIN machines m ON m.id = b.machine_id "
                                  "WHERE b.slot_id = ? AND b.status IN ('BOOKED','CHECKED_IN') GROUP BY m.lab_id", (s["id"],)).fetchall())
        booked = sum(taken.values())
        if booked >= cap:
            continue
        out = slot_outlook(start, booked, 0, cap)
        risk = _risk(rec, start, now, now)
        room = max(0.0, 1 - out["expected"] / (1.5 * cap))
        free = {l: sizes.get(l, 0) - taken.get(l, 0) for l in lab_names}
        # Rank labs by taste, but only among those that still have machines
        ranked = sorted((l for l in free if free[l] > 0), key=lambda l: -(labs[int(l[3:]) - 1] if l[3:].isdigit() and int(l[3:]) <= 6 else 0))
        booked_ids = [r[0] for r in conn.execute("SELECT student_id FROM bookings WHERE slot_id = ? "
                                                 "AND status IN ('BOOKED','CHECKED_IN')", (s["id"],))]
        why = _reasons(rec, student_id, start, booked_ids, times[item], personal, out, ranked[0] if ranked else None, cap, now)
        cands.append({"slot_id": s["id"], "start_at": s["start_at"], "end_at": s["end_at"], "free": cap - booked,
                      "match": round(times[item], 3), "score": round(0.65 * times[item] + 0.20 * room + 0.15 * (1 - risk), 4),
                      "level": out["level"], "expected": out["expected"], "why": why, "booked_ids": booked_ids,
                      "subject": B.subject(student_id, start.weekday(), start.hour),
                      "labs": [{"id": l, "name": lab_names[l], "free": free[l]} for l in ranked[:3]]})
    cands.sort(key=lambda c: (-c["score"], c["start_at"]))
    picked = cands[:top] if day else _varied(cands, rec, student_id, cap, now)
    for c in picked:
        del c["booked_ids"]  # who booked is private; only counts leave this function
    return {"personal": personal, "recommendations": picked,
            "labs": [lab for lab, _ in sorted(((l, labs[int(l[3:]) - 1]) for l in lab_names if l[3:].isdigit() and int(l[3:]) <= 6),
                                              key=lambda x: -x[1])]}


def info():
    return load("metrics")
