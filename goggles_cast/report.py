"""'Report a problem': the version, the PC's Windows and graphics card, a note from the person and the end of the
journal go to the project as an issue in a private reports repository. One button, no account: the program creates
the issue itself with a token that can only create issues there (written into the program when it is built, see
build.ps1; never in the source). The user's name and profile folder are taken out of the text first.
Without the token or without internet the report is saved on the Desktop instead.

The answers come back the same way: the numbers of the reports sent from this PC are kept in reports.json (and read from
the journal, where versions before 1.2.0 left them), and answers() asks GitHub for the comments under those. Under an answer the person says "works" or "does not work"
(reply()): a comment under the same report. Everything is written with the one built-in account, so what comes from the
app starts with FROM_APP; that is how the person's words and the project's answers are told apart."""
from __future__ import annotations

import json
import os
import platform
import re
import time
import urllib.error
import urllib.request

from . import __version__, app_dir, display

REPORTS_FILE = os.path.join(app_dir(), "reports.json")   # {"12": how many comments were read, ...}
KEEP = 20             # reports asked about, the newest
REPORTS_API = "https://api.github.com/repos/baldden/goggles-cast-reports/issues"
BODY_MAX = 60000      # GitHub takes 65536 characters in an issue body
JOURNAL_LINES = 400
FROM_APP = "**From the app:** "
WORKS, FAILS = "works now", "still does not work"


def _token() -> str:
    try:
        from . import _report_key   # written by build.ps1 from report_key.txt, not in the repository
    except ImportError:
        return ""
    return bytes(b ^ 0x5A for b in _report_key.KEY).decode()


def _clean(text: str) -> str:
    home = os.path.expanduser("~")
    user = os.environ.get("USERNAME", "")
    if home and len(home) > 3:
        text = text.replace(home, "%USERPROFILE%")
    if user and len(user) > 2:
        text = re.sub(re.escape(user), "<user>", text, flags=re.IGNORECASE)
    return text


def _journal(path: str) -> list[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()[-JOURNAL_LINES:]
    except OSError:
        return []


def build(journal_path: str, note: str = "") -> tuple[str, str]:
    """(title, body) of the report."""
    lines = _journal(journal_path)
    gpu = next((ln.split("capture: adapter ", 1)[1] for ln in reversed(lines) if "capture: adapter " in ln), "?")
    enc = next((ln.split("capture: encoder ", 1)[1].split()[0] for ln in reversed(lines)
                if "capture: encoder " in ln and "did not open" not in ln), "?")
    w, h, hz = display.current()
    head = (f"**What the person says:** {note.strip() or '(nothing written)'}\n\n"
            f"- Goggles Cast {__version__}\n"
            f"- Windows {platform.version()} ({platform.machine()})\n"
            f"- Graphics card: {gpu}\n"
            f"- Encoder: {enc}\n"
            f"- Monitor now: {w}x{h} {hz} Hz\n\n"
            "Journal (stats\\journal.txt):\n")
    while True:   # as much of the journal's end as the issue takes
        body = head + "```\n" + "\n".join(lines) + "\n```\n"
        if len(body) <= BODY_MAX or not lines:
            break
        lines = lines[len(lines) // 4:]
    first = note.strip().splitlines()[0][:60] if note.strip() else ""
    title = f"{__version__}, {gpu.split(' (vendor')[0]}" + (f": {first}" if first else "")
    return _clean(title), _clean(body)


def _load() -> dict[str, int]:
    try:
        with open(REPORTS_FILE, encoding="utf-8") as fh:
            return {str(int(k)): int(v) for k, v in json.load(fh).items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def _store(mine: dict[str, int]) -> None:
    try:
        with open(REPORTS_FILE, "w", encoding="utf-8") as fh:
            json.dump(mine, fh)
    except OSError:
        pass


def _remember(number) -> None:
    if number:
        mine = _load()
        mine.setdefault(str(int(number)), 0)
        _store(mine)


def mine(journal_path: str) -> dict[str, int]:
    """The reports sent from this PC: number -> comments already read."""
    known = _load()
    try:
        with open(journal_path, encoding="utf-8", errors="replace") as fh:
            sent = re.findall(r"Report: sent #(\d+)", fh.read())
    except OSError:
        sent = []
    for n in sent:
        known.setdefault(n, 0)
    return dict(sorted(known.items(), key=lambda kv: int(kv[0]))[-KEEP:])


def _get(url: str, token: str):
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token,
                                               "Accept": "application/vnd.github+json",
                                               "User-Agent": f"GogglesCast/{__version__}"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def answers(journal_path: str) -> list[dict]:
    """The reports of this PC that were answered, newest first: number, what the person wrote, the answers, whether it
    is closed, and whether there is something not read yet. Raises OSError without a connection."""
    token = _token()
    out = []
    for number, read in reversed(list(mine(journal_path).items() if token else [])):
        try:
            issue = _get(f"{REPORTS_API}/{number}", token)
            said_all = [c.get("body") or "" for c in _get(f"{REPORTS_API}/{number}/comments?per_page=100", token)] \
                if issue.get("comments") else []
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):   # deleted
                continue
            raise
        texts = [x for x in said_all if not x.startswith(FROM_APP)]
        if not texts:
            continue
        last = said_all[-1]   # the person's own word, when nothing was answered after it
        said = re.search(r"\*\*What the person says:\*\* (.*)", issue.get("body") or "")
        out.append({"number": int(number), "said": said.group(1).strip() if said else "", "answers": texts,
                    "date": str(issue.get("created_at", ""))[:10],
                    "closed": issue.get("state") == "closed" and issue.get("state_reason") == "completed",
                    "new": len(texts) > read,
                    "verdict": "" if not last.startswith(FROM_APP) else
                    WORKS if last.startswith(FROM_APP + WORKS) else FAILS})
    return out


def mark_read(shown: list[dict], journal_path: str) -> None:
    known = mine(journal_path)
    for a in shown:
        known[str(a["number"])] = len(a["answers"])
    _store(known)


def _post(url: str, data: dict, token: str) -> dict:
    req = urllib.request.Request(url, data=json.dumps(data).encode(), method="POST", headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
        "User-Agent": f"GogglesCast/{__version__}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def works(number: int) -> None:
    """One click under an answer: it works now. Raises OSError when it could not be sent."""
    _post(f"{REPORTS_API}/{number}/comments", {"body": f"{FROM_APP}{WORKS} (Goggles Cast {__version__})"}, _token())


def send(journal_path: str, note: str = "", number: int | None = None) -> str:
    """Sends the report, or with a number "still does not work" with the note and the journal under that report.
    Returns how it went, in words for the window: the issue's number, or where the file is."""
    title, body = build(journal_path, note)
    token = _token()
    if token:
        try:
            if number:
                _post(f"{REPORTS_API}/{number}/comments", {"body": f"{FROM_APP}{FAILS}\n\n{body}"}, token)
            else:
                number = _post(REPORTS_API, {"title": title, "body": body}, token).get("number")
                _remember(number)
            return f"sent #{number}"
        except (urllib.error.URLError, OSError, ValueError) as e:
            why = f"not sent ({e})"
    else:
        why = "not sent (this build has no report key)"
    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    path = os.path.join(desktop if os.path.isdir(desktop) else os.getcwd(),
                        time.strftime("GogglesCast-report-%Y%m%d-%H%M%S.txt"))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(title + "\n\n" + body)
    return f"{why}; saved to {path}"
