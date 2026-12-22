"""
The randomised campus the ML models learn from. Standard library only, and fully deterministic:
the same date always has the same weather and the same student always has the same habits.

There is no real booking history yet, so everything here is INVENTED. The hidden habits
(`traits`) and the true no-show probability (`true_no_show`) are never shown to the models;
tools/train_models.py only lets them see what a real booking system would have recorded.
To go live: replace `weather` with a weather API and `semester_week` with the real calendar.
"""

import math
import random
from datetime import date, datetime, timedelta
from functools import lru_cache

SEMESTER_WEEKS = 24
MIDTERM_WEEKS = (8, 9)
FINAL_WEEKS = (22, 23, 24)
HOURS = list(range(9, 17))
WEATHER_HORIZON_DAYS = 7  # beyond this no forecast exists, so models get the monthly average


def _day(d):
    return d.date() if isinstance(d, datetime) else d


def _first_monday(year, month):
    d = date(year, month, 1)
    return d + timedelta(days=(7 - d.weekday()) % 7)


@lru_cache(maxsize=4096)
def _semester_week(d):
    starts = [_first_monday(y, m) for y in (d.year - 1, d.year) for m in (1, 7)]
    week = (d - max(s for s in starts if s <= d)).days // 7 + 1
    return week if week <= SEMESTER_WEEKS else 0


def semester_week(d):
    """1-24 in a semester (they start on the first Monday of January and July), 0 in the break."""
    return _semester_week(_day(d))


def week_kind(d):
    w = semester_week(d)
    return "break" if w == 0 else "midterm" if w in MIDTERM_WEEKS else "final" if w in FINAL_WEEKS else "normal"


# ---------- Weather (randomised) ----------

@lru_cache(maxsize=4096)
def _weather(d):
    r = random.Random(f"weather:{d.isoformat()}")
    wet = 0.60 if 7 <= d.month <= 9 else 0.18
    rain = round(min(80.0, r.expovariate(1 / 14)), 1) if r.random() < wet else 0.0
    temp = round(27 - 9 * math.cos((d.timetuple().tm_yday - 15) / 365 * 2 * math.pi) + r.gauss(0, 2.5), 1)
    return {"rain_mm": rain, "temp_c": temp}


def weather(d):
    return _weather(_day(d))


@lru_cache(maxsize=16)
def _climate(month):
    days = [_weather(date(2025, 1, 1) + timedelta(days=i)) for i in range(730)
            if (date(2025, 1, 1) + timedelta(days=i)).month == month]
    return {k: round(sum(x[k] for x in days) / len(days), 1) for k in ("rain_mm", "temp_c")}


def weather_outlook(d, today):
    """What could be known today: a forecast up to a week ahead, the monthly average after that."""
    d, today = _day(d), _day(today)
    return weather(d) if (d - today).days <= WEATHER_HORIZON_DAYS else _climate(d.month)


# ---------- Students' hidden habits ----------

@lru_cache(maxsize=25000)
def traits(student_id):
    r = random.Random(f"student:{student_id}")
    kind = r.choice(("early", "midday", "late"))
    centre = {"early": 9.7, "midday": 12.3, "late": 15.2}[kind] + r.gauss(0, 0.4)
    return {
        "unreliable": r.gauss(0, 0.95),                        # personal tendency to miss bookings
        "centre": centre,                                     # favourite hour
        "days": [math.exp(r.gauss(0, 0.55)) for _ in range(5)],
        "lab": r.randint(1, 6),
        "activity": math.exp(r.gauss(0, 0.35)),
    }


# ---------- Courses and subjects (invented; replace with the college's enrolment list and timetable) ----------

COURSES = {
    "Computer Science": [
        ["C Programming", "Digital Logic", "Discrete Maths", "Web Basics"],
        ["Data Structures", "Database Systems", "Computer Networks", "Java Programming"],
        ["Operating Systems", "Machine Learning", "Software Engineering", "Compiler Design"],
        ["Cloud Computing", "Deep Learning", "Cyber Security", "Final-Year Project"]],
    "Electronics": [
        ["C Programming", "Circuit Theory", "Engineering Maths", "Basic Electronics"],
        ["Signals and Systems", "Digital Electronics", "Microprocessors", "Network Analysis"],
        ["Embedded Systems", "VLSI Design", "Control Systems", "Digital Signal Processing"],
        ["Internet of Things", "Robotics", "Wireless Communication", "Final-Year Project"]],
    "Mechanical": [
        ["Engineering Drawing", "C Programming", "Engineering Maths", "Engineering Physics"],
        ["AutoCAD", "Thermodynamics", "Material Science", "Fluid Mechanics"],
        ["SolidWorks", "Machine Design", "MATLAB", "Heat Transfer"],
        ["Finite Element Analysis", "CAD/CAM", "Robotics", "Final-Year Project"]],
    "Data Science": [
        ["Python Programming", "Statistics", "Linear Algebra", "Spreadsheets"],
        ["R Programming", "Database Systems", "Data Visualisation", "Probability"],
        ["Machine Learning", "Big Data", "Data Mining", "Time Series"],
        ["Deep Learning", "Natural Language Processing", "MLOps", "Final-Year Project"]],
}


@lru_cache(maxsize=25000)
def cohort(student_id):
    """(course, year 1-4) of a student."""
    r = random.Random(f"course:{student_id}")
    return r.choice(sorted(COURSES)), r.randint(1, 4)


def subject(student_id, weekday, hour):
    """What this student's class works on at this time: two-hour blocks, the same for the whole class."""
    course, year = cohort(student_id)
    r = random.Random(f"timetable:{course}:{year}:{weekday}")
    blocks = r.sample(COURSES[course][year - 1], 4)
    return blocks[max(0, min(3, (hour - 9) // 2))]


def slot_preference(student_id, weekday, hour):
    t = traits(student_id)
    return t["activity"] * t["days"][min(weekday, 4)] * (0.08 + math.exp(-((hour - t["centre"]) / 1.7) ** 2))


def true_no_show(student_id, start, lead_hours):
    """The real chance this booking is missed. Hidden from the models."""
    w, hour, wd = weather(start), start.hour, start.weekday()
    z = -1.05 + traits(student_id)["unreliable"] + 0.22 * math.log1p(max(0.0, lead_hours))
    z += 0.45 * (hour == 9) + 0.20 * (wd == 0) + 0.35 * (wd == 4)
    z += min(1.1, w["rain_mm"] / 25) * (1.5 if lead_hours > 48 else 1.0)
    z += 0.6 * (wd == 4 and hour >= 15)
    z -= 0.55 * (week_kind(start) in ("midterm", "final"))
    return 1 / (1 + math.exp(-z))


def true_demand(start):
    """Mean number of booking requests for a slot. Hidden from the models."""
    hour = {9: 0.55, 10: 0.80, 11: 1.0, 12: 1.05, 13: 1.0, 14: 0.92, 15: 0.72, 16: 0.52}.get(start.hour, 0.5)
    wd = (1.0, 1.12, 1.08, 0.96, 0.76, 0.3, 0.3)[start.weekday()]
    k, w = week_kind(start), semester_week(start)
    season = {"break": 0.28, "midterm": 1.38, "final": 1.52}.get(k) or (0.72 if w <= 2 else 0.95 + 0.006 * w)
    return 222 * hour * wd * season
