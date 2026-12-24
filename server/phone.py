# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Nathan Gentil
"""
Runs Ratrun inside the Android app, with no server. Java calls start() once, then
handle() for the screens, awake() when the app opens or closes, and background()
from Android's job scheduler.
"""
import json
import os
import threading

_lock = threading.Lock()
_app = None


class _App:
    def __init__(self, folder, templates, notifier):
        from api import Api
        from cloud import Cloud
        from db import DB
        from watch import Watcher
        path = os.path.join(folder, "ratrun.db")
        self.cloud = Cloud(DB(path), path)
        self.cloud.on_alert = lambda title, body: notifier.alert(title, body)
        self.watcher = Watcher(self.cloud)
        self.watcher.max_pages = 120              # kinder to a phone's battery and data
        self.api = Api(self.cloud, self.watcher, templates)
        self.open = threading.Event()
        threading.Thread(target=self._jobs, daemon=True).start()
        threading.Thread(target=self._rules, daemon=True).start()

    def _jobs(self):
        while True:
            self.open.wait()
            self.cloud._guard(self.cloud.tick)
            self.cloud.poke.wait(10)
            self.cloud.poke.clear()

    def _rules(self):
        while True:
            self.open.wait()
            self.watcher.check_due()
            self.watcher.poke.wait(600)
            self.watcher.poke.clear()


def start(folder, templates_json, notifier):
    global _app
    with _lock:
        if _app is None:
            _app = _App(folder, json.loads(templates_json), notifier)


def handle(method, path, query_json, body):
    status, out = _app.api.handle(method, path, json.loads(query_json), body.encode(), True)
    return json.dumps({"status": status, "body": out})


def awake(is_open):
    if is_open:
        _app.open.set()
        _app.cloud.poke.set()
    else:
        _app.open.clear()


def background(rules):
    """One round of work while the app is closed."""
    if rules:
        _app.watcher.check_due()
    else:
        _app.cloud.tick()
        if _app.cloud.poke.wait(5):               # something changed, so look again
            _app.cloud.poke.clear()
            _app.cloud.tick()
    print("ratrun background ok", "rules" if rules else "jobs")
