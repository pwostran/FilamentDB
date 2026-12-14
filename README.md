# FilamentDB

Keeps a history of your 3D printer filament calibrations (flow ratio, pressure advance and temperature) in a small web app with user logins. Every calibration run is saved as a new entry, so older results are never overwritten. It runs on Ubuntu Server without Docker and is meant for use on your home or office network.

- **Brand → material → subtypes → color → calibrations.** A product line is a brand + material plus subtype tags, e.g. Sunlu / PLA with the subtypes Plus + Matte. Each line has its own default temperature and pressure advance (PA). The home page groups lines by brand and material, and the subtype buttons filter the list. You can add and rename subtypes under Settings.
- **Calibration** = date + printer model + nozzle + 12 wall measurements from a calibration cube (4 sides × bottom/middle/top). Raw flow = target line width (default 0.48) ÷ the average of the four side averages, then corrected for the wall offset (below). It's shown live as you type, and Enter moves to the next box. PA, nozzle temperature, max volumetric speed, retraction length and speed, and notes are optional. PA, temperature, max volumetric speed and retraction carry over from the last calibration. Shorthand for PA and retraction length: typing just digits adds the decimal point (6 → 0.6, 022 → 0.022). For a retraction of 1 mm or more, include the point (2.0 or 2.).
- **Wall offset correction:** calipers read cube walls a few microns wide (layer-to-layer wobble), so measured flow comes out low, especially on small nozzles. The app saves both the **raw** flow and the **corrected** flow = raw × (1 + wall offset ÷ target line width), and recommends the corrected one. The most specific offset wins: a **filament's** own offset **for that nozzle** (the Wall Offset box on its calibration form), then the **nozzle's** (Settings → Nozzles), then the **default** of 0.005 mm (Settings → Calibration). Example: target 0.24, walls average 0.244425 → raw 0.9819, corrected 1.0024. Set the default to 0 to turn the correction off. After changing the default or a nozzle's offset, click **Update Calibrations** (Settings → Calibration) to recalculate existing calibrations from their measurements. A color whose own offset changed shows an **Update** button on its page.
- **Optional pass 2:** reprint the cube at the pass-1 flow and measure it again. The final flow is the pass-1 flow × (0.48 ÷ the pass-2 average), with the same wall-offset correction. If you printed at a different flow, enter that value instead.
- **Verified With Test Print:** tick this on a calibration once a test print confirms the flow. Verified flows get a green ✓ on the home page, the color's summary and its history.
- **History** for each color: summary boxes for the latest flow, PA, temp, max volumetric speed and retraction, then every calibration run in a table, grouped by printer and nozzle. The home page lists each color's latest nozzle, flow, PA, temp, max volumetric speed and retraction.
- **Home screen nozzle:** a color calibrated on more than one nozzle gets a **Home Screen Shows** dropdown on its page. Pick a nozzle to show its latest calibration on the home screen, or **Latest Calibration** to show whatever was calibrated last. Saving a new calibration switches it back to Latest.
- **Colors:** a searchable list of about 150 color names, plus the colors you've already used. Transparent and dual/tri-color filaments are supported.
- **Users:** Admin (everything), Editor (add and edit), View Only.
- **Backup & Restore** under Settings (admins only): download a backup file, or upload one to restore it.

## Screenshots

**Filaments:** product lines grouped by brand and material, with subtype filters and search.

![Home page](docs/screenshots/home-light.png)

**Calibration history** for one color, grouped by printer and nozzle (pass 1 → pass 2 shown under the flow).

![Calibration history](docs/screenshots/history.png)

**New calibration:** enter the 12 wall measurements and the flow is calculated as you type, with the raw flow and the wall offset used shown underneath.

![New calibration](docs/screenshots/calibrate.png)

<table>
<tr><td width="70%"><b>Dark mode</b> (follows your system setting)</td><td><b>Phone</b></td></tr>
<tr><td><img src="docs/screenshots/home-dark.png" alt="Dark mode"></td><td><img src="docs/screenshots/phone.png" alt="Phone view"></td></tr>
</table>

**Settings** (admins only): users and roles, the wall offset, and backup and restore.

![Users](docs/screenshots/settings-users.png)
![Wall offset](docs/screenshots/settings-calibration.png)
![Backup and restore](docs/screenshots/settings-backup.png)

## 1. Server

Any machine or VM running **Ubuntu Server 24.04 LTS or newer** works. A small VM is plenty:

| Setting | Value |
|---|---|
| CPU | 1 core |
| RAM | 1 GB (2 GB comfortable) |
| Disk | 10–16 GB |
| IP | Static IP or a DHCP reservation, so the address doesn't change |

## 2. Install

On the server, download and run the installer:

```bash
curl -L https://github.com/pwostran/FilamentDB/archive/refs/heads/main.tar.gz | tar xz
cd FilamentDB-main
sudo bash install.sh
```

Or with git:

```bash
git clone https://github.com/pwostran/FilamentDB.git
cd FilamentDB
sudo bash install.sh
```

The installer asks for:

- **Hostname:** the name you'll type in the browser, e.g. `filament.example.lan`. Leave it blank to reach the app at the server's IP address (or any name that points to it).
- **Web port:** 80 unless something else on the server already uses it.
- **Admin username and password:** asked the first time only.

It sets up:

- the app in `/opt/filamentdb` (Python venv), data in `/var/lib/filamentdb`, settings in `/etc/filamentdb`
- the `filamentdb` systemd service (only reachable from the server itself)
- an nginx site that serves the app on your chosen port
- a firewall rule for that port, if `ufw` is turned on

When it finishes, it prints the address to open. If you entered a hostname, add a DNS record for it (in your router or DNS server, or the hosts file on each PC) that points to the server's IP.

### First steps in the app

1. **Settings → Printer Models:** add your printer, e.g. `Bambu Lab P1S`.
2. **Settings → Nozzles:** add your nozzle, e.g. `0.4` / `Hardened steel`.
3. **+ Product Line:** add a brand and material, then add its colors.
4. Open a color and click **+ New Calibration**.

## 3. Backups

Go to **Settings → Backup & Restore** (admins only):

- **Download Backup** saves a file named `filamentdb-YYYYMMDD-HHMMSS.sqlite3.gz` to your computer. It contains everything: users, filaments and calibration history. Make one regularly and keep it somewhere other than the server.
- **Restore Backup** uploads a backup file and replaces **all** current data with it. Before restoring, the app saves a copy of the current data on the server (the last 5 are kept in `/var/lib/filamentdb`). After a restore you're signed out; sign in with an account that exists in the backup.

From the server's command line you can also make a backup with:

```bash
sudo sqlite3 /var/lib/filamentdb/filamentdb.sqlite3 ".backup '/root/filamentdb-backup.sqlite3'"
```

## 4. Everyday commands

```bash
sudo systemctl status filamentdb            # app status
journalctl -u filamentdb -f                 # app logs
sudo filamentdb create-user NAME [--admin]  # add a user, or reset a password
```

**Forgot the admin password?** On the server, run `sudo filamentdb create-user YOURNAME --admin`. It sets a new password for that user.

**Updating:** download a backup from the Settings page first. Then get the new version (download it again as above, or `git pull` in your clone) and run `sudo bash install.sh` again, pressing Enter at each prompt to keep your answers. Your data, users and settings are kept, and any database changes are applied automatically.

## Notes

- The app uses plain HTTP and is meant for a trusted local network. Don't expose it directly to the internet. For remote access, use a VPN such as Tailscale or WireGuard, or put it behind your own HTTPS reverse proxy. If you serve it over HTTPS, set `FILAMENTDB_HTTPS_ONLY=1` in `/etc/filamentdb/filamentdb.env` and run `sudo systemctl restart filamentdb`, so the login cookie is only sent over HTTPS.
- Uninstall: `sudo systemctl disable --now filamentdb`, remove `/etc/nginx/sites-enabled/filamentdb` and reload nginx, then delete `/opt/filamentdb`, `/etc/filamentdb`, `/var/lib/filamentdb` and `/usr/local/bin/filamentdb`.

## License

Copyright (C) 2026 Paul Ostrander

FilamentDB is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version. It is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY. See [LICENSE](LICENSE) for details.
