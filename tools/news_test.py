"""What the program learns from GitHub: a newer version (updates.py) and answers to this PC's reports (report.py), and
what a stream does when the capture ends or is refused by Windows (stream.py, capture.py). No network, no goggles, no
screen: GitHub's answers and the capture program are stand-ins.

    python tools/news_test.py
"""
import hashlib
import io
import json
import os
import sys
import tempfile
import time
import urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")
from goggles_cast import __version__, capture, report, stream, updates  # noqa: E402

FAILS = []


def check(ok, what):
    print(("OK   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        FAILS.append(what)


# ---- a newer version
DATA = b"installer" * 1000


def release(tag="v99.0.0", name="GogglesCast-Setup-99.0.0.exe", url=updates.DOWNLOADS + "v99.0.0/x.exe",
            digest="sha256:" + hashlib.sha256(DATA).hexdigest(), **more):
    return {"tag_name": tag, "assets": [{"name": name, "browser_download_url": url, "digest": digest,
                                         "size": len(DATA)}], **more}


check(updates.newer("v1.10.0", "1.9.9") and not updates.newer("1.2.0", "1.2.0") and not updates.newer("1.1.9", "1.2.0"),
      "versions compared as numbers")
check(not updates.newer("nightly"), "a tag that is no version is not offered")
check(updates.pick(release())["version"] == "99.0.0", "a newer release is offered")
check(updates.pick(release(tag="v" + __version__)) is None, "the same version is not offered")
check(updates.pick(release(prerelease=True)) is None, "a pre-release is not offered")
check(updates.pick(release(url="https://example.com/x.exe")) is None, "an installer from another place is not taken")
check(updates.pick(release(digest=None)) is None, "an installer without a checksum is not taken")
real = updates.urllib.request.urlopen
updates.urllib.request.urlopen = lambda *a, **k: io.BytesIO(DATA)
try:
    shares = []
    path = updates.download(updates.pick(release()), shares.append)
    check(open(path, "rb").read() == DATA and shares[-1] == 1.0, "the installer is downloaded whole")
    check(updates.command(path, "ru")[1:] == ["/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LANG=ru", "/update=1"],
          "it runs without questions, in the program's language")
    try:
        updates.download(updates.pick(release(digest="sha256:" + "0" * 64)))
        check(False, "a file with another checksum is refused")
    except ValueError:
        check(True, "a file with another checksum is refused")
finally:
    updates.urllib.request.urlopen = real

# ---- answers to reports
tmp = tempfile.mkdtemp()
journal = os.path.join(tmp, "journal.txt")
report.REPORTS_FILE = os.path.join(tmp, "reports.json")
with open(journal, "w", encoding="utf-8") as fh:
    fh.write("2026-12-07 10:00:00 Report: sent #6\n2026-12-08 10:00:00 Report: not sent (x)\n"
             "2026-12-09 10:00:00 Report: sent #7\n2026-12-09 10:00:00 Report: sent #8\n")
GH = {"6": ("closed", ["Fixed in 1.2.0."]), "7": ("open", []), "8": None}
asked = []


def get(url, token):
    asked.append(url)
    n = url.split("/issues/")[1].split("/")[0]
    if GH.get(n) is None:
        raise urllib.error.HTTPError(url, 404, "gone", None, None)
    state, texts = GH[n]
    if "/comments" in url:
        return [{"body": x} for x in texts]
    return {"state": state, "state_reason": "completed" if state == "closed" else None, "comments": len(texts),
            "created_at": "2026-12-07T10:00:00Z", "body": "**What the person says:** it freezes\n\n- Goggles Cast"}


report._get, report._token = get, lambda: "x"
got = report.answers(journal)
check([a["number"] for a in got] == [6] and got[0]["new"] and got[0]["closed"] and got[0]["said"] == "it freezes",
      "a report sent by an older version is found in the journal, and its answer shown")
report.mark_read(got, journal)
check(not report.answers(journal)[0]["new"], "an answer that was read is not new again")
GH["6"][1].append("And one more thing.")
check(report.answers(journal)[0]["new"], "a second answer is new")
report._remember(9)
check(set(json.load(open(report.REPORTS_FILE))) >= {"6", "9"}, "a report sent now is remembered")
posted = []
report._post = lambda url, data, token: posted.append((url, data["body"])) or {"number": 10}
report.works(6)
check(posted[-1][0].endswith("/issues/6/comments") and "works now" in posted[-1][1], "Works: a comment under the report")
GH["6"][1].append(posted[-1][1])
report.mark_read(got, journal)
a = report.answers(journal)[0]
check(a["verdict"] == report.WORKS and posted[-1][1] not in a["answers"], "the person's own word is no answer to them")
result = report.send(journal, "black again", 6)
check(result == "sent #6" and posted[-1][0].endswith("/issues/6/comments") and "black again" in posted[-1][1]
      and "Journal" in posted[-1][1], "Does not work: the note and the journal under the same report")
GH["6"][1].append(posted[-1][1])
check(report.answers(journal)[0]["verdict"] == report.FAILS, "the last word counts")
GH["6"][1].append("Try 1.2.2.")
a = report.answers(journal)[0]
check(a["new"] and a["verdict"] == "" and a["answers"][-1] == "Try 1.2.2.", "a new answer is new and asks again")
check(report.send(journal, "x") == "sent #10" and posted[-1][0].endswith("/issues"), "a new report is still an issue")
report._token = lambda: ""
asked.clear()
check(report.answers(journal) == [] and not asked, "a build without the key asks nothing")


# ---- the capture: ended by Windows, too big frames, refused
class FakeCapture:
    made = []

    def __init__(self, hz, mbps, on_line, log, **k):
        self.mbps, self.stat, self.stat_at, self.tail, self.encoder = mbps, {}, 0.0, [], "fake"
        self.proc, self.up, self.asked, self.stopped = type("P", (), {"returncode": 3}), False, [], False
        FakeCapture.made.append(self)

    def start(self): self.up = True
    def alive(self): return self.up
    def set_bitrate(self, v): self.asked.append(v); return True
    def stop(self): self.up, self.stopped = False, True

    def second(self, **kv):
        self.stat, self.stat_at = {k: str(v) for k, v in kv.items()}, time.time()


stream.Capture = FakeCapture
stream.display.switch = lambda *a: None
stream.display.current = lambda: (1920, 1080, 60)
s = stream.Stream(60, lambda m: None)
s.start()
c = FakeCapture.made[-1]
for _ in range(4):
    c.second(sent=55, oversize=5, max_frame=70000)
    time.sleep(0.45)
check(c.asked == [20.0] and len(FakeCapture.made) == 1 and s.mbps == 20,
      f"too big frames for 3 s: the bitrate goes down, the capture and its link go on ({c.asked})")
t0 = time.time()
c.up = False   # Windows took the screen away
while len(FakeCapture.made) < 2 and time.time() - t0 < 3:
    time.sleep(0.02)
check(len(FakeCapture.made) == 2 and time.time() - t0 < 0.6 and FakeCapture.made[-1].mbps == 20,
      f"a capture that ended is started again in {time.time() - t0:.2f} s, at the lower bitrate")
for _ in range(2):
    FakeCapture.made[-1].up = False
    time.sleep(0.5)
n = len(FakeCapture.made)
FakeCapture.made[-1].up = False
time.sleep(1.0)
check(n == 4 and len(FakeCapture.made) == 4 and not s.failed, "from the fourth in a minute on with a pause")
time.sleep(1.5)
check(len(FakeCapture.made) == 5, "and started again after it")
s.stop()
check(FakeCapture.made[-1].stopped, "Stop ends the last one")

real_popen = capture.subprocess.Popen


def refused(*a, **k):
    e = OSError("blocked")
    e.winerror = 4551
    raise e


capture.subprocess.Popen, capture.exe_path = refused, lambda: __file__
try:
    capture.Capture(60, 24, log=lambda m: None).start()
    check(False, "Smart App Control named")
except RuntimeError as e:
    check("Smart App Control" in str(e) or "интеллектуальное" in str(e), "Smart App Control named")
capture.subprocess.Popen = real_popen

print("news_test: " + ("FAILED" if FAILS else "OK"))
sys.exit(1 if FAILS else 0)
