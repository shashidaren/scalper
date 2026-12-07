"""Telegram notifications (standard library only).

Credentials come from the environment or from a `.env` file in the repo
root (gitignored):

    TELEGRAM_BOT_TOKEN=123456:ABC...
    TELEGRAM_CHAT_ID=123456789
    TELEGRAM_TIMEZONE=Asia/Kuala_Lumpur      # for timestamps in messages

With no token/chat id everything is a silent no-op — the bot never fails
because Telegram is not configured.  Test by hand:

    python3 -m gold_bot.notify --test
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
API = "https://api.telegram.org/bot{token}/{method}"


def load_env(path: Path = ENV_FILE) -> dict:
    """KEY=VALUE lines (quotes optional, # comments) -> dict; also exported
    into os.environ without overriding what is already set."""
    out: dict[str, str] = {}
    try:
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().split(" #")[0].strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            out[k] = v
            os.environ.setdefault(k, v)
    except OSError:
        pass
    return out


class Telegram:
    def __init__(self, token: str | None = None, chat_id: str | None = None,
                 tz: str | None = None, timeout: float = 10.0):
        load_env()
        self.token = (token or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
        self.chat_id = (chat_id or os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
        tzname = tz or os.environ.get("TELEGRAM_TIMEZONE") or "UTC"
        try:
            self.tz = ZoneInfo(tzname)
        except (ZoneInfoNotFoundError, ValueError):
            self.tz = timezone.utc
        self.tzname = tzname
        self.timeout = timeout
        self.sent = 0
        self.last_error: str | None = None
        self.last_sent: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def stamp(self, t: datetime | None = None) -> str:
        """A UTC-naive bar time (or now) rendered in the configured zone."""
        t = t or datetime.now(timezone.utc)
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return t.astimezone(self.tz).strftime("%d %b %H:%M") + f" {self.tz.key if hasattr(self.tz, 'key') else self.tzname}"

    def send(self, text: str, silent: bool = False) -> bool:
        if not self.enabled:
            return False
        body = urllib.parse.urlencode({
            "chat_id": self.chat_id, "text": text, "parse_mode": "HTML",
            "disable_web_page_preview": "true",
            "disable_notification": "true" if silent else "false",
        }).encode()
        req = urllib.request.Request(
            API.format(token=self.token, method="sendMessage"), data=body)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                ok = json.loads(r.read().decode()).get("ok", False)
        except urllib.error.HTTPError as e:
            try:
                desc = json.loads(e.read().decode()).get("description", "")
            except Exception:
                desc = ""
            self.last_error = f"HTTP {e.code} {desc}".strip()
            return False
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            self.last_error = str(e)
            return False
        if ok:
            self.sent += 1
            self.last_error = None
            self.last_sent = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return bool(ok)

    def status(self) -> dict:
        return {"enabled": self.enabled, "chat_id_set": bool(self.chat_id),
                "token_set": bool(self.token), "timezone": self.tzname,
                "sent": self.sent, "last_sent": self.last_sent,
                "last_error": self.last_error}


def main() -> None:
    tg = Telegram()
    if "--test" in sys.argv:
        if not tg.enabled:
            raise SystemExit("Telegram not configured: set TELEGRAM_BOT_TOKEN and "
                             f"TELEGRAM_CHAT_ID in the environment or {ENV_FILE}")
        ok = tg.send("✅ <b>Gold bot</b> — Telegram alerts are connected.\n"
                     f"{tg.stamp()}")
        print("sent" if ok else f"FAILED: {tg.last_error}")
        raise SystemExit(0 if ok else 1)
    print(json.dumps(tg.status(), indent=1))


if __name__ == "__main__":
    main()
