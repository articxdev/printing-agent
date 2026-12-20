# Printer setup (CUPS)

CUPS runs on the Pi and the agent talks to it locally. Do these steps once, with the printer plugged in by USB.

## 1. Find and add the printer

```bash
sudo lpinfo -v                      # list connected devices, e.g. usb://HP/LaserJet%20Pro?serial=XXXX
```

**Modern network/USB printers (driverless IPP Everywhere): try this first**

```bash
sudo lpadmin -p KioskPrinter -E -v "usb://HP/LaserJet%20Pro?serial=XXXX" -m everywhere
```

**Older printers: use a vendor driver**

```bash
sudo lpinfo -m | grep -i "your model"       # find a driver name
sudo apt install hplip                       # HP printers (Brother/Epson/Canon have their own packages)
sudo lpadmin -p KioskPrinter -E -v "<device uri>" -m "<driver name>"
```

The queue name (`KioskPrinter`) goes into `printer_name` in the agent config. Use letters, numbers and underscores only.

## 2. Test it from the command line

```bash
lpstat -p -d                                # should say: printer KioskPrinter is idle
lp -d KioskPrinter /usr/share/cups/data/testprint
```

## 3. Sensible defaults

```bash
sudo lpadmin -p KioskPrinter -o printer-error-policy=abort-job   # a failed job is dropped instead of blocking the queue
sudo lpadmin -p KioskPrinter -o media=A4 -o sides=one-sided      # adjust for your paper
sudo lpoptions -p KioskPrinter -o print-color-mode=monochrome    # (if supported) mono by default
```

`abort-job` matters: with the default policy CUPS may *stop the whole printer* on an error. With `abort-job` the job
is dropped, the agent sees it, reports `FAILED`, and the queue stays usable once the problem is fixed.

## 4. Find the option names for colour, copies and page ranges

```bash
sudo -u printkiosk /opt/printkiosk-agent/current/venv/bin/python -m printkiosk --show-options
# or:  lpoptions -p KioskPrinter -l
```

Look for the colour setting. Common names:

| Printer | Option and values | `options.color` in config.json |
|---|---|---|
| Driverless IPP | `print-color-mode`: `color`, `monochrome` | `{"option":"print-color-mode","color":"color","mono":"monochrome"}` |
| Many PPD drivers | `ColorModel`: `RGB` / `CMYK`, `Gray` | `{"option":"ColorModel","color":"RGB","mono":"Gray"}` |
| Brother | `BRMonoColor`: `Auto`, `FullColor`, `Mono` | `{"option":"BRMonoColor","color":"FullColor","mono":"Mono"}` |

Copies are normally `copies` and page ranges `page-ranges`. Test a colour job and a two-page range with `lp -d KioskPrinter -o <option>=<value> file.pdf` before trusting the mapping.

## 5. Things to know

* **USB unplugged:** CUPS reports the printer offline; the agent sends `printer_state=offline` and the website stops taking orders.
* **Paper and ink levels:** only some printers report them. Otherwise the heartbeat says `unknown` and you rely on the "Report a problem" flow and periodic physical checks.
* **Printer sleep/power save:** disable deep sleep in the printer menu if jobs sometimes time out after long idle periods.
* Do not enable CUPS network sharing. See `docs/HARDENING.md` section 1.
