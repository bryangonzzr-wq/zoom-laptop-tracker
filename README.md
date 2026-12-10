# ZOOM Laptop Tracker (`#1317051431`)

Automated tracker for ZOOM Casilleros guide `1317051431` (`MIAMI` -> `BARCELONA`, Anzoátegui).

- **Zero pip dependencies** (uses Python 3 standard library only).
- **Runs every 5 hours in the cloud** via GitHub Actions (`.github/workflows/zoom-tracker.yml`).
- **Also runs locally** on macOS, Linux, or Windows (`track_zoom.py`).
- **Detects both** any new tracking event **and** arrival in Anzoátegui (`BARCELONA`, `PUERTO LA CRUZ`, `LECHERIA`, `GUANTA`, `EL TIGRE`, `ANACO`, `ANZOATEGUI`, etc.).

---

## 1. GitHub Actions Setup (Cloud, Free, Every 5 Hours)

Once this folder is pushed to a GitHub repository (private or public):

1. **GitHub Issue alerts work automatically** (no secrets required):
   - When a new event appears, the workflow posts a comment (mentioning `@your-username`) on an open tracking issue.
   - When the package arrives in **Anzoátegui / Barcelona**, it opens a brand-new `ARRIVED IN ANZOATEGUI: Laptop ZOOM #1317051431` issue so GitHub emails / pushes you immediately.
   - Make sure your GitHub notification settings send emails/mobile pushes for mentions & issues (`https://github.com/settings/notifications`).
2. **Test it right away:**
   - Go to **Actions → ZOOM Laptop Tracker (Anzoátegui) → Run workflow** and check **"Send a test notification even if there are no new events"**.
3. **Optional instant phone push alerts (Repository Settings → Secrets and variables → Actions):**
   - **ntfy.sh (easiest, free, no account):** Install the `ntfy` app on iOS/Android, subscribe to a unique private topic name (e.g. `bryan-zoom-laptop-9x4k2`), and add secret `NTFY_TOPIC` = `bryan-zoom-laptop-9x4k2`.
   - **Telegram:** Add secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
   - **Discord:** Add secret `DISCORD_WEBHOOK_URL`.

> Note: `state.json` is pre-seeded with the 9 events through `08/12/26 16:11` (`VALIJA LIBERADA DE ADUANA` in Caracas), so you will only be alerted on **new** updates going forward.

---

## 2. Run on Your Own Machine

Requires **Python 3.10+** (no `pip install` needed).

### Quick one-time check
```bash
python3 track_zoom.py
```

### Keep running every 5 hours in a terminal (with desktop notifications)
```bash
python3 track_zoom.py --watch --interval-hours 5 --desktop-notify
```

With optional `ntfy.sh` phone push as well:
```bash
python3 track_zoom.py --watch --interval-hours 5 --desktop-notify --ntfy-topic your-secret-topic
```

Only alert when it actually reaches Anzoátegui (skip intermediate Caracas scans):
```bash
python3 track_zoom.py --watch --interval-hours 5 --desktop-notify --only-on-arrival
```

### Background schedule with `cron` (Linux / macOS)
Run `crontab -e` and add (replace `/path/to/zoom-tracker`):
```cron
0 */5 * * * cd /path/to/zoom-tracker && /usr/bin/python3 track_zoom.py --desktop-notify >> tracker.log 2>&1
```

### Background schedule on Windows (Task Scheduler)
1. Open **Task Scheduler → Create Basic Task**.
2. Name it `ZOOM Laptop Tracker`, choose **Daily**, then in **Properties → Triggers → Edit**, check **Repeat task every: 5 hours** (indefinitely).
3. Action: **Start a program**
   - Program: `python`
   - Arguments: `track_zoom.py --desktop-notify`
   - Start in: `C:\path\to\zoom-tracker`
