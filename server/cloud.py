# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Nathan Gentil
"""
Free-tier scheduler: runs repo jobs on whichever provider has free allowance left.

Spending rule: a job only starts if, with every running job and this one all
using their full time limit, the provider would still be under 90% of its free
allowance. No recent usage figure means no new jobs.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import statistics
import threading
import time
import traceback
from typing import Optional

import httpx
from cryptography.fernet import Fernet, InvalidToken

from providers import (PROVIDERS, NotReady, ProviderError, QuotaError, Unconfirmed, period)

SAFE = 0.90
TICK_S = 10
EXTERNAL_EVERY_S = 900
PUSH_EVERY_S = 60
SKIP_RE = re.compile(r"\[(?:skip ci|ci skip|no ci|skip ratrun)\]", re.I)
UNCONFIRMED_GIVE_UP_S = 600
KEEP_S = 365 * 86400
STUCK_GRACE_S = 600

SCHEMA = """
CREATE TABLE IF NOT EXISTS cloud_jobs (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, repo TEXT NOT NULL DEFAULT '', ref TEXT NOT NULL DEFAULT '',
    cmd TEXT NOT NULL DEFAULT '', image TEXT NOT NULL DEFAULT '', max_minutes INTEGER NOT NULL DEFAULT 30,
    want TEXT NOT NULL DEFAULT '', batch INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'queued',      -- queued|starting|running|done|failed|cancelled
    provider TEXT, ext_id TEXT, url TEXT, step TEXT, reason TEXT, error TEXT,
    skip TEXT NOT NULL DEFAULT '[]', external INTEGER NOT NULL DEFAULT 0, cancel INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL, sent REAL, started REAL, finished REAL, units REAL, share REAL,
    mem_mb REAL, cpu_s REAL
);
CREATE INDEX IF NOT EXISTS cloud_status ON cloud_jobs(status, created);
CREATE INDEX IF NOT EXISTS cloud_finished ON cloud_jobs(finished);
CREATE UNIQUE INDEX IF NOT EXISTS cloud_ext ON cloud_jobs(provider, ext_id) WHERE ext_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS providers (
    id TEXT PRIMARY KEY, secret TEXT NOT NULL, info TEXT NOT NULL DEFAULT '{}', connected REAL NOT NULL,
    state TEXT NOT NULL DEFAULT 'ready',        -- ready|paused|off
    note TEXT, max_units REAL NOT NULL, reset_day INTEGER NOT NULL DEFAULT 1,
    used REAL, used_at REAL, tried_at REAL, usage TEXT NOT NULL DEFAULT '{}', usage_error TEXT,
    exhausted_until REAL
);
CREATE TABLE IF NOT EXISTS usage_days (
    provider TEXT, day TEXT, used REAL, max_units REAL, PRIMARY KEY (provider, day)
);
CREATE TABLE IF NOT EXISTS alerts (
    id TEXT PRIMARY KEY, created REAL NOT NULL, provider TEXT, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
    old TEXT, new TEXT, url TEXT, action TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL DEFAULT 'open'
);
CREATE TABLE IF NOT EXISTS autos (              -- build on every push
    id TEXT PRIMARY KEY, repo TEXT NOT NULL, branch TEXT NOT NULL, name TEXT NOT NULL, cmd TEXT NOT NULL,
    image TEXT NOT NULL, max_minutes INTEGER NOT NULL, want TEXT NOT NULL DEFAULT '', batch INTEGER NOT NULL DEFAULT 0,
    sha TEXT NOT NULL, etag TEXT NOT NULL DEFAULT '', checked REAL, error TEXT, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS repos (repo TEXT PRIMARY KEY, public INTEGER NOT NULL, checked REAL NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

ACTIVE = "('starting','running')"


class Cloud:
    def __init__(self, db, db_path: str):
        self.db = db
        with db.lock:
            db.conn.executescript(SCHEMA)
            have = {r[1] for r in db.conn.execute("PRAGMA table_info(cloud_jobs)")}
            for col in ("commit_sha", "auto_id"):          # added after v0.3.0
                if col not in have:
                    db.conn.execute(f"ALTER TABLE cloud_jobs ADD COLUMN {col} TEXT")
        self.box = Fernet(self._secret_key(db_path))
        self.http = httpx.Client(timeout=15)
        self.stop = threading.Event()
        self.poke = threading.Event()
        self.tick_lock = threading.Lock()
        self.last_external = 0.0
        self.retry_at: dict[str, float] = {}
        self.on_alert = None                      # the phone app shows its own notification

    # ---------------------------------------------------------- secrets + settings

    @staticmethod
    def _secret_key(db_path: str) -> bytes:
        env = os.environ.get("RATRUN_SECRET_KEY")
        if env:
            return env.encode()
        path = db_path + ".key"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            with open(path, "rb") as f:
                return f.read().strip()
        with os.fdopen(fd, "wb") as f:
            key = Fernet.generate_key()
            f.write(key)
        return key

    def seal(self, obj) -> str:
        return self.box.encrypt(json.dumps(obj).encode()).decode()

    def unseal(self, text: str):
        try:
            return json.loads(self.box.decrypt(text.encode()))
        except InvalidToken:
            raise ProviderError("Saved keys can't be unlocked: the encryption key has changed. Connect again.")

    def get(self, key: str, default=None):
        r = self.db.q("SELECT value FROM settings WHERE key=?", (key,))
        return json.loads(r[0]["value"]) if r else default

    def set(self, key: str, value):
        self.db.x("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, json.dumps(value)))

    # ---------------------------------------------------------- alerts

    def alert(self, title, body="", provider=None, old=None, new=None, url=None, action=None):
        dup = self.db.q("SELECT id FROM alerts WHERE state='open' AND title=? AND provider IS ? AND new IS ?",
                        (title, provider, new))
        if dup:
            return dup[0]["id"]
        aid = secrets.token_hex(6)
        self.db.x("INSERT INTO alerts (id, created, provider, title, body, old, new, url, action) "
                  "VALUES (?,?,?,?,?,?,?,?,?)",
                  (aid, time.time(), provider, title, body, old, new, url, json.dumps(action or {})))
        if self.on_alert:
            self._guard(self.on_alert, title, body or "")
        topic = self.get("ntfy")
        if topic:
            headers = {"Title": title.encode("utf-8")}
            if self.get("public_url"):
                headers["Click"] = self.get("public_url")
            try:
                self.http.post(topic, content=(body or title).encode(), headers=headers)
            except (httpx.HTTPError, httpx.InvalidURL):
                pass
        return aid

    def answer_alert(self, aid: str, yes: bool) -> bool:
        """Approve or refuse. Only this function (so only a person) can loosen anything."""
        rows = self.db.q("SELECT * FROM alerts WHERE id=? AND state='open'", (aid,))
        if not rows:
            return False
        a, act = rows[0], json.loads(rows[0]["action"])
        self.db.x("UPDATE alerts SET state=? WHERE id=?", ("approved" if yes else "refused", aid))
        if yes and act.get("limit"):
            self.db.x("UPDATE providers SET max_units=? WHERE id=?", (float(act["limit"]), a["provider"]))
        if act.get("resume"):
            if yes:
                still = self.db.q("SELECT action FROM alerts WHERE provider=? AND state='open'", (a["provider"],))
                if not any(json.loads(s["action"]).get("resume") for s in still):
                    self.db.x("UPDATE providers SET state='ready', note=NULL WHERE id=? AND state='paused'",
                              (a["provider"],))
            else:
                self.db.x("UPDATE providers SET state='off', note='Turned off by you' WHERE id=?", (a["provider"],))
        self.poke.set()
        return True

    def pause(self, pid: str, why: str):
        self.db.x("UPDATE providers SET state='paused', note=? WHERE id=? AND state!='off'", (why, pid))

    # ---------------------------------------------------------- providers

    def rows(self) -> dict[str, dict]:
        return {r["id"]: r for r in self.db.q("SELECT * FROM providers")}

    def cfg(self, row: dict) -> dict:
        return {**json.loads(row["info"]), **self.unseal(row["secret"])}

    def connect(self, pid: str, values: dict) -> dict:
        p = PROVIDERS[pid]
        cfg = {}
        for f in p.fields:
            v = str(values.get(f["name"]) or "").strip()
            if not v and not f.get("optional"):
                raise ProviderError(f"{f['label']} is missing")
            cfg[f["name"]] = v
        info = p.check(cfg)
        old = self.rows().get(pid)
        # Reconnecting must not loosen a limit that was lowered or a pause that's in force.
        limit = old["max_units"] if old else info.get("limit", p.default_limit)
        self.db.x("INSERT INTO providers (id, secret, info, connected, max_units) VALUES (?,?,?,?,?) "
                  "ON CONFLICT(id) DO UPDATE SET secret=excluded.secret, info=excluded.info, "
                  "connected=excluded.connected, used_at=NULL, tried_at=NULL, usage_error=NULL",
                  (pid, self.seal(cfg), json.dumps(info), time.time(), limit))
        self.refresh_usage(pid, force=True)
        self.poke.set()
        return info

    def refresh_usage(self, pid: str, force=False):
        row = self.rows().get(pid)
        if not row:
            return
        p, now = PROVIDERS[pid], time.time()
        start, end = period(row["reset_day"], now)
        fresh = row["used_at"] and row["used_at"] >= start
        due = self.retry_at.get(pid) or ((row["tried_at"] or 0) + p.usage_every_s if fresh else 0)
        if not force and now < due:
            return
        self.db.x("UPDATE providers SET tried_at=? WHERE id=?", (now, pid))
        try:
            u = p.usage(self.cfg(row), start, end)
        except NotReady:
            self.retry_at[pid] = now + 120
            return
        except ProviderError as exc:
            self.retry_at[pid] = now + p.error_retry_s
            self.db.x("UPDATE providers SET usage_error=? WHERE id=?", (str(exc), pid))
            return
        self.retry_at.pop(pid, None)
        self.db.x("UPDATE providers SET used=?, used_at=?, usage=?, usage_error=NULL WHERE id=?",
                  (u["used"], now, json.dumps(u), pid))
        self.db.x("INSERT INTO usage_days VALUES (?,?,?,?) ON CONFLICT(provider, day) DO UPDATE SET "
                  "used=excluded.used, max_units=excluded.max_units",
                  (pid, time.strftime("%Y-%m-%d", time.gmtime(now)), u["used"], row["max_units"]))
        if u.get("charged_usd", 0) > json.loads(row["usage"]).get("charged_usd", 0):
            self.pause(pid, "Money has been charged this month")
            self.alert(f"{p.name} has charged you ${u['charged_usd']:.2f} this month",
                       "Ratrun has paused it. It may be from jobs Ratrun didn't start.", pid,
                       action={"resume": 1})

    def used_now(self, row: dict, now: Optional[float] = None) -> float:
        """Best (never too low) figure for units used this billing month, not counting running jobs."""
        now = now or time.time()
        p = PROVIDERS[row["id"]]
        start, _ = period(row["reset_day"], now)
        used = row["used"] if row["used"] is not None and (row["used_at"] or 0) >= start else 0.0
        since = p.count_own_since(now)
        # Jobs that ended after the last usage reading are always added.
        since = min(x for x in (since, row["used_at"], now) if x is not None)
        return used + self._own(row["id"], max(since, start))

    def _own(self, pid, since) -> float:
        return self.db.q("SELECT COALESCE(SUM(units),0) n FROM cloud_jobs WHERE provider=? AND external=0 "
                         "AND finished>=?", (pid, since))[0]["n"]

    def reserved(self, pid: str) -> float:
        p = PROVIDERS[pid]
        return sum(p.units(j["max_minutes"] * 60) for j in self.db.q(
            f"SELECT repo, max_minutes FROM cloud_jobs WHERE provider=? AND external=0 AND status IN {ACTIVE}",
            (pid,)) if not self._free(pid, j["repo"]))

    def _free(self, pid, repo) -> bool:
        row = self.rows().get(pid)
        try:
            return bool(row and repo and PROVIDERS[pid].is_free(self.cfg(row), repo))
        except ProviderError:                     # saved key can't be unlocked
            return False

    def visibility(self, repo: str) -> Optional[bool]:
        """True if public, False if private, None if GitHub isn't connected. Raises if GitHub can't tell us."""
        row = self.rows().get("github")
        if not row or not repo:
            return None
        public = PROVIDERS["github"].is_public(self.cfg(row), repo)
        self.db.x("INSERT INTO repos VALUES (?,?,?) ON CONFLICT(repo) DO UPDATE SET public=excluded.public, "
                  "checked=excluded.checked", (repo, int(public), time.time()))
        return public

    def repo_list(self) -> list[dict]:
        """What each repo has used this billing month, on each provider."""
        rows, now = self.rows(), time.time()
        names = {r["repo"] for r in self.db.q("SELECT DISTINCT repo FROM cloud_jobs WHERE repo!='' "
                                              "UNION SELECT repo FROM autos")}
        use: dict[str, dict[str, float]] = {}
        for pid, row in rows.items():
            start, _ = period(row["reset_day"], now)
            for r in self.db.q("SELECT repo, SUM(units) u FROM cloud_jobs WHERE provider=? AND finished>=? "
                               "AND repo!='' GROUP BY repo", (pid, start)):
                use.setdefault(r["repo"], {})[pid] = r["u"] or 0
            if pid == "github" and (row["used_at"] or 0) >= start:
                # GitHub's own figure also covers runs Ratrun never saw. It can be late, so use the bigger one.
                for repo, n in (json.loads(row["usage"]).get("by_repo") or {}).items():
                    mine = use.setdefault(repo, {})
                    mine[pid] = max(mine.get(pid, 0), n)
        known = {r["repo"]: bool(r["public"]) for r in self.db.q("SELECT * FROM repos")}
        autos = self.db.q("SELECT id, repo, branch, name, cmd, error FROM autos ORDER BY created")
        out = []
        for repo in names | set(use):
            by = [{"provider": PROVIDERS[p].name, "minutes": round(u / PROVIDERS[p].units_per_min, 1),
                   "share": u / rows[p]["max_units"] if rows[p]["max_units"] else None}
                  for p, u in use.get(repo, {}).items() if u > 0]
            out.append({"repo": repo, "public": known.get(repo), "by": sorted(by, key=lambda b: -b["minutes"]),
                        "minutes": round(sum(b["minutes"] for b in by), 1),
                        "autos": [a for a in autos if a["repo"] == repo]})
        return sorted(out, key=lambda r: (bool(r["public"]), -r["minutes"], r["repo"].lower()))

    # ---------------------------------------------------------- build on push

    def add_auto(self, j: dict) -> str:
        """Remember this job for every push, and build the newest commit now."""
        row = self.rows().get("github")
        if not row:
            raise ProviderError("Connect GitHub first. Ratrun uses it to see your pushes.")
        gh, cfg = PROVIDERS["github"], self.cfg(row)
        branch = j["ref"] or gh.default_branch(cfg, j["repo"])
        head = gh.head(cfg, j["repo"], branch)
        old = self.db.q("SELECT id FROM autos WHERE repo=? AND branch=? AND name=?", (j["repo"], branch, j["name"]))
        aid = old[0]["id"] if old else secrets.token_hex(6)
        self.db.x("INSERT OR REPLACE INTO autos (id, repo, branch, name, cmd, image, max_minutes, want, batch, sha, "
                  "etag, checked, created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (aid, j["repo"], branch, j["name"], j["cmd"], j["image"], j["max_minutes"], j["provider"],
                   int(j["batch"]), head["sha"], head["etag"], time.time(), time.time()))
        return self.submit({**j, "ref": branch, "commit_sha": head["sha"], "auto_id": aid})

    def _check_push(self, auto: dict):
        now = time.time()
        if now - (auto["checked"] or 0) < PUSH_EVERY_S:
            return
        self.db.x("UPDATE autos SET checked=? WHERE id=?", (now, auto["id"]))
        row = self.rows().get("github")
        try:
            if not row:
                raise ProviderError("GitHub isn't connected")
            head = PROVIDERS["github"].head(self.cfg(row), auto["repo"], auto["branch"], auto["etag"])
        except ProviderError as exc:
            self.db.x("UPDATE autos SET error=? WHERE id=?", (str(exc), auto["id"]))
            return
        if not head or head["sha"] == auto["sha"]:
            self.db.x("UPDATE autos SET error=NULL, etag=? WHERE id=?",
                      (head["etag"] if head else auto["etag"], auto["id"]))
            return

        def _swap(conn):       # all or nothing, so a crash can't miss a push or build it twice
            if not conn.execute("UPDATE autos SET sha=?, etag=?, error=NULL WHERE id=? AND sha=?",
                                (head["sha"], head["etag"], auto["id"], auto["sha"])).rowcount:
                return
            if SKIP_RE.search(head["message"]):
                return
            # Only the newest push matters. Stopping the older build saves minutes.
            note = "Replaced by a newer push"
            conn.execute("UPDATE cloud_jobs SET status='cancelled', finished=?, error=?, reason=NULL "
                         "WHERE auto_id=? AND status='queued'", (now, note, auto["id"]))
            conn.execute(f"UPDATE cloud_jobs SET cancel=1, error=? WHERE auto_id=? AND status IN {ACTIVE}",
                         (note, auto["id"]))
            self._insert(conn, {**auto, "ref": auto["branch"], "provider": auto["want"],
                                "commit_sha": head["sha"], "auto_id": auto["id"]})
        self.db.tx(_swap)

    # ---------------------------------------------------------- choosing

    def choose(self, job: dict) -> tuple[Optional[str], str]:
        now, best, why = time.time(), None, []
        rows = self.rows()
        if not rows:
            return None, "No providers connected yet"
        skip = json.loads(job["skip"])
        if not job["want"] and not job["batch"]:
            try:
                public = self.visibility(job["repo"])
            except ProviderError as exc:
                return None, f"Can't check whether this repo is public. {exc}"
            if public:                            # free there, so never spend another provider's allowance on it
                gh = rows["github"]
                if gh["state"] != "ready":
                    return None, f"Public repos run on GitHub, which is {gh['state']}"
                if job["max_minutes"] > PROVIDERS["github"].max_minutes:
                    return None, "GitHub only allows 360 minutes a job"
                return "github", ""
        for pid, row in rows.items():
            p = PROVIDERS.get(pid)
            if not p or (job["want"] and pid != job["want"]):
                continue
            no = None
            if pid in skip:
                no = "couldn't start this job"
            elif row["state"] != "ready":
                no = row["state"]
            elif job["batch"] and pid == "github":
                no = "doesn't allow jobs that aren't about the repo"
            elif job["max_minutes"] > p.max_minutes:
                no = f"only allows {p.max_minutes} minutes a job"
            if no:
                why.append(f"{p.name} {no}")
                continue
            if self._free(pid, job["repo"]):
                best = (-1.0, 0.0, pid)
                break
            if (row["exhausted_until"] or 0) > now:
                why.append(f"{p.name} is used up, resets in {days(row['exhausted_until'] - now)}")
                continue
            start, end = period(row["reset_day"], now)
            if not row["used_at"] or row["used_at"] < start or now - row["used_at"] > p.usage_max_age_s:
                why.append(f"{p.name}: waiting for a usage figure")
                continue
            used = self.used_now(row, now) + self.reserved(pid)
            if used + p.units(job["max_minutes"] * 60) > SAFE * row["max_units"]:
                why.append(f"{p.name} is nearly full, resets in {days(end - now)}")
                continue
            # Even split: the smallest percentage used goes next. Percentages, because allowances differ in size.
            # Data jobs only go to CircleCI if nothing else has room: its rules frown on bulk work.
            last = 1 if job["batch"] and pid == "circleci" else 0
            best = min(best or (9.9, 0, ""), (last + used / row["max_units"], end, pid))
        if best:
            return best[2], ""
        return None, "; ".join(why) or f"{job['want']} isn't connected"

    def estimate(self, job: dict, pid: str) -> Optional[float]:
        r = self.db.q("SELECT finished-started s FROM cloud_jobs WHERE name=? AND repo=? AND provider=? "
                      "AND status='done' AND started IS NOT NULL ORDER BY finished DESC LIMIT 5",
                      (job["name"], job["repo"], pid))
        return statistics.median(x["s"] for x in r) if r else None

    def percent(self, job: dict, now: float) -> Optional[int]:
        """An estimate from past runs. None on the first run."""
        if job["status"] != "running" or not job["started"]:
            return None
        est = self.estimate(job, job["provider"])
        return max(0, min(99, int(100 * (now - job["started"]) / est))) if est else None

    # ---------------------------------------------------------- the loop

    def tick(self):
        with self.tick_lock:
            for pid in self.rows():
                self._guard(self.refresh_usage, pid)
            for auto in self.db.q("SELECT * FROM autos"):
                self._guard(self._check_push, auto)
            for job in self.db.q(f"SELECT * FROM cloud_jobs WHERE external=0 AND status IN {ACTIVE} ORDER BY created"):
                self._guard(self._poll, job)
            for job in self.db.q("SELECT * FROM cloud_jobs WHERE status='queued' ORDER BY created LIMIT 200"):
                self._guard(self._place, job)
            if time.time() - self.last_external > EXTERNAL_EVERY_S:
                self.last_external = time.time()
                for pid in self.rows():
                    self._guard(self._external, pid)
                self.db.x("DELETE FROM cloud_jobs WHERE finished < ?", (time.time() - KEEP_S,))

    @staticmethod
    def _guard(fn, *args):
        try:
            fn(*args)
        except ProviderError:
            pass                                  # temporary; the next tick tries again
        except Exception:                         # one bad job must not stop the rest
            traceback.print_exc()

    def _ctx(self) -> dict:
        gh = self.rows().get("github")
        return {"github": PROVIDERS["github"], "github_cfg": self.cfg(gh) if gh else None}

    def _place(self, job: dict):
        pid, why = self.choose(job)
        if not pid:
            self.db.x("UPDATE cloud_jobs SET reason=? WHERE id=?", (why, job["id"]))
            return
        # Mark it before the call, so a crash in between can't start it twice.
        if not self.db.x("UPDATE cloud_jobs SET status='starting', provider=?, sent=?, reason=NULL, error=NULL "
                         "WHERE id=? AND status='queued'", (pid, time.time(), job["id"])):
            return
        try:
            res = PROVIDERS[pid].start(self.cfg(self.rows()[pid]), job, self._ctx())
        except Unconfirmed:
            return                                # _poll looks for it
        except QuotaError:
            self._used_up(pid, job)
            return
        except ProviderError as exc:
            self._bounce(job, pid, str(exc))
            return
        self.db.x("UPDATE cloud_jobs SET ext_id=?, url=?, status=? WHERE id=?",
                  (res.get("ext_id"), res.get("url"), "running" if res.get("ext_id") else "starting", job["id"]))

    def _bounce(self, job, pid, msg):
        """This provider can't run the job. Try another, or fail if none is left."""
        skip = sorted(set(json.loads(job["skip"])) | {pid})
        rest = [p for p in self.rows() if p not in skip and not job["want"]
                and not self._free("github", job["repo"])]          # public repos have nowhere else to go
        if rest:
            self.db.x("UPDATE cloud_jobs SET status='queued', provider=NULL, sent=NULL, skip=?, error=? WHERE id=?",
                      (json.dumps(skip), msg, job["id"]))
        else:
            self._finish(job, {"status": "failed", "error": msg, "units": 0})

    def _used_up(self, pid, job):
        row = self.rows()[pid]
        self.db.x("UPDATE providers SET exhausted_until=? WHERE id=?",
                  (period(row["reset_day"], time.time())[1], pid))
        self.db.x("UPDATE cloud_jobs SET status='queued', provider=NULL, ext_id=NULL, url=NULL, sent=NULL, "
                  "started=NULL, step=NULL WHERE id=?", (job["id"],))

    def _poll(self, job: dict):
        p, now = PROVIDERS[job["provider"]], time.time()
        row = self.rows().get(p.id)
        if not row:
            self._finish(job, {"status": "failed", "error": f"{p.name} was disconnected"})
            return
        cfg = self.cfg(row)
        if not job["ext_id"]:
            hit = p.find(cfg, job)
            if hit:
                self.db.x("UPDATE cloud_jobs SET ext_id=?, url=?, status='running' WHERE id=?",
                          (hit["ext_id"], hit["url"], job["id"]))
            elif now - job["sent"] > UNCONFIRMED_GIVE_UP_S:
                # Count the full time: it may have run.
                self._finish(job, {"status": "failed", "units": p.units(job["max_minutes"] * 60),
                                   "error": f"Couldn't confirm that {p.name} started this. "
                                            "Check there before running it again."})
            return
        try:
            res = p.poll(cfg, job)
        except QuotaError:
            self._used_up(p.id, job)
            return
        if res["status"] == "running":
            self.db.x("UPDATE cloud_jobs SET started=COALESCE(?, started), step=?, url=COALESCE(?, url) WHERE id=?",
                      (res.get("started"), res.get("step"), res.get("url"), job["id"]))
            begun = res.get("started") or job["started"]
            over = begun and now - begun > job["max_minutes"] * 60 + STUCK_GRACE_S
            if job["cancel"] or over:
                p.cancel(cfg, job)
                if over and not job["cancel"]:
                    self.alert(f"{job['name']} got stuck", f"It ran past its time limit on {p.name}, so Ratrun "
                               "is stopping it.", p.id, url=job["url"])
                    self.db.x("UPDATE cloud_jobs SET cancel=1 WHERE id=?", (job["id"],))
            return
        self._finish(job, res)

    def _finish(self, job, res):
        pid = job["provider"]
        units = res.get("units")
        row = self.rows().get(pid)
        if units is None and row:
            units = PROVIDERS[pid].units(((res.get("finished") or time.time()) - (job["started"] or time.time())))
        share = units / row["max_units"] if row and units is not None else None
        started = res.get("started") or job["started"]
        self.db.x("UPDATE cloud_jobs SET status=?, provider=?, started=?, finished=?, units=?, share=?, "
                  "error=COALESCE(?, error), "
                  "url=COALESCE(?, url), step=NULL, reason=NULL WHERE id=?",
                  (res["status"], pid, started, res.get("finished") or time.time(), units, share,
                   res.get("error"), res.get("url"), job["id"]))
        if res["status"] == "failed":
            self.alert(f"{job['name']} failed", res.get("error") or "", pid, url=res.get("url") or job["url"],
                       action={"job": job["id"]})
        if job["ext_id"]:
            self._guard(self._stats, {**job, "provider": pid})

    def _stats(self, job):
        m = re.search(r"ratrun-stats mem=(\d+) cpu_us=(\d+)", self.log(job))
        if m:
            self.db.x("UPDATE cloud_jobs SET mem_mb=?, cpu_s=? WHERE id=?",
                      (int(m.group(1)) / 1e6 or None, int(m.group(2)) / 1e6 or None, job["id"]))

    def _external(self, pid):
        row = self.rows()[pid]
        for r in PROVIDERS[pid].external(self.cfg(row), time.time() - 2 * 86400):
            share = r["units"] / row["max_units"] if r["units"] is not None else None
            self.db.x("INSERT INTO cloud_jobs (id, name, repo, status, provider, ext_id, url, external, created, "
                      "started, finished, units, share) VALUES (?,?,?,?,?,?,?,1,?,?,?,?,?) "
                      "ON CONFLICT(provider, ext_id) WHERE ext_id IS NOT NULL DO UPDATE SET status=excluded.status, "
                      "started=excluded.started, finished=excluded.finished, units=excluded.units, "
                      "share=excluded.share WHERE external=1",
                      (secrets.token_hex(6), r["name"], r["repo"], r["status"], pid, r["ext_id"], r["url"],
                       r["started"] or time.time(), r["started"], r["finished"], r["units"], share))

    # ---------------------------------------------------------- used by the API

    def submit(self, j: dict) -> str:
        jid = self.db.tx(lambda conn: self._insert(conn, j))
        self.poke.set()
        return jid

    @staticmethod
    def _insert(conn, j: dict) -> str:
        jid = secrets.token_hex(6)
        conn.execute("INSERT INTO cloud_jobs (id, name, repo, ref, cmd, image, max_minutes, want, batch, created, "
                     "commit_sha, auto_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (jid, j["name"], j["repo"], j["ref"], j["cmd"], j["image"], j["max_minutes"], j["provider"],
                      int(j["batch"]), time.time(), j.get("commit_sha"), j.get("auto_id")))
        return jid

    def cancel(self, jid: str) -> bool:
        if self.db.x("UPDATE cloud_jobs SET status='cancelled', finished=? WHERE id=? AND status='queued'",
                     (time.time(), jid)):
            return True
        n = self.db.x(f"UPDATE cloud_jobs SET cancel=1 WHERE id=? AND external=0 AND status IN {ACTIVE}", (jid,))
        self.poke.set()
        return bool(n)

    def log(self, job: dict) -> str:
        row = self.rows().get(job["provider"] or "")
        if not row or not job["ext_id"] or job["external"]:
            return ""
        return PROVIDERS[job["provider"]].log(self.cfg(row), job)[-200_000:]

    def cards(self) -> list[dict]:
        now, rows, out = time.time(), self.rows(), []
        for pid, p in PROVIDERS.items():
            card = {"id": pid, "name": p.name, "connected": pid in rows, "token_url": p.token_url, "best": p.best, "needs_card": p.needs_card,
                    "steps": p.steps, "fields": p.fields}
            row = rows.get(pid)
            if row:
                start, end = period(row["reset_day"], now)
                known = bool(row["used_at"] and row["used_at"] >= start)
                used = self.used_now(row, now) if known else None
                exhausted = (row["exhausted_until"] or 0) > now
                pace = used / max(now - start, 86400) if used else 0
                runs_out = now + (row["max_units"] - used) / pace if pace else None
                u = json.loads(row["usage"])
                stat = self.db.q(
                    "SELECT COUNT(*) runs, SUM(status='failed') failed, "
                    "SUM(CASE WHEN status='failed' THEN units END) wasted, AVG(started-sent) wait_s, "
                    "AVG(finished-started) run_s, MAX(mem_mb) mem_mb FROM cloud_jobs "
                    "WHERE provider=? AND external=0 AND finished>=?", (pid, start))[0]
                state = row["state"]
                if state == "ready":
                    if exhausted or (used is not None and used > SAFE * row["max_units"]):
                        state = "full"
                    elif not known or now - row["used_at"] > p.usage_max_age_s:
                        state = "no usage figure"
                card.update(account=json.loads(row["info"]).get("account"), state=state, note=row["note"],
                            used_min=None if used is None else round(used / p.units_per_min, 1),
                            limit_min=round(row["max_units"] / p.units_per_min), max_units=row["max_units"],
                            unit=p.unit, reset_day=row["reset_day"], resets=end,
                            runs_out=runs_out if runs_out and runs_out < end else None,
                            checked=row["used_at"], source=p.usage_source, error=row["usage_error"],
                            charged_usd=u.get("charged_usd"), by_repo=u.get("by_repo"), stats=stat)
            out.append(card)
        return out

    # ---------------------------------------------------------- threads

    def run(self):
        while not self.stop.is_set():
            self._guard(self.tick)
            self.poke.wait(TICK_S)
            self.poke.clear()


def days(s: float) -> str:
    return f"{round(s / 86400)} days" if s >= 1.5 * 86400 else f"{max(1, round(s / 3600))} hours"
