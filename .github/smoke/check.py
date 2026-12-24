"""Uses the app on an emulator like a new user: first with no server, then with one."""
import re, subprocess, sys, time
import xml.etree.ElementTree as ET

def adb(*a): return subprocess.run(["adb", *a], capture_output=True, text=True, timeout=60).stdout
def nodes():
    adb("shell", "uiautomator", "dump", "/sdcard/u.xml")
    try: return list(ET.fromstring(adb("shell", "cat", "/sdcard/u.xml")).iter("node"))
    except ET.ParseError: return []
def shot(n):
    with open(f"shots/{n}.png", "wb") as f: subprocess.run(["adb", "exec-out", "screencap", "-p"], stdout=f, timeout=60)
def find(want, secs=40):
    end = time.time() + secs
    while time.time() < end:
        for n in nodes():
            if re.fullmatch(want, n.get("text") or n.get("content-desc") or ""): return n
        time.sleep(1)
    shot("failed"); print([n.get("text") for n in nodes()]); sys.exit(f"SMOKE: never saw {want}")
def tap(n):
    x1, y1, x2, y2 = map(int, re.findall(r"\d+", n.get("bounds"))); adb("shell", "input", "tap", str((x1+x2)//2), str((y1+y2)//2))

def scroll_to(want):
    for _ in range(8):
        for n in nodes():
            b = list(map(int, re.findall(r"\d+", n.get("bounds") or "0")))
            if re.fullmatch(want, n.get("text") or n.get("content-desc") or "") and len(b) == 4 and b[3] - b[1] > 30: return n
        adb("shell", "input", "swipe", "160", "450", "160", "200", "300"); time.sleep(1)
    return find(want, 1)
def back(): adb("shell", "input", "keyevent", "4"); time.sleep(2)
def seen(t): return any(n.get("text") == t for n in nodes())
def close_form(t):                                   # with the keyboard open, the first back only closes that
    if "mInputShown=true" in adb("shell", "dumpsys", "input_method"): back()
    if seen(t): back()
    assert not seen(t), "back should close the form"
def start(): adb("shell", "am", "start", "-W", "-n", "dev.ratrun/.MainActivity")

subprocess.run(["mkdir", "-p", "shots"]); print(adb("shell", "wm", "size"))
# --- no server
start(); t = time.time(); find("Connect a provider", 90); shot("1-now"); print(f"SMOKE: opened with no server in {time.time()-t:.0f}s")
tap(find("Connect a provider")); find("GitHub"); shot("2-providers"); tap(find("Connect")); find("Fine-grained token")
box = next(n for n in nodes() if n.get("class") == "android.widget.EditText"); tap(box); time.sleep(1)
adb("shell", "input", "text", "not-a-real-token"); adb("shell", "input", "keyevent", "66")
n = find("GitHub said 401.*", 60); shot("3-error"); print("SMOKE: reached the real GitHub from the phone:", n.get("text")); close_form("Fine-grained token")
tap(find("New job")); find("Command"); shot("4-new-job"); close_form("Command")
for job in "1", "2":
    print(adb("shell", "cmd", "jobscheduler", "run", "-f", "dev.ratrun", job).strip())
time.sleep(15); log = adb("logcat", "-d"); got = re.findall(r"ratrun background ok \w+", log); print("SMOKE:", got)
if len(set(got)) < 2: sys.exit("background jobs didn't run\n" + "\n".join(x for x in log.splitlines() if "atrun" in x or "python" in x)[-4000:])
# --- with a server
tap(find("Providers")); tap(scroll_to("Use a server instead"))
hit = find(r"10\.0\.2\.\d+:8700", 60); shot("5-found"); tap(hit); find("Sign in"); time.sleep(1)
box = next(n for n in nodes() if n.get("class") == "android.widget.EditText"); tap(box); time.sleep(1)
adb("shell", "input", "text", sys.argv[1]); adb("shell", "input", "keyevent", "66")
find("Connect a provider"); time.sleep(2); print("SMOKE: signed in to a server")
adb("shell", "am", "force-stop", "dev.ratrun"); start(); find("Connect a provider"); print("SMOKE: still signed in after a restart")
subprocess.run(["sudo", "systemctl", "stop", "ratrun-server"]); adb("shell", "am", "force-stop", "dev.ratrun")
start(); find("Can't reach Ratrun"); shot("6-offline"); tap(find("Run on this phone instead")); find("Connect a provider"); print("SMOKE: back to no server")
crash = adb("logcat", "-d", "-b", "crash")
if "dev.ratrun" in crash: sys.exit(crash[:3000])
print("SMOKE: PASSED")
