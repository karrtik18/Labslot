# Deploy LabSlot on Railway

You need a GitHub account and a Railway account (https://railway.com). Railway is a paid service after
its trial, so check its current pricing first.

## 1. Put the code on GitHub

1. Unzip `labslot.zip` and open the `lab-booking-system` folder.
2. On https://github.com/new create a repository called `labslot`. Choose **Private**.
3. On the new repository page click **uploading an existing file**.
4. Select everything **inside** `lab-booking-system` and drag it in. Do not drag the outer folder:
   `Dockerfile` must be at the top level of the repository.
5. Wait for every file to finish, then click **Commit changes**.

Check: the repository's first page lists `Dockerfile`, `railway.json`, `run.py`, `labbook` and `web`.

## 2. Create the Railway project

1. In Railway choose **New Project**, then **Deploy from GitHub repo**, and pick `labslot`.
   If it isn't listed, let Railway access that repository when it asks.
2. The first build starts by itself. It uses the `Dockerfile`; there are no build commands to enter.

## 3. Add storage (do not skip)

Without this, **all bookings are deleted on every redeploy**.

1. On the project canvas, right-click the service and choose **Attach volume** (or press Ctrl+K and search "volume").
2. Set the mount path to exactly `/data`.

## 4. Add variables

Open the service, then **Variables**, and add:

| Name | Value |
|---|---|
| `ADMIN_TOKEN` | A long password you make up. Lab assistants type it once for the dashboard controls |
| `QR_SECRET` | Another long random text. Never change it later, or printed QR stickers stop working |

Outside India, also add `TZ` with your time zone, for example `Europe/London`.
Do not add `PORT`: Railway sets it.

To make a random value, run this on your computer:

    python -c "import secrets; print(secrets.token_urlsafe(24))"

## 5. Get the public address

1. Open the service, then **Settings > Networking**, and click **Generate Domain**.
2. If Railway asks for a port, use the one it suggests or the port shown in the deploy log.
3. Click **Deploy** (or **Redeploy**) so the volume, variables and address take effect.

## 6. Check it works

- `https://YOUR-ADDRESS/api/health` shows `"ok": true` and the correct local time.
- Book a slot as a student, click **Redeploy** in Railway, and check that the booking is still there.
- Open **Lab assistant**, click a machine and enter your `ADMIN_TOKEN`. Its QR code address should start with your Railway address.
- Open the site on your phone, scan a machine's QR code and allow the camera.

Print the QR stickers only after this step: they contain the site's address.

## If something goes wrong

| Problem | Fix |
|---|---|
| Build says no Dockerfile or no start command | The files are inside a subfolder on GitHub. Move them to the top level, or set **Settings > Root Directory** to that folder |
| Bookings vanish after a redeploy | The volume is missing or its mount path is not `/data` |
| Page says "Application failed to respond" | Look at the deploy log, and check that you did not add a `PORT` variable |
| Times are wrong | Set `TZ` |
| Admin password not accepted | Look for spaces around `ADMIN_TOKEN`. If it was never set, the deploy log shows a temporary one |

## Good to know

- Keep it at **one replica**. The database is a single file and can't be shared between copies.
- **Students have no login.** Anyone with the address can book as any student ID, and can see student names on the
  dashboard. That's fine for a demo. Add sign-in before real students use it.
- Student names, past attendance and subjects are invented demo data.
