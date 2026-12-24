# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Nathan Gentil
"""
Provider plug-ins. Each one knows how to check a login, read usage, and
start / watch / cancel / read the log of a job on one service.

To add a provider: subclass Provider, fill in the fields, add it to PROVIDERS.
Everything here is synchronous and runs on background threads.
"""
from __future__ import annotations

import calendar
import csv
import gzip
import io
import json
import math
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote, urlencode

import httpx

OUT_DIR = "ratrun-out"
STATS = (r'm=$(cat /sys/fs/cgroup/memory.peak 2>/dev/null); '
         r'c=$(sed -n "s/^usage_usec //p" /sys/fs/cgroup/cpu.stat 2>/dev/null); '
         r'echo "ratrun-stats mem=${m:-0} cpu_us=${c:-0}"')
QUOTA_RE = re.compile(r"spending limit|payments have failed|out of (?:build )?credits|no (?:more )?credits|"
                      r"insufficient credits|credit limit|quota exceeded|exceeded.{0,40}quota|minutes.{0,30}exhausted",
                      re.I)


USES = {"android": "Android apps (APK)", "web": "Websites", "firmware": "Firmware (ESP32)", "tests": "Tests",
        "data": "Data crunching", "long": "Builds over an hour"}


class ProviderError(Exception):
    """Something the user should read. Never put a token in the message."""


class QuotaError(ProviderError):
    """The provider refused because the free allowance is gone."""


class Unconfirmed(ProviderError):
    """The start request may or may not have got through. Don't start it twice."""


class NotReady(ProviderError):
    """The answer isn't ready yet; keep the old one."""


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s: Optional[str]) -> Optional[float]:
    if not s:
        return None
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", s)
    return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")) if m else None


def period(reset_day: int, now: float) -> tuple[float, float]:
    """(start, end) of the billing month that contains `now`, in UTC."""
    d = datetime.fromtimestamp(now, timezone.utc)

    def at(y, m):
        y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
        return datetime(y, m, min(reset_day, calendar.monthrange(y, m)[1]), tzinfo=timezone.utc).timestamp()
    start = at(d.year, d.month)
    return (start, at(d.year, d.month + 1)) if now >= start else (at(d.year, d.month - 1), start)


class Provider:
    id = name = ""
    unit = "minutes"
    units_per_min = 1.0
    default_limit = 0.0          # free units a month
    max_minutes = 360            # longest single job
    usage_every_s = 900
    usage_max_age_s = 6 * 3600   # older than this and nothing new is started
    error_retry_s = 300
    usage_source = "provider"
    token_url = ""
    # For the guide in the app. Keys match USES; values are (rating, note), rating 2 = best, 1 = fine, 0 = no.
    best = ""
    good: dict[str, tuple[int, str]] = {}
    needs_card = False
    steps: list[str] = []
    fields: list[dict] = []      # name, label, secret, optional, multiline
    key_pages: list[str] = []    # pricing, limits and terms: a change here can pause the provider
    docs_roots: list[str] = []   # crawled daily
    email_domains: list[str] = []

    def __init__(self):
        self.http = httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": "Ratrun"})

    # -- helpers
    def call(self, method: str, url: str, *, ok=(200, 201, 202, 204), unconfirmed=False, **kw):
        try:
            r = self.http.request(method, url, **kw)
        except httpx.ConnectError:
            raise ProviderError(f"can't reach {self.name}")
        except httpx.HTTPError as exc:
            cls = Unconfirmed if unconfirmed else ProviderError
            raise cls(f"{self.name} didn't answer ({type(exc).__name__})")
        if r.status_code in ok:
            return r
        try:
            body = r.json()
            err = body.get("error") if isinstance(body, dict) else None
            msg = (err.get("message") if isinstance(err, dict) else err) or body.get("message") or ""
        except (ValueError, AttributeError):
            msg = ""
        msg = str(msg)[:300]
        if r.status_code == 402 or QUOTA_RE.search(msg):
            raise QuotaError(f"{self.name}: {msg or 'free allowance used up'}")
        if unconfirmed and r.status_code >= 500:
            raise Unconfirmed(f"{self.name} error {r.status_code}")
        raise ProviderError(f"{self.name} said {r.status_code}: {msg or 'no reason given'}")

    def units(self, seconds: float) -> float:
        return math.ceil(max(seconds, 1) / 60) * self.units_per_min

    def count_own_since(self, now: float) -> Optional[float]:
        """The provider's figure lags: add our own jobs that ended after this time.
        It can count a job twice, never zero times."""
        return None

    # -- to implement
    def check(self, cfg: dict) -> dict: raise NotImplementedError
    def usage(self, cfg: dict, start: float, end: float) -> dict: raise NotImplementedError
    def start(self, cfg: dict, job: dict, ctx: dict) -> dict: raise NotImplementedError
    def find(self, cfg: dict, job: dict) -> Optional[dict]: return None
    def poll(self, cfg: dict, job: dict) -> dict: raise NotImplementedError
    def cancel(self, cfg: dict, job: dict) -> None: raise NotImplementedError
    def log(self, cfg: dict, job: dict) -> str: return ""
    def external(self, cfg: dict, since: float) -> list[dict]: return []
    def is_free(self, cfg: dict, repo: str) -> bool: return False


# ------------------------------------------------------------------ GitHub Actions

class GitHub(Provider):
    id, name = "github", "GitHub"
    default_limit = 2000
    LINUX_RATE = 0.006
    PLAN_MINUTES = {"free": 2000, "pro": 3000}
    api = os.environ.get("RATRUN_GITHUB_API", "https://api.github.com")
    token_url = "https://github.com/settings/personal-access-tokens/new"
    best = "Most builds, and anything in a public repo (free)"
    good = {"android": (2, ""), "web": (2, ""), "firmware": (2, ""), "tests": (2, ""),
            "data": (0, "GitHub's rules only allow work on the repo's own software"), "long": (2, "up to 6 hours")}
    steps = ["Repository access: pick the repos you want to build",
             "Repository permissions: Actions = Read and write, Contents = Read-only",
             "Account permissions: Plan = Read-only"]
    fields = [{"name": "token", "label": "Fine-grained token", "secret": True}]
    key_pages = ["https://docs.github.com/en/billing/concepts/product-billing/github-actions",
                 "https://docs.github.com/en/actions/reference/limits",
                 "https://docs.github.com/en/site-policy/github-terms/"
                 "github-terms-for-additional-products-and-features"]
    docs_roots = ["https://docs.github.com/en/billing", "https://docs.github.com/en/actions",
                  "https://docs.github.com/en/site-policy"]
    email_domains = ["github.com"]
    WORKFLOW = "ratrun.yml"

    def __init__(self):
        super().__init__()
        self._public: dict[str, tuple[float, bool]] = {}

    def _h(self, cfg):
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"}
        if cfg.get("token"):
            h["Authorization"] = "Bearer " + cfg["token"]
        return h

    def _get(self, cfg, path, **params):
        return self.call("GET", self.api + path, headers=self._h(cfg), params=params or None).json()

    def check(self, cfg):
        me = self._get(cfg, "/user")
        plan = ((me.get("plan") or {}).get("name") or "").lower()
        info = {"account": me["login"], "plan": plan or "unknown"}
        if plan in self.PLAN_MINUTES:
            info["limit"] = self.PLAN_MINUTES[plan]
        return info

    def is_public(self, cfg, repo) -> bool:
        hit = self._public.get(repo)
        if hit and time.time() - hit[0] < 3600:
            return hit[1]
        public = self._get(cfg, f"/repos/{repo}").get("private") is False
        self._public[repo] = (time.time(), public)
        return public

    def is_free(self, cfg, repo):
        try:
            return self.is_public(cfg, repo)
        except ProviderError:
            return False

    def head(self, cfg, repo, branch, etag="") -> Optional[dict]:
        """Newest commit on a branch, or None if it hasn't moved. Unchanged answers don't use up GitHub's rate limit."""
        h = {**self._h(cfg), **({"If-None-Match": etag} if etag else {})}
        r = self.call("GET", f"{self.api}/repos/{repo}/commits/{quote('heads/' + branch, safe='')}", headers=h,
                      ok=(200, 304))
        if r.status_code == 304:
            return None
        body = r.json()
        return {"sha": body["sha"], "message": body["commit"]["message"], "etag": r.headers.get("etag", "")}

    def file(self, cfg, repo, path) -> Optional[str]:
        """A text file from the default branch, or None if it isn't there."""
        r = self.call("GET", f"{self.api}/repos/{repo}/contents/{path}", ok=(200, 404),
                      headers={**self._h(cfg), "Accept": "application/vnd.github.raw+json"})
        return r.text if r.status_code == 200 else None

    def repo_names(self, cfg) -> list[str]:
        return [r["full_name"] for r in self._get(cfg, "/user/repos", sort="pushed", per_page=100)]

    def default_branch(self, cfg, repo) -> str:
        return self._get(cfg, f"/repos/{repo}")["default_branch"]

    def usage(self, cfg, start, end):
        user = cfg["account"]
        # A billing month that doesn't start on the 1st spans two calendar months.
        items, seen = [], set()
        for ts in (start, end - 1):
            d = datetime.fromtimestamp(ts, timezone.utc)
            if (d.year, d.month) in seen:
                continue
            seen.add((d.year, d.month))
            items += self._get(cfg, f"/users/{quote(user)}/settings/billing/usage",
                               year=d.year, month=d.month).get("usageItems", [])
        gross = net = 0.0
        by_repo: dict[str, float] = {}
        for it in items:
            if str(it.get("product", "")).lower() != "actions" or str(it.get("unitType", "")).lower() != "minutes":
                continue
            day = parse_ts(str(it.get("date", ""))[:10] + "T00:00:00")
            if day is not None and not (start <= day < end):
                continue
            net += float(it.get("netAmount") or 0)
            repo = it.get("repositoryName") or ""
            full = repo if "/" in repo else f"{user}/{repo}"
            if repo and self.is_free(cfg, full):
                continue                       # public repos don't use the allowance
            amount = float(it.get("grossAmount") or 0)
            gross += amount
            by_repo[full] = by_repo.get(full, 0) + amount / self.LINUX_RATE
        # GitHub's allowance is money, so dearer machines use it faster. Show it as standard Linux minutes.
        return {"used": gross / self.LINUX_RATE, "charged_usd": round(net, 2),
                "by_repo": {k: round(v, 1) for k, v in by_repo.items()}}

    def count_own_since(self, now):
        return now - 12 * 3600     # billing data arrives late

    def start(self, cfg, job, ctx):
        repo = job["repo"]
        ref = job["ref"] or self.default_branch(cfg, repo)
        inputs = {"ratrun_job": job["id"], "command": job["cmd"], "image": job["image"],
                  "minutes": str(job["max_minutes"])}
        if job["commit_sha"]:
            inputs["commit"] = job["commit_sha"]
        try:
            r = self.call("POST", f"{self.api}/repos/{repo}/actions/workflows/{self.WORKFLOW}/dispatches",
                          headers=self._h(cfg), unconfirmed=True,
                          json={"ref": ref, "inputs": inputs})
        except (QuotaError, Unconfirmed):
            raise
        except ProviderError as exc:
            if " 404" in str(exc):
                raise ProviderError(f"{repo} has no .github/workflows/{self.WORKFLOW} on its default branch, or the "
                                    f"token can't see it. Start a new job for that repo and Ratrun will help you add it "
                                    f"(or run `ratrun init` there).")
            raise
        body = r.json() if r.content else {}
        if body.get("workflow_run_id"):
            return {"ext_id": str(body["workflow_run_id"]), "url": body.get("html_url") or ""}
        return {}                    # older API versions send no ID; find() picks it up

    def find(self, cfg, job):
        runs = self._get(cfg, f"/repos/{job['repo']}/actions/workflows/{self.WORKFLOW}/runs",
                         event="workflow_dispatch", per_page=50)
        for run in runs.get("workflow_runs", []):
            if job["id"] in (run.get("display_title") or run.get("name") or ""):
                return {"ext_id": str(run["id"]), "url": run["html_url"]}
        return None

    def _jobs(self, cfg, job):
        return self._get(cfg, f"/repos/{job['repo']}/actions/runs/{job['ext_id']}/jobs").get("jobs", [])

    def poll(self, cfg, job):
        run = self._get(cfg, f"/repos/{job['repo']}/actions/runs/{job['ext_id']}")
        jobs = self._jobs(cfg, job)
        started = min((t for t in (parse_ts(j.get("started_at")) for j in jobs) if t), default=None)
        out = {"url": run["html_url"], "started": started, "status": "running"}
        cur = next((s["name"] for j in jobs for s in j.get("steps") or [] if s["status"] == "in_progress"), None)
        out["step"] = cur or run["status"].replace("_", " ")
        if run["status"] != "completed":
            return out
        concl = run.get("conclusion")
        out["status"] = {"success": "done", "cancelled": "cancelled"}.get(concl, "failed")
        out["finished"] = max((t for t in (parse_ts(j.get("completed_at")) for j in jobs) if t),
                              default=parse_ts(run.get("updated_at")))
        free = self.is_free(cfg, job["repo"])
        out["units"] = 0 if free else sum(
            self.units(e - s) for s, e in ((parse_ts(j.get("started_at")), parse_ts(j.get("completed_at")))
                                           for j in jobs) if s and e)
        if out["status"] == "failed":
            out["error"] = f"GitHub reported: {concl}"
            if not any(j.get("steps") for j in jobs):      # it never got a machine; the reason is in a note
                for j in jobs:
                    try:
                        for n in self._get(cfg, f"/repos/{job['repo']}/check-runs/{j['id']}/annotations"):
                            if QUOTA_RE.search(n.get("message") or ""):
                                raise QuotaError("GitHub: free allowance used up")
                    except QuotaError:
                        raise
                    except ProviderError:
                        pass
        return out

    def cancel(self, cfg, job):
        self.call("POST", f"{self.api}/repos/{job['repo']}/actions/runs/{job['ext_id']}/cancel",
                  headers=self._h(cfg), ok=(202, 409))

    def log(self, cfg, job):
        for j in self._jobs(cfg, job):
            if j["status"] == "completed":
                r = self.call("GET", f"{self.api}/repos/{job['repo']}/actions/jobs/{j['id']}/logs",
                              headers=self._h(cfg))
                return re.sub(r"(?m)^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ", "", r.text)
        return ""

    def external(self, cfg, since):
        out = []
        repos = self._get(cfg, "/user/repos", sort="pushed", per_page=30, affiliation="owner")
        for repo in repos:
            if (parse_ts(repo.get("pushed_at")) or 0) < since - 86400:
                continue
            try:
                runs = self._get(cfg, f"/repos/{repo['full_name']}/actions/runs", per_page=20,
                                 created=">=" + iso(since)).get("workflow_runs", [])
            except ProviderError:
                continue
            for r in runs:
                if (r.get("path") or "").endswith("/" + self.WORKFLOW):
                    continue
                st = "running" if r["status"] != "completed" else {
                    "success": "done", "skipped": "done", "neutral": "done",
                    "cancelled": "cancelled"}.get(r.get("conclusion"), "failed")
                begun, ended = parse_ts(r.get("run_started_at")), parse_ts(r.get("updated_at"))
                units = None
                if repo.get("private") is False:
                    units = 0
                elif st != "running" and begun and ended:
                    units = self.units(ended - begun)
                out.append({"ext_id": str(r["id"]), "name": f"{repo['name']}: {r.get('name') or 'workflow'}",
                            "repo": repo["full_name"], "status": st, "started": begun,
                            "finished": None if st == "running" else ended, "url": r["html_url"], "units": units})
        return out


# ------------------------------------------------------------------ CircleCI

class CircleCI(Provider):
    id, name = "circleci", "CircleCI"
    unit = "credits"
    units_per_min = 10.0          # medium Linux machine
    default_limit = 30000
    max_minutes = 60
    usage_every_s = 4 * 3600      # exports are limited to 10 a day
    usage_max_age_s = 30 * 3600
    error_retry_s = 3 * 3600
    usage_source = "provider, up to a day behind, plus Ratrun's own count"
    api = os.environ.get("RATRUN_CIRCLECI_API", "https://circleci.com")
    token_url = "https://app.circleci.com/settings/user/tokens"
    best = "Builds and tests under an hour, in private repos"
    good = {"android": (2, ""), "web": (1, ""), "firmware": (1, ""), "tests": (2, ""),
            "data": (1, "small jobs only: its rules ban excessive bulk activity"), "long": (0, "60 minutes at most")}
    steps = ["Use one CircleCI organisation only. Free users aren't allowed a second one",
             "Its tokens can't be limited, so only add repos you're happy for Ratrun to reach",
             "Create a personal API token and paste it here",
             "Organisation: leave blank if you only have one",
             "GitHub App projects only: add a line per repo, like owner/repo = circleci/ORG/PROJECT"]
    fields = [{"name": "token", "label": "Personal API token", "secret": True},
              {"name": "org", "label": "Organisation slug, like gh/yourname", "optional": True},
              {"name": "projects", "label": "Project slugs", "optional": True, "multiline": True}]
    key_pages = ["https://circleci.com/pricing/", "https://circleci.com/legal/terms-of-service/",
                 "https://circleci.com/legal/acceptable-use/"]
    docs_roots = ["https://circleci.com/docs/"]
    email_domains = ["circleci.com"]

    def __init__(self):
        super().__init__()
        self._export: dict[str, str] = {}

    def _get(self, cfg, path, base="/api/v2"):
        return self.call("GET", self.api + base + path, headers={"Circle-Token": cfg["token"]}).json()

    def _post(self, cfg, path, body, **kw):
        r = self.call("POST", self.api + "/api/v2" + path, headers={"Circle-Token": cfg["token"]}, json=body, **kw)
        return r.json() if r.content else {}

    def check(self, cfg):
        me = self._get(cfg, "/me")
        orgs = self._get(cfg, "/me/collaborations")
        want = (cfg.get("org") or "").replace("github/", "gh/").strip("/")
        slug = lambda o: (o.get("slug") or "").replace("github/", "gh/")
        match = [o for o in orgs if slug(o) == want] if want else orgs
        if len(match) != 1:
            raise ProviderError("Pick one organisation: " + ", ".join(slug(o) for o in orgs))
        return {"account": match[0].get("name") or me["login"], "org": slug(match[0]), "org_id": match[0]["id"]}

    def usage(self, cfg, start, end):
        if time.time() - start < 86400:
            return {"used": 0.0}          # nothing is reported for the first day; our own count covers it
        org = cfg["org_id"]
        base = f"/organizations/{org}/usage_export_job"
        job = self._export.get(org)
        if not job:
            job = self._post(cfg, base, {"start": iso(start), "end": iso(min(time.time(), start + 31 * 86400))})[
                "usage_export_job_id"]
            self._export[org] = job
        res = self._get(cfg, f"{base}/{job}")
        state = str(res.get("state", "")).lower()
        if state in ("created", "processing", "queued", "pending", "running"):
            raise NotReady("CircleCI is still preparing the usage report")
        self._export.pop(org, None)
        if state != "completed":
            raise ProviderError(f"CircleCI usage report: {res.get('error_reason') or state}")
        used = 0.0
        for url in res.get("download_urls") or []:
            raw = self.call("GET", url).content
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            rows = csv.DictReader(io.StringIO(raw.decode("utf-8", "replace")))
            cols = {c.lower(): c for c in rows.fieldnames or []}
            if "total_credits" not in cols:
                raise ProviderError("CircleCI's usage report changed format (no total_credits column)")
            for row in rows:
                val = row[cols["total_credits"]]
                if val not in (None, "", "\\N"):
                    used += float(val)
        return {"used": used}

    def count_own_since(self, now):
        return (now // 86400 - 1) * 86400       # the report stops at the end of yesterday, sometimes the day before

    def _slug(self, cfg, repo):
        for line in (cfg.get("projects") or "").splitlines():
            k, _, v = line.partition("=")
            if k.strip().lower() == repo.lower() and v.strip():
                return v.strip()
        if cfg["org"].startswith("circleci/"):
            raise ProviderError(f"Add a project line for {repo} to the CircleCI card")
        return "gh/" + repo

    def start(self, cfg, job, ctx):
        slug = self._slug(cfg, job["repo"])
        params = {"ratrun_job": job["id"], "ratrun_command": job["cmd"], "ratrun_image": job["image"],
                  "ratrun_minutes": job["max_minutes"], "ratrun_commit": job["commit_sha"] or ""}
        proj = self._get(cfg, f"/project/{slug}")
        branch = job["ref"] or (proj.get("vcs_info") or {}).get("default_branch") or "main"
        if slug.startswith("circleci/"):
            defs = self._get(cfg, f"/projects/{proj['id']}/pipeline-definitions").get("items", [])
            if not defs:
                raise ProviderError(f"{job['repo']} has no pipeline set up on CircleCI")
            body = {"definition_id": defs[0]["id"], "config": {"branch": branch}, "checkout": {"branch": branch},
                    "parameters": params}
            res = self._post(cfg, f"/project/{slug}/pipeline/run", body, unconfirmed=True)
        else:
            res = self._post(cfg, f"/project/{slug}/pipeline", {"branch": branch, "parameters": params},
                             unconfirmed=True)
        if not res.get("id"):
            raise ProviderError("CircleCI didn't start anything. Check the repo's .circleci/config.yml is "
                                "the one Ratrun gave you.")
        return {"ext_id": res["id"], "url": f"https://app.circleci.com/pipelines/{slug}/{res.get('number', '')}"}

    def _jobs(self, cfg, job):
        flows = self._get(cfg, f"/pipeline/{job['ext_id']}/workflow").get("items", [])
        return flows, [j for w in flows for j in self._get(cfg, f"/workflow/{w['id']}/job").get("items", [])]

    def poll(self, cfg, job):
        flows, jobs = self._jobs(cfg, job)
        if not flows:
            pipe = self._get(cfg, f"/pipeline/{job['ext_id']}")
            errs = "; ".join(e.get("message", "") for e in pipe.get("errors") or [])
            if errs:
                if QUOTA_RE.search(errs):
                    raise QuotaError("CircleCI: free credits used up")
                return {"status": "failed", "finished": time.time(), "units": 0, "error": "CircleCI: " + errs[:300]}
            return {"status": "running", "step": "starting"}
        started = min((t for t in (parse_ts(j.get("started_at")) for j in jobs) if t), default=None)
        out = {"started": started, "status": "running", "step": next(
            (j["name"] for j in jobs if j["status"] == "running"), "queued")}
        states = {w["status"] for w in flows}
        if states & {"running", "on_hold", "failing", "not_run"}:
            return out
        out["finished"] = max((t for t in (parse_ts(j.get("stopped_at")) for j in jobs) if t), default=time.time())
        out["units"] = sum(self.units(e - s) for s, e in (
            (parse_ts(j.get("started_at")), parse_ts(j.get("stopped_at"))) for j in jobs) if s and e)
        out["status"] = ("done" if states == {"success"} else
                         "cancelled" if "canceled" in states else "failed")
        if out["status"] == "failed":
            out["error"] = "CircleCI reported: " + ", ".join(sorted(states))
        return out

    def cancel(self, cfg, job):
        for w in self._get(cfg, f"/pipeline/{job['ext_id']}/workflow").get("items", []):
            self._post(cfg, f"/workflow/{w['id']}/cancel", {})

    def log(self, cfg, job):
        slug = self._slug(cfg, job["repo"])
        out = []
        for j in self._jobs(cfg, job)[1]:
            if not j.get("job_number"):
                continue
            detail = self._get(cfg, f"/project/{slug}/{j['job_number']}", base="/api/v1.1")
            for step in detail.get("steps", []):
                for a in step.get("actions", []):
                    if a.get("output_url"):
                        lines = self.call("GET", a["output_url"]).json()
                        out.append(f"== {step['name']}\n" + "".join(x.get("message", "") for x in lines))
        return "\n".join(out)


# ------------------------------------------------------------------ Google Cloud Build

class GoogleBuild(Provider):
    id, name = "google", "Google"
    default_limit = 2500
    max_minutes = 360
    usage_max_age_s = 2 * 3600       # this one bills you past the limit, so don't trust old numbers
    usage_source = "Ratrun, from Google's build times"
    api = os.environ.get("RATRUN_GOOGLE_API", "https://cloudbuild.googleapis.com")
    gcs = os.environ.get("RATRUN_GCS_API", "https://storage.googleapis.com")
    logs = os.environ.get("RATRUN_GLOG_API", "https://logging.googleapis.com")
    token_uri = os.environ.get("RATRUN_GOOGLE_TOKEN", "https://oauth2.googleapis.com/token")
    token_url = "https://console.cloud.google.com/iam-admin/serviceaccounts"
    best = "Data crunching and long jobs"
    needs_card = True
    good = {"android": (1, ""), "web": (1, ""), "firmware": (1, ""), "tests": (1, ""), "data": (2, ""),
            "long": (2, "up to 6 hours")}
    steps = ["Google needs a credit or debit card on the account. It doesn't take prepaid cards",
             "Turn on the Cloud Build API in your project",
             "Make a service account with these roles: Cloud Build Editor, Storage Admin, Logs Viewer, "
             "Service Account User",
             "Create a JSON key for it and paste the whole file here",
             "Connect GitHub too: Ratrun uses it to fetch private code",
             "The free minutes cover your whole billing account. Ratrun only sees this one project, "
             "so don't build in other projects on it"]
    fields = [{"name": "key", "label": "Service account key (JSON)", "secret": True, "multiline": True}]
    key_pages = ["https://cloud.google.com/build/pricing", "https://cloud.google.com/terms"]
    docs_roots = ["https://docs.cloud.google.com/build/docs"]
    email_domains = ["google.com"]

    def __init__(self):
        super().__init__()
        self._tok: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _key(cfg):
        try:
            key = json.loads(cfg["key"])
            key["client_email"], key["private_key"], key["project_id"]
            return key
        except (ValueError, KeyError, TypeError):
            raise ProviderError("That isn't a Google service account key. Paste the whole JSON file.")

    def _h(self, cfg):
        import base64
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        key = self._key(cfg)
        with self._lock:
            tok, exp = self._tok.get(key["client_email"], ("", 0))
            if exp - time.time() < 120:
                b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=")
                now = int(time.time())
                msg = b64(b'{"alg":"RS256","typ":"JWT"}') + b"." + b64(json.dumps({
                    "iss": key["client_email"], "scope": "https://www.googleapis.com/auth/cloud-platform",
                    "aud": "https://oauth2.googleapis.com/token", "iat": now, "exp": now + 3600}).encode())
                try:
                    pk = serialization.load_pem_private_key(key["private_key"].encode(), None)
                except ValueError:
                    raise ProviderError("The private key inside that JSON file is damaged")
                sig = pk.sign(msg, padding.PKCS1v15(), hashes.SHA256())
                res = self.call("POST", self.token_uri, data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": (msg + b"." + b64(sig)).decode()}).json()
                tok, exp = res["access_token"], time.time() + int(res.get("expires_in", 3600))
                self._tok[key["client_email"]] = (tok, exp)
        return {"Authorization": "Bearer " + tok}

    def _builds(self, cfg, page=None):
        p = {"pageSize": 100, **({"pageToken": page} if page else {})}
        return self.call("GET", f"{self.api}/v1/projects/{self._key(cfg)['project_id']}/builds?{urlencode(p)}",
                         headers=self._h(cfg)).json()

    def check(self, cfg):
        self._builds(cfg)
        return {"account": self._key(cfg)["project_id"]}

    @staticmethod
    def _secs(b, now):
        s = parse_ts(b.get("startTime"))
        return max(0.0, (parse_ts(b.get("finishTime")) or now) - s) if s else 0.0

    def usage(self, cfg, start, end):
        now, used, page = time.time(), 0.0, None
        for _ in range(200):
            res = self._builds(cfg, page)
            rows = res.get("builds", [])
            for b in rows:
                if (parse_ts(b.get("finishTime") or b.get("createTime")) or now) >= start and \
                        b.get("status") not in ("QUEUED", "PENDING", "WORKING"):   # ours are reserved separately
                    used += self._secs(b, now) / 60
            page = res.get("nextPageToken")
            if not page or (rows and all((parse_ts(b.get("createTime")) or now) < start - 86400 for b in rows)):
                return {"used": used}
        raise ProviderError("Too many Google builds to add up")

    def units(self, seconds):
        return max(seconds, 1) / 60        # Google bills by the second

    def _bucket(self, cfg):
        project = self._key(cfg)["project_id"]
        name = f"{project}-ratrun".replace(":", "-").replace(".", "-")
        r = self.call("GET", f"{self.gcs}/storage/v1/b/{name}", headers=self._h(cfg), ok=(200, 404))
        if r.status_code == 404:
            # us-central1 is one of the regions with free storage. Everything is deleted after a week.
            self.call("POST", f"{self.gcs}/storage/v1/b?project={quote(project)}", headers=self._h(cfg), json={
                "name": name, "location": "US-CENTRAL1",
                "iamConfiguration": {"uniformBucketLevelAccess": {"enabled": True},
                                     "publicAccessPrevention": "enforced"},
                "lifecycle": {"rule": [{"action": {"type": "Delete"}, "condition": {"age": 7}}]}})
        return name

    def start(self, cfg, job, ctx):
        gh: GitHub = ctx["github"]
        gcfg = ctx["github_cfg"] or {}
        bucket, obj = self._bucket(cfg), f"src/{job['id']}.tar.gz"
        want = job["commit_sha"] or job["ref"]
        ref = f"/{quote(want, safe='')}" if want else ""
        with tempfile.TemporaryFile() as f:
            try:
                with self.http.stream("GET", f"{gh.api}/repos/{job['repo']}/tarball{ref}", headers=gh._h(gcfg)) as r:
                    if r.status_code != 200:
                        raise ProviderError(f"Couldn't fetch {job['repo']} from GitHub ({r.status_code}). "
                                            "Is GitHub connected?")
                    for chunk in r.iter_bytes():
                        f.write(chunk)
            except httpx.HTTPError as exc:
                raise ProviderError(f"Couldn't fetch the code from GitHub ({type(exc).__name__})")
            size = f.tell()
            f.seek(0)
            self.call("POST", f"{self.gcs}/upload/storage/v1/b/{bucket}/o?uploadType=media&name={quote(obj, safe='')}",
                      headers={**self._h(cfg), "Content-Type": "application/gzip", "Content-Length": str(size)},
                      content=iter(lambda: f.read(1 << 20), b""), timeout=300)
        # GitHub's archive puts everything in one folder. No machineType here: only the default one is free.
        enter = 'cd "$(ls -d /workspace/*/ | head -1)" || exit 1\n'
        run = (f"#!/bin/sh\n{enter}mkdir -p {OUT_DIR}\nexport RATRUN_JOB_ID={job['id']} RATRUN_OUT=\"$PWD/{OUT_DIR}\"\n"
               f"(\n{job['cmd']}\n)\nrc=$?\n{STATS}\nexit $rc\n")
        save = (f"#!/bin/sh\n{enter}[ -n \"$(ls -A {OUT_DIR} 2>/dev/null)\" ] || exit 0\n"
                f"gsutil -q cp -r {OUT_DIR}/* gs://{bucket}/out/{job['id']}/\n")
        res = self.call("POST", f"{self.api}/v1/projects/{self._key(cfg)['project_id']}/builds",
                        headers=self._h(cfg), unconfirmed=True, json={
                            "source": {"storageSource": {"bucket": bucket, "object": obj}},
                            "steps": [{"id": "job", "name": job["image"], "script": run},
                                      {"id": "save files", "name": "gcr.io/cloud-builders/gsutil", "script": save}],
                            "timeout": f"{job['max_minutes'] * 60}s", "tags": ["ratrun", f"ratrun-{job['id']}"],
                            "options": {"logging": "CLOUD_LOGGING_ONLY"}}).json()
        b = res["metadata"]["build"]
        return {"ext_id": b["id"], "url": b.get("logUrl", "")}

    def find(self, cfg, job):
        for b in self._builds(cfg).get("builds", []):
            if f"ratrun-{job['id']}" in (b.get("tags") or []):
                return {"ext_id": b["id"], "url": b.get("logUrl", "")}
        return None

    STATUS = {"SUCCESS": "done", "CANCELLED": "cancelled", "FAILURE": "failed", "INTERNAL_ERROR": "failed",
              "TIMEOUT": "failed", "EXPIRED": "failed"}

    def poll(self, cfg, job):
        b = self.call("GET", f"{self.api}/v1/projects/{self._key(cfg)['project_id']}/builds/{job['ext_id']}",
                      headers=self._h(cfg)).json()
        out = {"started": parse_ts(b.get("startTime")), "url": b.get("logUrl", ""),
               "status": self.STATUS.get(b["status"], "running"),
               "step": next((s.get("id") for s in b.get("steps", []) if s.get("status") == "WORKING"),
                            b["status"].lower())}
        if out["status"] != "running":
            out["finished"] = parse_ts(b.get("finishTime")) or time.time()
            secs = self._secs(b, time.time())
            out["units"] = secs / 60
            if out["status"] == "failed":
                out["error"] = "Google reported: " + ((b.get("failureInfo") or {}).get("detail")
                                                      or b["status"].lower())[:300]
        return out

    def cancel(self, cfg, job):
        self.call("POST", f"{self.api}/v1/projects/{self._key(cfg)['project_id']}/builds/{job['ext_id']}:cancel",
                  headers=self._h(cfg), json={})

    def log(self, cfg, job):
        project = self._key(cfg)["project_id"]
        res = self.call("POST", f"{self.logs}/v2/entries:list", headers=self._h(cfg), json={
            "resourceNames": [f"projects/{project}"], "pageSize": 1000, "orderBy": "timestamp desc",
            "filter": f'resource.type="build" AND resource.labels.build_id="{job["ext_id"]}" '
                      f'AND timestamp>="{iso(job["created"] - 3600)}"'}).json()
        return "\n".join(e.get("textPayload", "") for e in reversed(res.get("entries", [])))

    def external(self, cfg, since):
        out = []
        for b in self._builds(cfg).get("builds", []):
            if "ratrun" in (b.get("tags") or []) or (parse_ts(b.get("createTime")) or 0) < since:
                continue
            st = self.STATUS.get(b["status"], "running")
            out.append({"ext_id": b["id"], "name": (b.get("substitutions") or {}).get("REPO_NAME") or "Google build",
                        "repo": "", "status": st, "started": parse_ts(b.get("startTime")),
                        "finished": parse_ts(b.get("finishTime")), "url": b.get("logUrl", ""),
                        "units": None if st == "running" else self._secs(b, time.time()) / 60})
        return out


PROVIDERS: dict[str, Provider] = {p.id: p for p in (GitHub(), CircleCI(), GoogleBuild())}
