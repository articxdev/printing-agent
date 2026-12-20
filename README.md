# Print Kiosk Agent (Raspberry Pi)

A small Python service that turns a Raspberry Pi + printer into a pay-to-print kiosk. It talks to the kiosk backend
over **outbound HTTPS only** (no open ports, no web server), downloads a paid PDF through a short-lived signed URL,
prints it with CUPS, reports the result, and deletes the file.

* **No pip dependencies.** Pure Python standard library. CUPS access uses `python3-cups` from apt when present
  and falls back to the `lp`/`lpstat` command-line tools.
* **No automatic refunds, no guessing.** On a printer problem the agent reports `FAILED` with a reason and stops
  taking jobs; an admin decides what to do in the dashboard.
* **Never prints a job twice**, even after a crash, power cut or network failure (local SQLite state, see below).

## How it works

```
every 30 s   heartbeat thread ──► POST /kiosk/heartbeat   (printer state, paper, ink, CPU temp, disk, version)
every 5 s    job loop ────────► GET  /kiosk/jobs/next     (204 = nothing to do)
             job -> save job in local db ("started")
                 -> download PDF (<= 20 MB, must start with %PDF-)           -> report PRINTING
                 -> send to CUPS ("submitted") -> wait for CUPS to finish
                 -> "printed" -> report DONE -> securely delete the local file
failure      -> report FAILED + reason; printer faults pause the agent until 3 healthy heartbeats
```

**Failure handling**

| Situation | What the agent does |
|---|---|
| CUPS job not finished within `print_timeout_seconds` | cancel it, restart the print queue **once**, retry **once**. Still failing -> `FAILED`, pause |
| Printer reports jam / no paper / offline / door open for longer than `fault_grace_seconds` | `FAILED` immediately (no retry), pause |
| Download fails (expired URL, 404, too big, not a PDF) | `FAILED`; the kiosk is **not** paused (not a printer fault) |
| Server unreachable | exponential backoff with jitter; final statuses are stored and retried until acknowledged |
| Server answers 401 | logs clearly, retries every 5 min (fix `kiosk_token` after a token rotation) |
| Crash / reboot mid-job | `printed` but unreported -> reports `DONE` (no reprint). `submitted` -> asks CUPS: completed -> `DONE`; still running -> cancels it; unknown -> `FAILED "agent restarted during printing"`. **Never auto-reprints** |
| A job id delivered a second time | never printed again; the earlier outcome is re-reported |

The heartbeat values the backend understands: `printer_state` = `idle | printing | error | offline | stopped`,
`paper_state` = `ok | empty | jam | unknown` (most USB printers cannot report paper or ink: then it is `unknown`).

## Install (Raspberry Pi OS Lite 64-bit)

```bash
scp -r printkiosk-agent pi@<pi>:~/      # or unzip it on the Pi
cd printkiosk-agent
sudo ./deploy/install.sh                # installs CUPS + the agent. Does NOT start it.
```

Then follow the first-time runbook:

1. **Create the kiosk** in the admin dashboard and copy the one-time token.
2. **Add the printer** to CUPS: `docs/PRINTER_SETUP.md`.
3. **Edit the config:** `sudo nano /etc/printkiosk/config.json` (API URL, token, printer name).
4. **Find the colour option name** for your printer and put it in the config: `sudo -u printkiosk /opt/printkiosk-agent/current/venv/bin/python -m printkiosk --show-options`.
5. **Self test** (also prints the bundled test page):
   `sudo -u printkiosk /opt/printkiosk-agent/current/venv/bin/python -m printkiosk --selftest --print-test-page`
6. **Start:** `sudo systemctl start printkiosk-agent && journalctl -u printkiosk-agent -f`
7. Check the kiosk shows **online** in the admin page.
8. **Harden the Pi** before putting it in public: `docs/HARDENING.md`.
9. Run the **live test checklist**: `docs/TEST_CHECKLIST.md`.

## Config (`/etc/printkiosk/config.json`)

| Key | Default | Meaning |
|---|---|---|
| `api_base_url` | required | `https://api.your-domain` (http is refused unless `allow_insecure_http`, development only) |
| `kiosk_token` | required | one-time token from the admin page. The file must be `root:printkiosk` mode `640` |
| `printer_name` | required | the CUPS queue name (`lpstat -p`) |
| `poll_interval_seconds` | 5 | how often to ask for jobs |
| `heartbeat_seconds` | 30 | heartbeat interval |
| `print_timeout_seconds` | 300 | CUPS job timeout before cancel + one retry |
| `max_file_mb` | 20 | hard download cap |
| `healthy_heartbeats_to_resume` | 3 | healthy heartbeats needed after a printer fault |
| `fault_grace_seconds` | 30 | how long a printer error may persist during a job before failing it |
| `options` | see example | maps copies / page ranges / colour to **your printer's** CUPS option names |
| `extra_options` | `{}` | fixed options for every job, e.g. `{"media": "A4", "sides": "one-sided"}` |
| `state_dir` | `/var/lib/printkiosk` | state database and the private temp directory |
| `cups_backend` | `auto` | `auto`, `pycups` or `cli` |

Customer file names are never used or logged. Logs go to journald without tokens or signed URLs.

## Operations

```bash
journalctl -u printkiosk-agent -f            # live logs
sudo systemctl restart printkiosk-agent
sudo -u printkiosk /opt/printkiosk-agent/current/venv/bin/python -m printkiosk --selftest
sqlite3 /var/lib/printkiosk/state.db 'select * from jobs order by job_id desc limit 10;'   # (apt install sqlite3)
```

**Update safely (pull-based, automatic rollback):** on your PC run `./deploy/make_release.sh` (prints the tarball and
its sha256), host the tarball over HTTPS, then on the Pi:
`sudo ./deploy/update.sh <https-url-or-path> <sha256>` (copy `deploy/update.sh` to the Pi once; it is not part of the release tarball).
It verifies the checksum, installs into a **new release directory with a new virtualenv**, runs `--selftest` on it,
restarts, and **rolls back** to the previous version if the self test or the restart fails.

## Troubleshooting

| Symptom | Check |
|---|---|
| Kiosk shows offline | `journalctl -u printkiosk-agent`; `--selftest`; is the clock right (`timedatectl`)? |
| `401` in the log | token rotated or mistyped: create/rotate in the admin page, edit the config, restart |
| Jobs print in black and white only | wrong colour option name: run `--show-options`, update `options.color` |
| `Printer problem: ... media-empty` but paper is loaded | some printers report it wrongly: check the printer panel; CUPS `lpstat -l -p` |
| Printer stays "stopped" after a fault | `sudo cupsenable <printer>`; also see `printer-error-policy` in `docs/PRINTER_SETUP.md` |
| `CONFIG ERROR` | the message lists exactly what is wrong |

## What was tested, and what was not

Tested here (standard library only, 61 tests, `./run_tests.sh`): config validation; printer-state mapping; options mapping;
backoff; secure delete; log redaction; the local state database; the whole job flow against a **mock HTTP server** and a
**fake CUPS** (success, corrupt PDF, oversize, expired URL, server errors, timeout + single retry, timeout twice, printer fault
and the 3-heartbeat resume, CUPS down, server outage, report retry, duplicate/redelivered jobs, crash recovery); `--selftest`;
and a real subprocess that prints a job and exits cleanly on SIGTERM.

**Not tested (no Raspberry Pi or printer was available):** the real `pycups` and `lp`/`lpstat` code paths, real printer
state reasons, the systemd unit (`Type=notify`, watchdog, sandboxing), `install.sh`, `update.sh`, TLS against your real
domain, and anything about your printer's driver. Treat the first run on the Pi as a test: use `--selftest`, then the
checklist in `docs/TEST_CHECKLIST.md`. If the systemd sandbox blocks something, loosen only the setting that the journal
names (for example the `Protect*` or `Restrict*` lines).

## Development (no Pi needed)

```bash
./run_tests.sh                                           # all tests
PRINTKIOSK_DEV=1 python3 -m printkiosk.devtools.mock_api  # mock backend on :8099
# config with "cups_backend": "fake", "allow_insecure_http": true, then: PRINTKIOSK_DEV=1 python3 -m printkiosk --config dev.json
```
The fake printer and mock server live in `printkiosk/devtools/` and are refused in production (`cups_backend: fake` needs
`PRINTKIOSK_DEV=1`); `make_release.sh` leaves them out of release tarballs.
