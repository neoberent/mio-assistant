"""Orbit, the user's download manager: what's downloading, pause/resume, add a link, and what Orbit's checks
found on the latest file (virus scan, publisher signature, duplicate). Everything goes through Orbit's own CLI
(`orbit status/list/add/pause/resume --json`, a socket only the user can reach), so it costs no tokens."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

NOT_RUNNING = "Orbit isn't running."
ACTIVE = {"Downloading", "Connecting", "Queued"}


def available() -> bool:
    return bool(_binary())


def _binary() -> str | None:
    return shutil.which("orbit") or next((str(p) for p in (Path.home() / ".local/lib/orbit/orbit",
                                                          Path("/usr/bin/orbit")) if p.exists()), None)


async def run(*args: str, timeout: float = 15) -> tuple[bool, object]:
    """Runs `orbit <args> --json`. (ok, parsed JSON) or (False, error text)."""
    from .tools import sh

    exe = _binary()
    if not exe:
        return False, "Orbit isn't installed."
    code, out = await sh(exe, *args, "--json", timeout=timeout)
    if code != 0:
        if re.search(r"isn'?t running|not running|couldn'?t reach|no such file|connection refused", out, re.I):
            return False, NOT_RUNNING
        return False, out.strip().splitlines()[-1] if out.strip() else f"orbit {args[0]} failed"
    try:
        return True, json.loads(out)
    except json.JSONDecodeError:
        return True, out.strip()


def size(n: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("bytes", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def rate(n: float) -> str:
    return size(n) + "/s"


def duration(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return "under a minute"
    if s < 3600:
        m = round(s / 60)
        return f"{m} minute{'s' if m != 1 else ''}"
    h, m = divmod(round(s / 60), 60)
    return f"{h} hour{'s' if h != 1 else ''}" + (f" {m} minutes" if m else "")


def name_of(task: dict) -> str:
    """A name that reads well out loud: 'ubuntu-24.04-desktop-amd64.iso' → 'ubuntu 24.04 desktop amd64'."""
    n = task.get("name") or Path(task.get("path") or "").name or "a download"
    n = re.sub(r"\.(iso|zip|7z|tar\.\w+|tgz|gz|xz|zst|exe|msi|appimage|deb|rpm|mp4|mkv|webm|mp3|flac|m4a|pdf|bin)$",
               "", n, flags=re.I)
    return re.sub(r"[_\-]+", " ", n).strip() or "a download"


def status_line(status: dict, tasks: list[dict]) -> str:
    """One or two spoken sentences about what Orbit is doing."""
    moving = [t for t in tasks if t.get("state") in ("Downloading", "Connecting")]
    queued = [t for t in tasks if t.get("state") == "Queued"]
    paused = [t for t in tasks if t.get("state") == "Paused"]
    failed = [t for t in tasks if t.get("state") == "Error"]
    if not moving and not queued:
        parts = ["Nothing is downloading right now."]
        if paused:
            parts.append(f"{len(paused)} {'is' if len(paused) == 1 else 'are'} paused.")
        if failed:
            parts.append(f"{len(failed)} failed: {', '.join(name_of(t) for t in failed[:2])}.")
        return " ".join(parts)
    speed = status.get("downloadRate") or sum(t.get("downloadRate") or 0 for t in moving)
    if len(moving) == 1 and not queued:
        t = moving[0]
        line = f"{name_of(t)} is at {round((t.get('progress') or 0) * 100)} percent"
        if speed:
            line += f", {rate(speed)}"
        if t.get("eta"):
            line += f", about {duration(t['eta'])} left"
        line += "."
    else:
        line = f"{len(moving)} downloading" + (f" and {len(queued)} waiting" if queued else "")
        if status.get("progress") is not None:
            line += f", {round(status['progress'] * 100)} percent done overall"
        if speed:
            line += f" at {rate(speed)}"
        if status.get("eta"):
            line += f", about {duration(status['eta'])} left"
        line += "."
        biggest = max(moving, key=lambda t: t.get("total") or 0, default=None)
        if biggest and len(moving) > 1:
            line += f" The biggest is {name_of(biggest)} at {round((biggest.get('progress') or 0) * 100)} percent."
    if paused:
        line += f" {len(paused)} paused."
    if failed:
        line += f" {len(failed)} failed."
    if status.get("metered"):
        line += " Orbit is holding back because the connection is metered."
    return line


def checks_line(task: dict) -> str:
    """What Orbit's checks found on one finished download, in words."""
    checks = task.get("checks") or {}
    name = name_of(task)
    said: list[str] = []
    scan = checks.get("scan")
    if scan == "infected":
        said.append(f"ClamAV found {checks.get('threat') or 'a threat'} in it, so Orbit left it untouched. Don't open it")
    elif scan == "clean":
        said.append("the virus scan found nothing")
    elif scan in ("failed", "unavailable", "skipped"):
        said.append({"failed": "the virus scan didn't work", "unavailable": "ClamAV isn't installed, so it wasn't scanned",
                     "skipped": "it was too big to scan"}[scan])
    sig = checks.get("signature")
    signer = checks.get("signer") or ""
    if sig == "good":
        said.append("the publisher's signature checks out" + (f", signed by {re.sub(r' <[^>]+>', '', signer)}"
                                                              if signer and "@" in signer else ""))
    elif sig == "bad":
        said.append("its signature does NOT match, it may have been tampered with")
    elif sig == "unknown-key":
        said.append("it's signed, but with a key you don't have, so I can't tell who signed it")
    elif sig == "revoked":
        said.append("it was signed with a revoked key")
    elif sig == "expired":
        said.append("the signature is fine but the key has expired")
    if task.get("checksum") == "match":
        said.append("the checksum matches")
    elif task.get("checksum") == "mismatch":
        said.append("the checksum doesn't match, the file is broken")
    if dup := checks.get("duplicateOf"):
        said.append(f"you already had the same file as {Path(dup).name}")
    if not said:
        return f"{name} finished. Orbit didn't check anything special on it: no signature was published, and the virus scan is off."
    text = f"{name}: " + "; ".join(said) + "."
    return text[0].upper() + text[1:]


def latest_finished(tasks: list[dict]) -> dict | None:
    done = [t for t in tasks if t.get("state") in ("Completed", "Seeding")]
    return max(done, key=lambda t: int(t.get("id") or 0), default=None)


def match(tasks: list[dict], words: str) -> list[dict]:
    """Downloads whose name contains all the words ('the ubuntu one' → ubuntu…iso)."""
    want = [w for w in re.findall(r"[a-z0-9]+", words.lower())
            if w not in {"the", "a", "an", "my", "one", "download", "downloads", "file", "that", "this"}]
    if not want:
        return []
    return [t for t in tasks if all(w in name_of(t).lower() or w in (t.get("name") or "").lower() for w in want)]
