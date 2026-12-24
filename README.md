<h1><img src="docs/img/rat.svg" alt="A gnarly rat" height="80" align="middle"> Ratrun</h1>

**[ratrun.dev](https://ratrun.dev)**

**Run your builds on whichever provider has free minutes left.** Connect GitHub Actions, CircleCI and Google Cloud Build once. Ratrun tracks what's left on each free plan, sends every job to one with room, and holds jobs back rather than going past the free limit.

> **Status: new and lightly tested.** Version 0.6 passes its tests against simulated providers. It hasn't been proven against real accounts yet, so start with small jobs and check each provider's own usage page.

## What you see

Push to `main` and your build shows up in **Now**, then moves to **History** when it finishes. Each job shows four things: what it is, which provider has it, how far along it is, and how much of that provider's monthly free allowance it used.

The **Repos** screen shows how many free minutes each private repo has used this month, split by provider. The **Providers** screen shows minutes used and left, the reset date and when you'll run out.

## Free allowance

| Provider | Free each month (private repos) | Longest job |
|---|---|---|
| GitHub Actions | About 2,000 Linux minutes (3,000 on Pro) | 6 hours |
| CircleCI | 30,000 credits, about 3,000 minutes on a medium Linux machine | 60 minutes (set by Ratrun) |
| Google Cloud Build | 2,500 minutes | 6 hours (set by Ratrun) |

Checked in December 2026. Public repos are free on GitHub's standard machines, so Ratrun only ever runs them there.

## Which provider suits what

| | GitHub | CircleCI | Google |
|---|---|---|---|
| Android apps (APK) | Best | Best | OK |
| Websites | Best | OK | OK |
| Firmware (ESP32) | Best | OK | OK |
| Tests | Best | Best | OK |
| Data crunching | Not allowed | Small jobs only | Best |
| Builds over an hour | Best | No | Best |
| Credit or debit card needed | No | No | Yes, not prepaid |

These are Ratrun's own ratings, based on each provider's rules, time limits and free allowance. You don't have to choose: Ratrun follows the hard limits by itself. **New job** has ready-made commands for each kind of build.

## Build on every push

Tick **Build on every push** when you make a job. After that, you just push:

1. Ratrun checks GitHub for new commits about once a minute while the app is open, or about every 15 minutes when it's closed. A server checks every minute, always. This uses no build minutes.
2. **Public repo:** it builds on GitHub, for free.
3. **Private repo:** it builds on whichever provider has the most room, and the minutes are counted against that repo.
4. If you push again before it finishes, the older build is stopped to save minutes.

Put `[skip ci]` in a commit message to skip that push. If the repo already has its own workflow that builds on push, turn that off or it'll build twice.

## How it picks (private repos)

1. Skip providers that are paused, can't run a job that long, or aren't allowed to run that kind of job.
2. Skip any without a recent usage figure.
3. Skip any that could go past **90%** of the free allowance, assuming this job and every running job use their full time limit.
4. From what's left, use the one that has used the smallest percentage of its allowance. This keeps usage evenly split between providers.
5. If nothing fits, the job waits, and tapping it shows why.

If a provider reports that it has charged you, Ratrun pauses it and tells you.

## Watching for rule changes

Once a day, Ratrun reads each provider's pricing, limits, terms and docs pages. If you connect your own AI (Claude, OpenAI, Gemini, or anything that uses the OpenAI format, such as Ollama), it works out what a change means for you.

| Change | What happens |
|---|---|
| Just wording | Logged, nothing else |
| Lower free limit | Used straight away, and you're told |
| Higher free limit | Waits for you to approve it |
| Your use is restricted | Provider paused until you decide |
| Unclear, or no AI connected | Pricing and terms pages pause the provider and ask you |
| Page unreadable for 7 days | Provider paused until you decide |

- Every verdict needs an exact quote, and plain code checks that the quote is really on the page.
- Anything that looks serious gets a second check by a stronger model. If the two disagree, it asks you.
- The AI can only tighten limits. Only you can loosen them.
- AI spending has a monthly budget, $2 unless you change it. Costs are estimates.
- It can still get legal wording wrong. It isn't legal advice.

## Set it up on your phone

You only need an Android phone. There's no server and no computer.

1. **Get the app.** Download `Ratrun.apk` from [Releases](https://github.com/ngentil/ratrun.dev/releases).
2. **Connect GitHub.** Go to **Providers → Connect**. Each provider lists exactly what to tick.
3. **Make a job.** Tap **New job**, pick a repo and type its build command. Tick **Build on every push** if you want that.
4. **Set up the repo, once.** If the repo needs a file, Ratrun opens it on GitHub ready to commit.

The builds run on the providers, so your phone does very little work. While the app is open, Ratrun checks for pushes about once a minute. When it's closed, Android lets it check about every 15 minutes, and some phones stretch that out unless you allow the app to run in the background.

Your keys are encrypted in the app's private storage and only sent to the provider they belong to. Uninstalling the app deletes them.

## Or use a server

A server notices pushes within a minute, even with your phone off. Run this on a Linux machine that stays on:

```sh
curl -fsSL https://raw.githubusercontent.com/ngentil/ratrun.dev/main/get.sh | sudo sh
```

It prints an address and a code. In the app, go to **Providers → Use a server instead**. On the same Wi-Fi, the app finds the server by itself. The address also works in any browser. Run the same command again to update, or `sudo ratrun pair` for another code. It needs systemd and Python 3.9 or newer.

The connection to your phone isn't encrypted by itself, so only use it on a network you trust. Away from home, use [Tailscale](https://tailscale.com), which also encrypts it. Don't open port 8700 to the internet.

The server and the phone keep separate settings, so connect your providers on whichever one you use. Don't leave both building the same repo, or it'll build twice.

There's a command line on the server too:

```sh
ratrun init                    # adds the files to a repo, instead of the taps above
sudo ratrun run owner/repo "./gradlew assembleDebug" --image <image with the Android SDK> --minutes 30 --on-push
sudo ratrun now
sudo ratrun log <id>
```

Commands can be up to 500 characters, so put longer ones in a script in your repo. Files saved to `$RATRUN_OUT` are kept for a week or more: as artifacts on GitHub and CircleCI, or in a `<project>-ratrun` storage bucket on Google.

## Know before you connect

- **One free account per provider.** CircleCI's rules ban free users from having more than one organisation, and spreading over extra accounts can get you banned elsewhere too.
- **GitHub only allows jobs that build, test, deploy or publish the repo's own software.** Tick "This isn't building or testing the repo" (or use `--batch`) for anything else, and Ratrun won't send it to GitHub.
- **Don't resell free minutes.** Keep these jobs to your own projects.
- **Google charges you past the free minutes.** They cover your whole billing account, but Ratrun only sees one project and its global builds. Don't build elsewhere on the same account. Storing code and files can also cost a little if you go past Google's free storage.
- **CircleCI's usage report is up to a day behind.** Ratrun adds its own count on top, but jobs you start elsewhere show up late.
- **CircleCI tokens can't be limited** to certain repos or actions.
- **Each provider sees the code it builds.** Ratrun doesn't pass secrets to jobs, so keep signing keys out of them. That means its Android builds are debug APKs, signed with a throwaway key: fine for testing, but they won't install over an app signed with your own key.

## Alerts and emails

The app notifies you when a job fails or gets stuck, or when a provider changes its rules. If you use a server, add an [ntfy](https://ntfy.sh) topic on its Providers screen to get the same alerts. Anyone who knows the topic name can read the alerts, so make it long and random.

Some changes are only announced by email. Paste one in with **Check an email**, or, with a server, forward them automatically by sending the raw message to `POST /api/cloud/email` with `RATRUN_EMAIL_TOKEN` as the bearer token. Emails can be faked, so they only ever warn you. They never pause a provider.

## Your own machines

Ratrun also runs jobs on hardware you own. This is the original part of the project, built for tiny 4G LTE sticks. It runs plain shell commands on anything with Python 3.8+, always taking the job due soonest.

```sh
sudo ratrun worker add box1                                  # prints that machine's token, once
sudo ./install.sh worker http://<server>:8700 rrw_xxxxx     # on the machine itself
sudo ratrun submit 'python3 job.py' --hours 168 --count 50       # finish within a week
sudo ratrun status
```

These jobs show up in Now and History too, with machine details at `/fleet`. For now the two kinds of job are separate: repo jobs don't fall back to your own machines.

Workers dial out, so they work behind mobile networks, use little data when idle, and recover if the link drops. Each has its own token, which can't submit jobs. A job runs as an ordinary command with no sandbox, so only run code you trust.

## Server settings

| Variable | Default | |
|---|---|---|
| `RATRUN_ADMIN_TOKEN` | none | Needed before any keys can be saved |
| `RATRUN_DB` | `ratrun.db` | Database path |
| `RATRUN_SECRET_KEY` | a `.key` file beside the database | Encrypts saved keys. Back it up separately from the database |
| `RATRUN_EMAIL_TOKEN` | none | Turns on email forwarding |
| `RATRUN_WORKER_STALE` | 300 | Seconds of silence before a machine's jobs are requeued |
| `RATRUN_LEASE_GRACE` | 120 | Seconds past a job's time limit before it's requeued |
| `RATRUN_GHOST_AFTER` | 90 | Seconds before a job that a machine never received is requeued |
| `RATRUN_BASE_RATE` | 1.0 | Credits per CPU-hour, for the price estimate on your own machines |

**Worker:** `RATRUN_SERVER`, `RATRUN_WORKER_TOKEN`, `RATRUN_SLOTS` (1), `RATRUN_HEARTBEAT` (60), `RATRUN_MAX_TEMP` (75 °C), `RATRUN_NET_IFACES`.

## Adding a provider

Each one is a class in [`server/providers.py`](server/providers.py) with a few methods: check, usage, start, poll, cancel and log. Tests run with `pip install -r server/requirements.txt pytest pyyaml && pytest`.

## Roadmap

1. Prove all three providers with real accounts
2. GitLab, Azure Pipelines and Oracle's free server
3. Bitbucket, Codemagic, AWS CodeBuild and Buildkite, once their free plans and rules are checked
4. Start jobs on a schedule
5. Let repo jobs fall back to your own machines

## License

Copyright (C) 2026 Nathan Gentil

Ratrun is free software under the [GNU Affero General Public License v3.0](LICENSE). You can use, modify and self-host it. If you run a modified version as a network service, you must publish your changes under the same licence.
