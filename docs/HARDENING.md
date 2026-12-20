# Hardening the kiosk Pi

The agent opens **no inbound ports**, so the goal is to keep it that way and to protect the box physically.
Do these in order, and **keep a second SSH session open** when changing SSH or firewall settings so you cannot lock yourself out.
Nothing here is automated on purpose: a wrong firewall or SSH change on a remote kiosk can cut you off.

## 1. CUPS: local only, no web interface

```bash
sudo cupsctl --no-remote-any --no-remote-admin --no-share-printers
sudo sed -i 's/^Listen .*/Listen localhost:631/' /etc/cups/cupsd.conf     # keep only localhost (and the /run/cups socket)
grep -n "^Listen\|^Port\|WebInterface" /etc/cups/cupsd.conf
sudo cupsctl WebInterface=no
sudo systemctl disable --now cups-browsed 2>/dev/null || true               # network printer discovery
sudo systemctl restart cups
ss -ltnp | grep -E '631|cups'                                               # must show only 127.0.0.1 / ::1
```

## 2. Firewall: no inbound rules

```bash
sudo apt install -y ufw
sudo ufw default deny incoming
sudo ufw default allow outgoing
# SSH only through Tailscale (section 3). Do this AFTER Tailscale works:
sudo ufw allow in on tailscale0 to any port 22 proto tcp
sudo ufw enable
sudo ufw status verbose
```
If you do not use Tailscale yet and are on a trusted LAN, temporarily use `sudo ufw allow from 192.168.1.0/24 to any port 22`
and remove it later (`sudo ufw status numbered`, `sudo ufw delete <n>`).

## 3. Remote access with Tailscale (no open ports)

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --hostname kiosk-01 --ssh=false
tailscale ip -4
```
Then SSH to the Tailscale IP from your laptop. Create an auth key / ACL in the Tailscale admin console so that only your devices can reach the kiosks.

## 4. SSH: keys only

```bash
# on your laptop: ssh-copy-id pi@<tailscale-ip>      (test that key login works first!)
sudo tee /etc/ssh/sshd_config.d/10-hardening.conf >/dev/null <<'CONF'
PasswordAuthentication no
PermitRootLogin no
KbdInteractiveAuthentication no
MaxAuthTries 3
CONF
sudo sshd -t && sudo systemctl reload ssh
```
Also change the default `pi` password (`passwd`) or remove default users you do not need.

## 5. Hardware watchdog (reboot if the Pi freezes)

```bash
echo 'dtparam=watchdog=on' | sudo tee -a /boot/firmware/config.txt
sudo mkdir -p /etc/systemd/system.conf.d
printf '[Manager]\nRuntimeWatchdogSec=15\nRebootWatchdogSec=2min\n' | sudo tee /etc/systemd/system.conf.d/watchdog.conf
sudo reboot
# afterwards: ls /dev/watchdog*   and   systemctl show -p RuntimeWatchdogUSec
```
The agent service also has its own systemd watchdog (`WatchdogSec`) and `Restart=always`.

## 6. Automatic security updates

```bash
sudo apt install -y unattended-upgrades
sudo dpkg-reconfigure -plow unattended-upgrades
systemctl status unattended-upgrades --no-pager
```
Consider setting `Unattended-Upgrade::Automatic-Reboot "true"; Unattended-Upgrade::Automatic-Reboot-Time "04:30";`
in `/etc/apt/apt.conf.d/50unattended-upgrades` so kernel updates apply while the kiosk is idle.

## 7. Time sync (needed for TLS and signed URLs)

```bash
timedatectl            # "System clock synchronized: yes"
sudo timedatectl set-ntp true
```

## 8. Limit log size

```bash
sudo mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=100M\nMaxRetentionSec=1month\n' | sudo tee /etc/systemd/journald.conf.d/size.conf
sudo systemctl restart systemd-journald
```

## 9. Disable what you do not use

```bash
sudo systemctl disable --now bluetooth hciuart avahi-daemon triggerhappy 2>/dev/null || true
systemctl list-unit-files --state=enabled           # review the rest
ss -ltnp                                            # only 127.0.0.1 listeners (and SSH on tailscale0)
```

## 10. Use an SSD, not an SD card

SD cards wear out and corrupt on power loss. Use a USB SSD: flash Raspberry Pi OS to it with Raspberry Pi Imager, then
set the boot order with `sudo raspi-config` -> Advanced Options -> Boot Order -> USB Boot. Keep the SD card out.

## 11. Optional: read-only root filesystem (overlay)

This protects the OS from corruption on power loss. The agent's state (`/var/lib/printkiosk`) must stay writable, so put it on its own partition
**before** enabling the overlay:

1. Create a small ext4 partition (for example 1 GB) on the SSD, label it `kioskdata`.
2. `echo 'LABEL=kioskdata /var/lib/printkiosk ext4 defaults,noatime,nofail 0 2' | sudo tee -a /etc/fstab`; mount it; `sudo chown -R printkiosk:printkiosk /var/lib/printkiosk; sudo chmod 700 /var/lib/printkiosk`.
3. `sudo raspi-config` -> Performance Options -> Overlay File System -> enable overlay, keep the boot partition read-only.
4. Reboot and confirm with `findmnt /` (overlay) and `findmnt /var/lib/printkiosk` (writable).

With the overlay on, OS changes (apt upgrades, config edits) are lost on reboot: disable the overlay, update, then enable it again.
Logs are also lost on reboot unless you send them elsewhere.

## 12. Physical security and power

* Lock the enclosure; keep the Pi, its USB ports and the SD/SSD slot inaccessible. Epoxy or cover spare USB ports.
* Use a UPS or a battery HAT with a safe-shutdown signal, or at least a power supply of good quality (undervoltage causes corruption).
* Keep the paper tray accessible to staff only, and label the kiosk with a support number (the website shows one too).

## 13. Final check

```bash
sudo ufw status verbose                 # deny incoming, SSH only on tailscale0
ss -ltnp                                # no public listeners
sudo -u printkiosk /opt/printkiosk-agent/current/venv/bin/python -m printkiosk --selftest
systemctl status printkiosk-agent --no-pager
systemd-analyze security printkiosk-agent   # review the service sandbox score
```
