#!/usr/bin/env python3
"""ZOOM Casilleros shipment tracker (pure Python stdlib, zero pip dependencies).

Checks https://casilleros.zoom.red/tracking-de-envios-personas/ for a guide number,
tracks changes against a local state.json file, detects arrival in Anzoátegui
(Barcelona / Puerto La Cruz / Lechería / etc.), and sends notifications via:
  - GitHub Actions outputs (for GitHub Issue email/push alerts)
  - ntfy.sh (free instant phone/desktop push, no account required)
  - Telegram Bot API
  - Discord Webhook
  - Local OS desktop notifications (macOS, Linux, Windows)
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

DEFAULT_GUIA = "1317051431"
DEFAULT_TIPO_CONSULTA = "1"
BASE_URL = "https://casilleros.zoom.red/tracking-de-envios-personas/"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

# Keywords checked ONLY against tracking events (location, office, status),
# never against the shipment's DESTINO header field.
ANZOATEGUI_KEYWORDS = (
    "ANZOATEGUI",
    "BARCELONA",
    "PUERTO LA CRUZ",
    "PTO LA CRUZ",
    "PTO. LA CRUZ",
    "LECHERIA",
    "GUANTA",
    "EL TIGRE",
    "ANACO",
    "CANTAURA",
    "CLARINES",
    "PARIAGUAN",
)


def normalize_text(value: str) -> str:
    """Strip accents, collapse whitespace, and uppercase for reliable matching."""
    cleaned = " ".join(value.split())
    decomposed = unicodedata.normalize("NFKD", cleaned)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return ascii_only.upper()


def clean_whitespace(value: str) -> str:
    return " ".join(value.split()).strip()


class ZoomTrackingParser(HTMLParser):
    """Parses the server-rendered ZOOM tracking HTML tables."""

    def __init__(self) -> None:
        super().__init__()
        self.summary: dict[str, str] = {}
        self.events: list[dict[str, Any]] = []

        self._in_resumen_table = False
        self._in_detalle_div = False
        self._detalle_div_depth = 0
        self._in_detalle_table = False

        self._in_tr = False
        self._current_row_cells: list[tuple[str, str]] = []
        self._in_cell = False
        self._current_cell_class = ""
        self._current_cell_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        cls = attr_map.get("class", "")
        classes = set(cls.split())

        if tag == "table" and "zappi-trk-resumen" in classes:
            self._in_resumen_table = True
            return

        if tag == "div" and "zappi-trk-estados-tabla" in classes:
            self._in_detalle_div = True
            self._detalle_div_depth = 1
            return

        if self._in_detalle_div:
            if tag == "div":
                self._detalle_div_depth += 1
            elif tag == "table":
                self._in_detalle_table = True

        if (self._in_resumen_table or self._in_detalle_table) and tag == "tr":
            self._in_tr = True
            self._current_row_cells = []
            return

        if self._in_tr and tag in ("td", "th"):
            self._in_cell = True
            self._current_cell_class = cls
            self._current_cell_chunks = []

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._current_cell_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._in_cell and tag in ("td", "th"):
            text = clean_whitespace("".join(self._current_cell_chunks))
            self._current_row_cells.append((self._current_cell_class, text))
            self._in_cell = False
            self._current_cell_chunks = []
            return

        if self._in_tr and tag == "tr":
            self._flush_row()
            self._in_tr = False
            self._current_row_cells = []
            return

        if tag == "table":
            if self._in_resumen_table:
                self._in_resumen_table = False
            if self._in_detalle_table:
                self._in_detalle_table = False
            return

        if self._in_detalle_div and tag == "div":
            self._detalle_div_depth -= 1
            if self._detalle_div_depth <= 0:
                self._in_detalle_div = False
                self._in_detalle_table = False

    def _flush_row(self) -> None:
        if not self._current_row_cells:
            return

        if self._in_resumen_table and len(self._current_row_cells) >= 2:
            key = self._current_row_cells[0][1].rstrip(":").strip()
            val = self._current_row_cells[1][1].strip()
            if key:
                self.summary[key] = val

        elif self._in_detalle_table and len(self._current_row_cells) >= 6:
            # Skip header row (#, Fecha, Hora, Estatus, Ubicación, Oficina)
            first_val = self._current_row_cells[0][1]
            if not first_val.isdigit():
                return
            self.events.append(
                {
                    "num": int(first_val),
                    "fecha": self._current_row_cells[1][1],
                    "hora": self._current_row_cells[2][1],
                    "estatus": self._current_row_cells[3][1],
                    "ubicacion": self._current_row_cells[4][1],
                    "oficina": self._current_row_cells[5][1],
                }
            )


def build_tracking_url(
    guia: str,
    tipo_consulta: str = DEFAULT_TIPO_CONSULTA,
    cache_bust: int | None = None,
) -> str:
    params: dict[str, Any] = {"nro-guia": guia, "tipo-consulta": tipo_consulta}
    if cache_bust is not None:
        params["_"] = cache_bust
    query = urllib.parse.urlencode(params)
    return f"{BASE_URL}?{query}"


def fetch_tracking(guia: str, tipo_consulta: str = DEFAULT_TIPO_CONSULTA, timeout: int = 30) -> dict[str, Any]:
    ts = int(time.time())
    url = build_tracking_url(guia, tipo_consulta, cache_bust=ts)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "es-VE,es;q=0.9,en;q=0.8",
            "Cache-Control": "no-cache, no-store, max-age=0",
            "Pragma": "no-cache",
        },
    )

    last_err: Exception | None = None
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                html = resp.read().decode("utf-8", errors="replace")
            break
        except (urllib.error.URLError, TimeoutError) as exc:
            last_err = exc
            if attempt < 3:
                time.sleep(attempt * 3)
    else:
        raise RuntimeError(f"Failed to fetch tracking page after 3 attempts: {last_err}")

    parser = ZoomTrackingParser()
    parser.feed(html)

    if not parser.events and not parser.summary:
        raise RuntimeError(
            "Could not parse tracking data from ZOOM page. "
            "The site may be temporarily unavailable or its HTML structure changed."
        )

    events = sorted(parser.events, key=lambda e: e["num"], reverse=True)
    arrived_events = [e for e in events if is_anzoategui_event(e)]

    return {
        "guia": guia,
        "url": url,
        "checked_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "summary": parser.summary,
        "events": events,
        "latest_event": events[0] if events else None,
        "arrived_anzoategui": bool(arrived_events),
        "arrived_events": arrived_events,
    }


def is_anzoategui_event(event: dict[str, Any]) -> bool:
    haystack = " | ".join(
        normalize_text(str(event.get(field, "")))
        for field in ("ubicacion", "oficina", "estatus")
    )
    return any(keyword in haystack for keyword in ANZOATEGUI_KEYWORDS)


def event_signature(event: dict[str, Any]) -> str:
    return "|".join(
        str(event.get(k, "")).strip()
        for k in ("num", "fecha", "hora", "estatus", "ubicacion", "oficina")
    )


def load_state(state_path: Path) -> dict[str, Any] | None:
    if not state_path.exists():
        return None
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[warn] Could not read {state_path}: {exc}", file=sys.stderr)
        return None


def save_state(state_path: Path, data: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def diff_events(previous: dict[str, Any] | None, current: dict[str, Any]) -> list[dict[str, Any]]:
    if not previous:
        return []
    prev_sigs = {event_signature(e) for e in previous.get("events", [])}
    return [e for e in current.get("events", []) if event_signature(e) not in prev_sigs]


def format_event_line(e: dict[str, Any]) -> str:
    return (
        f"#{e['num']} | {e['fecha']} {e['hora']} | "
        f"{e['estatus']} | {e['ubicacion']} ({e['oficina']})"
    )


def build_notification_content(
    current: dict[str, Any],
    new_events: list[dict[str, Any]],
    newly_arrived: bool,
    force: bool = False,
) -> tuple[str, str, str]:
    """Returns (title, short_text, markdown_body)."""
    guia = current["guia"]
    latest = current.get("latest_event")
    arrived = current["arrived_anzoategui"]

    if newly_arrived or (arrived and force):
        title = f"ARRIVED IN ANZOATEGUI: Laptop ZOOM #{guia}"
    elif arrived:
        title = f"Update (Anzoategui): Laptop ZOOM #{guia}"
    elif new_events:
        latest_status = latest["estatus"] if latest else "New update"
        latest_city = latest["ubicacion"] if latest else ""
        title = f"ZOOM #{guia} Update: {latest_status} ({latest_city})"
    else:
        title = f"ZOOM #{guia} Status Check"

    short_lines = [title]
    if latest:
        short_lines.append(f"Latest: {format_event_line(latest)}")
    short_lines.append(f"Arrived in Anzoategui: {'YES' if arrived else 'NO'}")
    short_lines.append(f"Link: {current['url']}")
    short_text = "\n".join(short_lines)

    md_lines = [
        f"### {title}",
        "",
        f"- **Guide:** `{guia}` ([View on ZOOM]({current['url']}))",
        f"- **Arrived in Anzoátegui:** **{'YES' if arrived else 'Not yet'}**",
        f"- **Checked (UTC):** `{current['checked_at_utc']}`",
    ]
    if current.get("summary"):
        origen = current["summary"].get("ORIGEN", "")
        destino = current["summary"].get("DESTINO", "")
        if origen or destino:
            md_lines.append(f"- **Route:** `{origen}` -> `{destino}`")

    if new_events:
        md_lines.extend(["", "#### New Events Detected"])
        for ev in new_events:
            md_lines.append(f"- `{format_event_line(ev)}`")

    md_lines.extend(
        [
            "",
            "#### Recent Tracking History",
            "| # | Fecha | Hora | Estatus | Ubicación | Oficina |",
            "|---|---|---|---|---|---|",
        ]
    )
    for ev in current.get("events", [])[:10]:
        md_lines.append(
            f"| {ev['num']} | {ev['fecha']} | {ev['hora']} | "
            f"{ev['estatus']} | {ev['ubicacion']} | {ev['oficina']} |"
        )

    return title, short_text, "\n".join(md_lines)


def send_ntfy(topic: str, title: str, message: str, url: str, urgent: bool = False) -> None:
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    endpoint = f"{server}/{urllib.parse.quote(topic.strip(), safe='')}"
    req = urllib.request.Request(
        endpoint,
        data=message.encode("utf-8"),
        method="POST",
        headers={
            "Title": title,
            "Priority": "high" if urgent else "default",
            "Tags": "package,tada" if urgent else "package",
            "Click": url,
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"ntfy returned HTTP {resp.status}")
    print(f"[notify] Sent ntfy notification to {endpoint}")


def send_telegram(bot_token: str, chat_id: str, message: str) -> None:
    endpoint = f"https://api.telegram.org/bot{bot_token.strip()}/sendMessage"
    payload = json.dumps({"chat_id": chat_id.strip(), "text": message}).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"Telegram returned HTTP {resp.status}")
    print("[notify] Sent Telegram notification")


def send_discord(webhook_url: str, message: str) -> None:
    payload = json.dumps({"content": message[:1990]}).encode("utf-8")
    req = urllib.request.Request(
        webhook_url.strip(),
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"Discord webhook returned HTTP {resp.status}")
    print("[notify] Sent Discord webhook notification")


def send_desktop_notification(title: str, message: str) -> None:
    system = platform.system()
    try:
        if system == "Darwin":
            safe_title = title.replace('"', '\\"')
            safe_msg = message.replace('"', '\\"').replace("\n", " | ")
            subprocess.run(
                ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}"'],
                check=False,
            )
        elif system == "Linux":
            subprocess.run(["notify-send", title, message], check=False)
        elif system == "Windows":
            ps_title = title.replace("'", "''")
            ps_msg = message.replace("'", "''").replace("\n", " | ")
            ps_script = (
                "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
                "ContentType = WindowsRuntime] > $null; "
                "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
                "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
                "$nodes = $t.GetElementsByTagName('text'); "
                f"$nodes.Item(0).AppendChild($t.CreateTextNode('{ps_title}')) > $null; "
                f"$nodes.Item(1).AppendChild($t.CreateTextNode('{ps_msg}')) > $null; "
                "$n = [Windows.UI.Notifications.ToastNotification]::new($t); "
                "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('ZOOM Tracker').Show($n)"
            )
            subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], check=False)
    except Exception as exc:
        print(f"[warn] Desktop notification failed: {exc}", file=sys.stderr)


def write_github_outputs(
    output_path: Path,
    values: dict[str, str],
) -> None:
    with output_path.open("a", encoding="utf-8") as fh:
        for key, val in values.items():
            fh.write(f"{key}={val}\n")


def run_check(args: argparse.Namespace) -> int:
    state_path = Path(args.state_file)
    previous = load_state(state_path)
    current = fetch_tracking(args.guia, args.tipo_consulta)

    new_events = diff_events(previous, current)
    prev_arrived = bool(previous.get("arrived_anzoategui")) if previous else False
    arrived = current["arrived_anzoategui"]
    newly_arrived = arrived and not prev_arrived
    is_first_run = previous is None
    has_changes = bool(new_events) or newly_arrived

    should_notify = (
        args.force_notify
        or newly_arrived
        or (bool(new_events) and not args.only_on_arrival)
    )

    latest = current.get("latest_event")
    print(f"Guide: {current['guia']} | Checked: {current['checked_at_utc']}")
    print(f"Arrived in Anzoategui: {'YES' if arrived else 'NO'}")
    if latest:
        print(f"Latest event: {format_event_line(latest)}")
    if is_first_run:
        print(f"Initialized state with {len(current['events'])} existing event(s).")
    elif new_events:
        print(f"NEW EVENTS ({len(new_events)}):")
        for ev in new_events:
            print(f"  + {format_event_line(ev)}")
    else:
        print("No new tracking events since last check.")

    title, short_text, md_body = build_notification_content(
        current=current,
        new_events=new_events,
        newly_arrived=newly_arrived,
        force=args.force_notify,
    )

    if should_notify:
        ntfy_topic = args.ntfy_topic or os.environ.get("NTFY_TOPIC", "")
        if ntfy_topic:
            send_ntfy(ntfy_topic, title, short_text, current["url"], urgent=arrived)

        tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "")
        if tg_token and tg_chat:
            send_telegram(tg_token, tg_chat, short_text)

        discord_url = os.environ.get("DISCORD_WEBHOOK_URL", "")
        if discord_url:
            send_discord(discord_url, short_text)

        if args.desktop_notify:
            send_desktop_notification(title, short_text)

    if not args.no_save and (is_first_run or has_changes):
        save_state(state_path, current)
        print(f"Saved updated state to {state_path}")

    if args.body_out:
        Path(args.body_out).write_text(md_body + "\n", encoding="utf-8")

    gh_output = os.environ.get("GITHUB_OUTPUT")
    if args.github_output and gh_output:
        write_github_outputs(
            Path(gh_output),
            {
                "should_notify": "true" if should_notify else "false",
                "has_changes": "true" if (is_first_run or has_changes) else "false",
                "arrived": "true" if arrived else "false",
                "newly_arrived": "true" if newly_arrived else "false",
                "issue_title": title.replace("\n", " "),
            },
        )

    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Monitor ZOOM Casilleros shipment and alert when it updates or arrives in Anzoátegui."
    )
    parser.add_argument("--guia", default=os.environ.get("ZOOM_GUIA", DEFAULT_GUIA))
    parser.add_argument("--tipo-consulta", default=DEFAULT_TIPO_CONSULTA)
    parser.add_argument("--state-file", default="state.json", help="Path to state JSON file.")
    parser.add_argument("--no-save", action="store_true", help="Do not write state.json.")
    parser.add_argument(
        "--only-on-arrival",
        action="store_true",
        help="Only send alerts when the package arrives in Anzoátegui (ignore intermediate Caracas updates).",
    )
    parser.add_argument(
        "--force-notify",
        action="store_true",
        help="Send a test notification even if there are no new events.",
    )
    parser.add_argument("--ntfy-topic", default="", help="Optional ntfy.sh topic for push alerts.")
    parser.add_argument(
        "--desktop-notify",
        action="store_true",
        help="Show a local OS desktop notification when an update/arrival occurs.",
    )
    parser.add_argument("--body-out", default="", help="Write Markdown notification body to this file.")
    parser.add_argument("--github-output", action="store_true", help="Emit outputs to $GITHUB_OUTPUT.")
    parser.add_argument("--watch", action="store_true", help="Keep running in a loop on your machine.")
    parser.add_argument(
        "--interval-hours",
        type=float,
        default=1.0,
        help="Hours between checks when using --watch (default: 1).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.watch:
        return run_check(args)

    interval_sec = max(60, int(args.interval_hours * 3600))
    print(f"Watching ZOOM guide {args.guia} every {args.interval_hours:g} hour(s). Press Ctrl+C to stop.")
    while True:
        try:
            run_check(args)
        except Exception as exc:
            print(f"[error] Check failed: {exc}", file=sys.stderr)
        next_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"Sleeping {args.interval_hours:g}h (last check at {next_time})...\n")
        try:
            time.sleep(interval_sec)
        except KeyboardInterrupt:
            print("\nStopped.")
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
