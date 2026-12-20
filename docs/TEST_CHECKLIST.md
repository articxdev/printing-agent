# Live test checklist (real Pi, real printer, deployed backend with Cashfree sandbox)

Tick each line. Watch the agent with `journalctl -u printkiosk-agent -f` and the admin dashboard at the same time.
Pay in test mode with the sandbox UPI ID `testsuccess@gocash` (the backend shows it on the pay step).

## A. Happy path
- [ ] `--selftest --print-test-page` passes and the test page prints.
- [ ] Kiosk shows **online** in the admin page with the right printer state and agent version.
- [ ] From a phone: scan the kiosk QR, upload a PDF, pay with the sandbox UPI ID.
- [ ] The job arrives within about one poll interval and prints; the order shows **DONE**.
- [ ] Options are respected: 2 copies, colour vs black-and-white, a page range like `2-3`.
- [ ] The cloud file is gone (order detail says "file deleted") and `ls /var/lib/printkiosk/tmp` is empty.

## B. Printer failures (expect FAILED, a "Needs attention" entry, and NO automatic refund)
- [ ] Unplug the printer's USB during idle: kiosk turns offline/faulty in the admin page and the website refuses new orders.
- [ ] Unplug it **during a job**: order becomes FAILED with a printer reason; the kiosk stops taking jobs.
- [ ] Remove all paper and print: FAILED (paper empty/jam) and a Telegram alert arrives.
- [ ] Plug in / reload paper: after three healthy heartbeats (about 90 s) the kiosk takes jobs again.
- [ ] In the admin page: **Retry** the failed order (file still present) and confirm it prints; separately **Refund** another failed order and confirm the refund record.

## C. Network
- [ ] Pull the network cable **while downloading** a large PDF: the download retries or the job fails cleanly; nothing prints twice.
- [ ] Pull the network **right after printing, before the report**: restore it and confirm DONE arrives (no second printout).
- [ ] Block the API for 10 minutes, restore: heartbeats resume, kiosk returns to online.

## D. Power and crashes
- [ ] `sudo systemctl kill -s SIGKILL printkiosk-agent` mid-print: it restarts within seconds; the order ends **FAILED "agent restarted during printing"** or **DONE** if CUPS finished, and is **never printed again**.
- [ ] Power-cycle the Pi mid-print: same expectation after boot.
- [ ] Stop the service (`systemctl stop`) during a print: it finishes the job (up to the shutdown grace) before exiting.

## E. Bad input
- [ ] Corrupt/non-PDF file served for a job (use the backend's test tooling or edit a file in storage): FAILED "not a valid PDF", nothing printed, kiosk **not** paused.
- [ ] A file near 20 MB prints; a file above the limit is rejected by the website.
- [ ] Expired signed URL (wait more than 2 minutes before the agent downloads, e.g. by pausing the agent): job FAILED, can be retried from the admin page.

## F. Credentials
- [ ] Rotate the kiosk token in the admin page: the agent logs the 401 clearly and keeps running; after editing the config and restarting it is online again.
- [ ] `ls -l /etc/printkiosk/config.json` shows `-rw-r----- root printkiosk`.
- [ ] `journalctl -u printkiosk-agent | grep -i token` shows no token and no signed URLs.

## G. Endurance
- [ ] Leave the agent running overnight with a few jobs; check `systemctl status` (memory), `df -h` (disk flat), `ls /var/lib/printkiosk/tmp` (empty), and that the admin page shows a recent heartbeat.
- [ ] Run `./deploy/update.sh` with a test release, then again with a deliberately broken release and confirm the **automatic rollback**.

## H. Before real customers
- [ ] Hardening guide completed (`docs/HARDENING.md`), including SSH keys only and no public listeners.
- [ ] Spare paper and toner on site; a person is assigned to the Telegram alerts and the Needs-attention list.
