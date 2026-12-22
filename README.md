<div align="center">

<img src="web/illustrations/A02-isometric-lab.svg" alt="Illustration of a computer lab" width="300">

# LabSlot

### Smart booking for shared computer labs

Book a machine, scan its QR code when you arrive, and never lose a seat to someone who didn't show up.

[![Live demo](https://img.shields.io/badge/Live_demo-open-27B7B0?style=for-the-badge)](https://labslot-production-e49ee816.up.railway.app)
[![How to run](https://img.shields.io/badge/Run_it-one_command-172B49?style=for-the-badge)](#run-it-yourself)

![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)
![JavaScript](https://img.shields.io/badge/JavaScript-no_framework-F7DF1E?logo=javascript&logoColor=black)
![SQLite](https://img.shields.io/badge/SQLite-database-003B57?logo=sqlite&logoColor=white)
![scikit-learn](https://img.shields.io/badge/scikit--learn-training-F7931E?logo=scikitlearn&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)

</div>

![LabSlot home page](docs/images/home.png)

## The problem

Shared labs look full on paper while machines sit empty. Students reserve a seat and don't turn up, and
others who need it are told there's no room.

**LabSlot ties a seat to being there.** You book a slot, then scan the QR code on your machine. If you haven't
checked in 5 minutes after the start and someone is waiting, the machine goes to them automatically.

It is built around a campus with **6 labs, 240 machines and 2,000 students**.

## How it works

```mermaid
flowchart TB
    A([Student picks a slot]) --> B{Machine free?}
    B -- Yes --> C[Machine booked]
    B -- No --> D[Joins the waitlist]
    C --> E{Checked in by QR<br/>within 5 minutes?}
    E -- Yes --> F([Session starts])
    E -- No --> G{Anyone waiting?}
    G -- No --> I([Seat kept for a late arrival])
    G -- Yes --> H([Next student gets the machine<br/>and a fresh 5 minutes])
```

## Features

### For students

- **Quick booking:** choose a day, time and lab, and get a specific machine.
- **Personal suggestions:** a best match, a slot with classmates and a quiet pick, each with its reason.
- **QR check-in:** scan with the camera or upload a photo.
- **Fair waitlist:** earliest request first, and past no-shows move you back.

![Booking page with three suggested slots](docs/images/student.png)

### For lab assistants

- **Live dashboard:** see which of the 240 machines are free, booked, late or in use.
- **QR stickers:** print or download a signed code for every machine.
- **Demo controls:** fill a day with simulated students and fast-forward the clock.

![Live dashboard of all six labs](docs/images/dashboard.png)

### Predictions

- **No-shows:** which bookings are likely to be missed.
- **Busy weeks:** expected demand for the next 12 weeks, with exam weeks marked.
- **Slot suggestions:** collaborative filtering, the idea behind film recommendations.

![Demand forecast for the next 12 weeks](docs/images/forecast.png)

## Results

There are no real users yet, so these come from a simulation and randomised data. They show that the method
works, not how real students behave.

| What was measured | Baseline | LabSlot |
|---|---|---|
| Machine use over a simulated 4 weeks | 43.1% (manual system) | **50.1%** |
| No-show prediction, correct on unseen weeks | 55.5% (always guess the average) | **68.1%** |
| Right slot among the top 5 suggestions | 15.6% (most popular slots) | **30.2%** |

## Run it yourself

You only need [Python 3.12 or newer](https://www.python.org/downloads/). There is nothing to install.

```bash
git clone https://github.com/karrtik18/Labslot.git
cd Labslot
python run.py
```

Open **http://127.0.0.1:8000**. The database is created on first start.

**See a busy lab in a minute:**

1. Open **Lab assistant**.
2. Click **Seed random demand for this day**.
3. Click **Next slot**, then set Auto-play to **1 min / s**.
4. Watch students check in and unclaimed machines move to the waitlist.

On a day when the labs have closed, choose the next working day under **Showing**, and use **Jump to** to go there.

## Under the hood

```mermaid
flowchart TB
    W[Website<br/>JavaScript] -->|JSON API| S[Python server]
    Q[QR scanner<br/>JavaScript] -->|signed code| S
    S --> E[Booking engine]
    S --> M[Predictions<br/>plain Python]
    E --> D[(SQLite)]
    M --> D
    T[Training<br/>scikit-learn] -.->|models as JSON| M
```

| Decision | Why |
|---|---|
| **Database rules prevent double-booking** | Unique indexes and write transactions refuse a clash even when two students click together |
| **QR codes are signed (HMAC)** | A code for a machine can't be invented or edited |
| **Models are trained offline and saved as JSON** | The running app needs no third-party Python packages |
| **Predictions only advise** | They never decide who gets a machine |

<details>
<summary><b>Project structure</b></summary>

```
run.py            starts the server
labbook/          booking engine, API, QR codes, simulation, predictions
web/              website, QR scanner, illustrations
tests/            68 automated tests
tools/            model training, load test, sample bookings
docs/             technical guide and screenshots
```

</details>

## Tests

```bash
python -m unittest discover tests
```

68 tests cover the booking rules, the API, check-in, QR codes and predictions. The QR scanner tests also need Node.js
and are skipped without it.

## Deploy

The included `Dockerfile` works on any container host. It needs a storage volume at `/data`, and `ADMIN_TOKEN` set to a
strong password. For step-by-step instructions, see [Deploy on Railway](DEPLOY-RAILWAY.md).

## Limits and next steps

- **No student sign-in yet.** Anyone can book with any student ID, so this is a demo, not ready for a real campus.
- **No notifications.** Students see waitlist changes only on the site.
- **One server.** SQLite suits a single server; PostgreSQL would be the next step for more.
- **Invented data.** Student names, subjects and history are made up. Real use needs real booking records.

## Learn more

- [Technical guide](docs/TECHNICAL.md): rules, API behaviour, models, settings
- [Deploy on Railway](DEPLOY-RAILWAY.md): from GitHub to a live address
