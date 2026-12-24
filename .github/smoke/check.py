"""Opens the app on an emulator and does what a new user does: find the server, enter the code, look around."""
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

subprocess.run(["mkdir", "-p", "shots"])
adb("shell", "am", "start", "-W", "-n", "dev.ratrun/.MainActivity")
hit = find(r"10\.0\.2\.\d+:8700", 60); shot("1-found"); print("found", hit.get("text")); tap(hit)
find("Sign in"); time.sleep(1)
box = next(n for n in nodes() if n.get("class") == "android.widget.EditText"); tap(box); time.sleep(1)
adb("shell", "input", "text", sys.argv[1]); shot("2-code"); adb("shell", "input", "keyevent", "66")
find("Connect a provider"); shot("3-now")
tap(find("Providers")); find("GitHub"); shot("4-providers")
tap(find("New job")); find("Command"); time.sleep(2)
keyboard = "mInputShown=true" in adb("shell", "dumpsys", "input_method"); shot("5-form")
form = lambda: any(n.get("text") == "Command" for n in nodes())
if keyboard:                                       # as in any app, the first back only closes the keyboard
    adb("shell", "input", "keyevent", "4"); time.sleep(2)
    print("SMOKE: keyboard was open; form still open after one back:", form())
if form(): adb("shell", "input", "keyevent", "4"); time.sleep(2)
assert not form(), f"back should close the form (keyboard open first: {keyboard})"
find("GitHub"); print("SMOKE: back closed the form and stayed on Providers")
adb("shell", "input", "keyevent", "4"); find("Connect a provider"); print("SMOKE: back went to Now")
adb("shell", "am", "force-stop", "dev.ratrun"); adb("shell", "am", "start", "-W", "-n", "dev.ratrun/.MainActivity")
find("Connect a provider"); print("SMOKE: still signed in after a restart")
subprocess.run(["sudo", "systemctl", "stop", "ratrun-server"]); adb("shell", "am", "force-stop", "dev.ratrun")
adb("shell", "am", "start", "-W", "-n", "dev.ratrun/.MainActivity"); find("Can't reach Ratrun"); shot("6-offline")
crash = adb("logcat", "-d", "-b", "crash")
if "dev.ratrun" in crash: sys.exit(crash[:3000])
print("SMOKE: PASSED")
