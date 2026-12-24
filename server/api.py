# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Nathan Gentil
"""
What the screens can ask for. No web framework here: app.py serves it over HTTP,
and the phone app calls it directly.
"""
from __future__ import annotations

import json
import re
import time
import traceback
from typing import Optional
from urllib.parse import quote

from providers import PROVIDERS, USES, ProviderError
from watch import AI_KINDS, AIError

FILES = {"github": ("ratrun.yml", ".github/workflows/ratrun.yml"), "circleci": ("circleci.yml", ".circleci/config.yml")}


class ApiError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status


def text(b: dict, key: str, most: int, pattern: str = "", label: str = "", need=False) -> str:
    v = b.get(key)
    v = "" if v is None else v
    label = label or key
    if not isinstance(v, str):
        raise ApiError(400, f"{label} should be text")
    v = v.strip()
    if need and not v:
        raise ApiError(400, f"{label} is missing")
    if len(v) > most:
        raise ApiError(400, f"{label} is too long: {most} characters at most")
    if v and pattern and not re.fullmatch(pattern, v):
        raise ApiError(400, f"{label} doesn't look right")
    return v


def number(b: dict, key: str, low: float, high: float, label: str, default=None, whole=False):
    v = b.get(key, default)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high or (whole and v != int(v)):
        raise ApiError(400, f"{label} should be a number from {low:g} to {high:g}")
    return int(v) if whole else float(v)


def web(url: Optional[str]) -> Optional[str]:
    return url if (url or "").startswith("https://") else None


REPO = r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}"


class Api:
    def __init__(self, cloud, watcher, templates: dict):
        self.cloud, self.db, self.watcher, self.templates = cloud, cloud.db, watcher, templates
        P = r"(?P<pid>[a-z0-9]+)"
        J = r"(?P<jid>[a-f0-9]+)"
        self.routes = [(m, re.compile(p), fn) for m, p, fn in (
            ("GET", "now", self.now), ("GET", "history", self.history), ("POST", "jobs", self.submit),
            ("GET", f"jobs/{J}", self.job), ("GET", f"jobs/{J}/log", self.log),
            ("POST", f"jobs/{J}/cancel", self.cancel), ("POST", f"jobs/{J}/again", self.again),
            ("GET", "repos", self.repos), ("GET", "repo-names", self.repo_names),
            ("DELETE", r"on-push/(?P<aid>[a-f0-9]+)", self.auto_off),
            ("GET", "providers", self.providers), ("POST", f"providers/{P}/connect", self.connect),
            ("PATCH", f"providers/{P}", self.edit), ("DELETE", f"providers/{P}", self.disconnect),
            ("POST", r"alerts/(?P<aid>[a-f0-9]+)", self.alert), ("PUT", "ai", self.ai), ("DELETE", "ai", self.ai_off),
            ("PATCH", "settings", self.settings), ("POST", "paste-email", self.paste))]

    def handle(self, method: str, path: str, query: dict, raw: bytes, may_save_keys: bool) -> tuple[int, dict]:
        try:
            for m, pattern, fn in self.routes:
                hit = pattern.fullmatch(path)
                if not hit or m != method:
                    continue
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    raise ApiError(400, "That wasn't valid JSON")
                if not isinstance(body, dict):
                    raise ApiError(400, "That wasn't valid JSON")
                if fn in (self.connect, self.ai) and not may_save_keys:
                    raise ApiError(400, "Set RATRUN_ADMIN_TOKEN before saving any keys")
                return (201 if fn in (self.submit, self.again) else 200), fn(body=body, query=query, **hit.groupdict())
            raise ApiError(404, "not found")
        except ApiError as exc:
            return exc.status, {"detail": str(exc)}
        except (ProviderError, AIError) as exc:
            return 400, {"detail": str(exc)}
        except Exception:
            traceback.print_exc()
            return 500, {"detail": "Something went wrong in Ratrun"}

    # -------------------------------------------------------------- jobs

    def _view(self, j: dict, now: float) -> dict:
        p = PROVIDERS.get(j["provider"] or "")
        return {"id": j["id"], "kind": "cloud", "name": j["name"], "repo": j["repo"],
                "provider": p.name if p else None, "status": j["status"],
                "percent": self.cloud.percent(j, now) if not j["external"] else None, "share": j["share"],
                "external": bool(j["external"]), "step": j["step"], "reason": j["reason"], "error": j["error"],
                "started": j["started"], "finished": j["finished"], "created": j["created"],
                "commit": (j["commit_sha"] or "")[:7], "url": web(j["url"]), "cancelling": bool(j["cancel"])}

    def _live_share(self, j: dict, row: Optional[dict], now: float) -> Optional[float]:
        if not row or not j["started"] or not row["max_units"] or self.cloud._free(j["provider"], j["repo"]):
            return 0.0 if row and j["started"] else None
        return PROVIDERS[j["provider"]].units(now - j["started"]) / row["max_units"]

    @staticmethod
    def _fleet_view(j: dict) -> dict:
        return {"id": j["id"], "kind": "fleet", "name": j["cmd"][:60], "repo": "", "provider": "My machines",
                "status": {"leased": "running"}.get(j["status"], j["status"]), "percent": None, "share": None,
                "external": False, "step": j["worker"], "reason": "Waiting for a free machine", "error": j["error"],
                "started": j["started"], "finished": j["finished"], "created": j["created"], "url": None,
                "commit": "", "cancelling": False}

    def now(self, **_):
        now, rows, out = time.time(), self.cloud.rows(), []
        for j in self.db.q("SELECT * FROM cloud_jobs WHERE status IN ('starting','running','queued') "
                           "ORDER BY status='queued', created LIMIT 200"):
            v = self._view(j, now)
            if j["status"] == "running":
                v["share"] = self._live_share(j, rows.get(j["provider"]), now)
            out.append(v)
        out += [self._fleet_view(j) for j in self.db.q("SELECT * FROM jobs WHERE status IN ('leased','queued') "
                                                       "ORDER BY status='queued', deadline LIMIT 100")]
        out.sort(key=lambda v: v["status"] == "queued")
        alerts = self.db.q("SELECT * FROM alerts WHERE state='open' ORDER BY created DESC LIMIT 50")
        for a in alerts:
            a["action"], a["url"] = json.loads(a["action"]), web(a["url"])
        return {"jobs": out, "alerts": alerts, "now": now, "connected": len(rows)}

    def history(self, query, **_):
        q, page = str(query.get("q", ""))[:100].strip(), 50
        try:
            before = float(query.get("before") or time.time() + 60)
        except ValueError:
            raise ApiError(400, "before should be a number")
        like = "%" + re.sub(r"([%_\\])", r"\\\1", q) + "%"
        match = " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in ("name", "repo", "status", "provider"))
        rows = [self._view(j, 0) for j in self.db.q(
            f"SELECT * FROM cloud_jobs WHERE finished < ? AND ({match}) ORDER BY finished DESC LIMIT ?",
            (before, like, like, like, like, page))]
        rows += [self._fleet_view(j) for j in self.db.q(
            "SELECT * FROM jobs WHERE finished < ? AND (cmd LIKE ? ESCAPE '\\' OR status LIKE ? ESCAPE '\\' "
            "OR 'my machines' LIKE ? ESCAPE '\\') ORDER BY finished DESC LIMIT ?", (before, like, like, like, page))]
        rows.sort(key=lambda r: -r["finished"])
        return {"jobs": rows[:page], "more": len(rows) >= page}

    def submit(self, body, **_):
        """repo, cmd, and optionally name, ref, image, max_minutes, provider, on_push, batch.
        With check=true, says which files the repo still needs instead of starting."""
        j = {"repo": text(body, "repo", 201, REPO, "Repo", need=True),
             "cmd": text(body, "cmd", 500, label="Command", need=True),
             "name": text(body, "name", 80, label="Name"),
             "ref": text(body, "ref", 200, r"[A-Za-z0-9_./-]+", "Branch"),
             "image": text(body, "image", 300, r"[a-z0-9][A-Za-z0-9_./:@-]*", "Docker image") or "ubuntu:24.04",
             "max_minutes": number(body, "max_minutes", 1, 360, "Minutes", 30, whole=True),
             "provider": text(body, "provider", 20), "batch": body.get("batch") is True}
        if j["provider"] and j["provider"] not in PROVIDERS:
            raise ApiError(400, "Unknown provider")
        if j["batch"] and j["provider"] == "github":
            raise ApiError(400, "GitHub only allows jobs that build, test or publish the repo itself")
        j["name"] = j["name"] or f"{j['repo'].split('/')[1]}: {j['cmd'][:40]}"
        if body.get("check") is True:
            missing = self._missing(j)
            if missing:
                return {"missing": missing}
        return {"id": self.cloud.add_auto(j) if body.get("on_push") is True else self.cloud.submit(j)}

    def _missing(self, j: dict) -> list[dict]:
        rows = self.cloud.rows()
        if "github" not in rows:
            return []
        gh, cfg, out = PROVIDERS["github"], self.cloud.cfg(rows["github"]), []
        branch = gh.default_branch(cfg, j["repo"])
        public = self.cloud.visibility(j["repo"])
        for pid, (template, path) in FILES.items():
            if pid not in rows or (j["provider"] and pid != j["provider"]) or (pid == "github" and j["batch"]) \
                    or (pid == "circleci" and public and not j["provider"]):
                continue
            have = gh.file(cfg, j["repo"], path)
            if have is not None and "ratrun_job" in have:
                continue
            body = self.templates[template]
            out.append({"provider": PROVIDERS[pid].name, "path": path, "text": body, "merge": have is not None,
                        "url": f"https://github.com/{j['repo']}/edit/{quote(branch)}/{path}" if have is not None else
                               f"https://github.com/{j['repo']}/new/{quote(branch)}?filename={quote(path)}"
                               f"&value={quote(body)}"})
        return out

    def _job(self, jid: str) -> dict:
        rows = self.db.q("SELECT * FROM cloud_jobs WHERE id=?", (jid,))
        if not rows:
            raise ApiError(404, "no such job")
        return rows[0]

    def job(self, jid, **_):
        j = self._job(jid)
        return {**self._view(j, time.time()), **{k: j[k] for k in (
            "cmd", "image", "ref", "max_minutes", "mem_mb", "cpu_s", "units", "sent")}}

    def log(self, jid, **_):
        return {"log": self.cloud.log(self._job(jid))}

    def cancel(self, jid, **_):
        if not self.cloud.cancel(jid):
            raise ApiError(409, "That job isn't waiting or running")
        return {"ok": True}

    def again(self, jid, **_):
        j = self._job(jid)
        if j["external"]:
            raise ApiError(400, "Ratrun didn't start that job, so it can't run it again")
        return {"id": self.cloud.submit({**j, "provider": j["want"], "auto_id": None})}

    # -------------------------------------------------------------- repos

    def repos(self, **_):
        return {"repos": self.cloud.repo_list()}

    def repo_names(self, **_):
        row = self.cloud.rows().get("github")
        return {"names": PROVIDERS["github"].repo_names(self.cloud.cfg(row)) if row else []}

    def auto_off(self, aid, **_):
        if not self.db.x("DELETE FROM autos WHERE id=?", (aid,)):
            raise ApiError(404, "already off")
        return {"ok": True}

    # -------------------------------------------------------------- providers

    def providers(self, **_):
        ai = self.watcher.ai.config()
        return {"providers": [{**c, "scan": self.watcher.progress.get(c["id"]),
                               "pages": self.db.q("SELECT COUNT(*) n FROM pages WHERE provider=? AND read_at IS NOT "
                                                  "NULL", (c["id"],))[0]["n"],
                               "rules": self.db.q("SELECT kind, rule, quote, url FROM rules WHERE provider=? "
                                                  "ORDER BY kind LIMIT 200", (c["id"],))} for c in self.cloud.cards()],
                "guide": [{"use": label, "on": [{"name": p.name, "rating": p.good[k][0], "note": p.good[k][1]}
                                                for p in PROVIDERS.values()]} for k, label in USES.items()],
                "ai": {"kinds": {k: {"name": v["name"], "fast": v.get("fast", ""), "strong": v.get("strong", "")}
                                 for k, v in AI_KINDS.items()},
                       "using": ai and {k: ai[k] for k in ("kind", "fast", "strong")},
                       "spent": round(self.watcher.ai.spent(), 4), "cap": self.watcher.ai.cap()},
                "ntfy": self.cloud.get("ntfy", ""), "public_url": self.cloud.get("public_url", "")}

    @staticmethod
    def _known(pid):
        if pid not in PROVIDERS:
            raise ApiError(404, "no such provider")

    def connect(self, pid, body, **_):
        self._known(pid)
        info = self.cloud.connect(pid, body)
        self.watcher.poke.set()
        return {"account": info.get("account")}

    def edit(self, pid, body, **_):
        self._known(pid)
        limit = number(body, "max_units", 0, 1e7, "Limit")
        day = number(body, "reset_day", 1, 31, "Reset day", whole=True)
        if isinstance(body.get("on"), bool):
            self.db.x("UPDATE providers SET state=?, note=NULL WHERE id=?", ("ready" if body["on"] else "off", pid))
        if limit is not None:
            self.db.x("UPDATE providers SET max_units=? WHERE id=?", (limit, pid))
        if day is not None:
            self.db.x("UPDATE providers SET reset_day=?, exhausted_until=NULL, used_at=NULL WHERE id=?", (day, pid))
        self.cloud.poke.set()
        return {"ok": True}

    def disconnect(self, pid, **_):
        self.db.x("DELETE FROM providers WHERE id=?", (pid,))
        return {"ok": True}

    def alert(self, aid, body, **_):
        if not isinstance(body.get("yes"), bool):
            raise ApiError(400, "Answer yes or no")
        if not self.cloud.answer_alert(aid, body["yes"]):
            raise ApiError(404, "already answered")
        return {"ok": True}

    # -------------------------------------------------------------- settings

    def ai(self, body, **_):
        if body.get("kind") not in AI_KINDS:
            raise ApiError(400, "Unknown AI")
        self.watcher.ai.save(body["kind"], *(text(body, k, 1000) for k in ("key", "base", "fast", "strong")))
        for pid in self.cloud.rows():
            self.cloud.set(f"scan:{pid}", 0)          # build the rule sheets now
        self.watcher.poke.set()
        return {"ok": True}

    def ai_off(self, **_):
        self.db.x("DELETE FROM settings WHERE key='ai'")
        return {"ok": True}

    def settings(self, body, **_):
        cap = number(body, "ai_cap", 0, 1000, "Budget")
        links = {k: text(body, k, 300, r"https?://.+", "Address") for k in ("ntfy", "public_url") if k in body}
        for k, v in links.items():
            self.cloud.set(k, v)
        if cap is not None:
            self.cloud.set("ai_cap", cap)
        return {"ok": True}

    def paste(self, body, **_):
        return {"result": self.watcher.inbound(str(body.get("text", ""))[:500_000].encode())}
