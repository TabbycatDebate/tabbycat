# Tabbycat on cPanel: setup and maintenance guide

For the Tabbycat 2.12.2 site at <https://tab.mikaric.com>, installed on 24–25 December 2026 from the branch `stable-2.12.2-cpanel` of [mikaric-mikaric/domaca-macka](https://github.com/mikaric-mikaric/domaca-macka).

**Where to look**

| You want to | Section |
| --- | --- |
| Run a tournament | 2 |
| Understand what was done and why | 3 and 4 |
| Install it again, here or elsewhere | 5 |
| Update, move to a new Tabbycat version, or undo an update | 6 |
| Restore a backup | 7 |
| Fix a problem | 8 |
| Avoid known traps | 9 |
| Add optional improvements | 10 |

Commands are typed in **cPanel → Terminal** unless the text says "on your computer". Words in CAPITALS, such as `FILE`, are placeholders to replace.

## 1. Commands you will use most

| Task | Command |
| --- | --- |
| Set the `admin` password (typing is visible) | `bash ~/tabbycat/setpw.sh` |
| Set any user's password (typing is hidden) | `~/tabbycat/src/cpanel/manage changepassword NAME` |
| Add an administrator | `~/tabbycat/src/cpanel/manage createsuperuser` |
| Back up now | `~/tabbycat/src/cpanel/backup.sh` |
| Restart | `touch ~/tabbycat-app/tmp/restart.txt` and then open the site |
| Install the newest commit of the branch | `~/tabbycat/src/cpanel/deploy.sh --pull` |
| See recent log messages | `tail -n 40 ~/tabbycat/logs/web.log` |
| Clear cached pages | `~/tabbycat/src/cpanel/manage clearcache` |

## 2. Tournament checklist

**A few days before**

1. Log in at <https://tab.mikaric.com/accounts/login/> and create the tournament.
2. Open its admin page yourself **before sharing the link** (reason: section 9, trap 1).
3. Create accounts for the people entering results and test each one. Tabbycat's invitation feature sends email, which is not set up. Until it is, create accounts at <https://tab.mikaric.com/database/>.
4. Enter one practice result from start to finish. The setup tests covered page loading and room allocation, not result entry by hand.
5. Don't update Tabbycat from this point on.

**On the day**

1. Run `backup.sh` before round 1 and after every round.
2. Download at least one backup to your computer: **cPanel → Menadžer datoteka → tabbycat → backups**.
3. Expect a short delay on public pages. They are cached for 1 to 3.5 minutes, so visitors may not see a new result immediately.

**Afterwards:** run a final backup and download it. The server keeps only the newest 30 files.

## 3. What was done and why

### The starting point

Your fork contained only `develop`, Tabbycat's development version. It could not run on this hosting:

| Needed by `develop` | Available on the server |
| --- | --- |
| Python 3.15 | Up to 3.13 |
| PostgreSQL 15 or newer (required by Django 6.1) | PostgreSQL 13 |

You chose the latest stable release, 2.12.2, which uses Python 3.11 and Django 5.2.

### Decisions

| Decision | Why | Alternative not used |
| --- | --- | --- |
| Use stable 2.12.2 | It is a finished release and fits the server's Python | `develop`, which needed a private database server in your home folder |
| Turn off Django's PostgreSQL version check | Django 5.2 refuses versions below 14. Tabbycat's non-browser tests pass on 13 | A separate VPS with a newer PostgreSQL |
| Run it as a cPanel **Node.js** app | Draw, judge and room edits are saved over WebSockets. cPanel's Python apps can't handle those; a test showed that its Node.js apps can | cPanel's "Setup Python App" |
| Run a private cache server (Valkey) | Tabbycat needs a Redis-compatible server. The host's Redis listened on all network interfaces and needed a password | cPanel's Redis Manager, which was turned back off |
| Keep secrets in `tabbycat.env`, outside Git | Your repository is public | Settings written in the code |
| Put the setup in scripts | It can be repeated and reviewed | Commands typed by hand |

### Steps taken, in order

1. Checked the server's versions, limits and network access.
2. Created the subdomain and tested WebSockets with a small temporary app.
3. Created the branch from the official 2.12.2 release and added the `cpanel` folder and one settings file.
4. Ran the tests on PostgreSQL 13, then rehearsed a clean install, an update, a crash and a restore on a separate machine.
5. Installed on your server: database, Python packages, cache server, web files.
6. Created the `admin` account without a password **before** going live. Otherwise the first visitor could have created the administrator.
7. Put the site live, then tested it with a demo tournament. The demo data was then removed by restoring a clean backup.
8. Added two cron jobs: a nightly backup, and a request every 5 minutes to keep the site running.

### Test results on your server

100 simulated visitors and 3 people opening admin pages, for one minute:

| | Typical | 95% under |
| --- | --- | --- |
| Visitor pages | 20 ms | 33 ms |
| Admin pages | 173 ms | 390 ms |

All 1,528 requests succeeded, and about 1.1 GB of the 5 GB memory limit was used. The test ran on the server itself, so real visitors also have their own network delay.

## 4. How it works

```
Visitor's browser
      |  HTTPS
LiteSpeed (the host's web server)
      |
server.js  -- started by cPanel as a Node.js app
      |-- normal pages --> gunicorn --> Tabbycat --> PostgreSQL 13
      |-- /ws/ --------->  daphne   --> Tabbycat (live edits)
      |
      '-- also starts:  worker (background jobs)
                        valkey (cache and messages between processes)
```

`server.js` starts the four other programs and restarts any that stop.

**Files on the server**

| Path | Contents |
| --- | --- |
| `~/tabbycat/src` | The code, a copy of your Git branch |
| `~/tabbycat/src/cpanel` | The scripts described in this guide |
| `~/tabbycat/tabbycat.env` | Settings and secrets. Never put this in Git |
| `~/tabbycat/backups` | Database backups |
| `~/tabbycat/logs` | `web`, `websockets`, `worker`, `cache`, `supervisor` and build logs |
| `~/tabbycat/venv` | Python packages |
| `~/tabbycat/valkey` | The cache server program |
| `~/tabbycat/run` | Temporary files of the running programs |
| `~/tabbycat-app` | The small cPanel app that loads `server.js` |

The database is `mikaricc_tab` and its user is `mikaricc_tabuser`.

## 5. Installing it again

Use this for a new subdomain on similar hosting, or to rebuild after a loss. Replace `tab.example.com` with the real address.

### 5.1 Check the hosting first

```bash
psql --version                                   # 13 or newer
ls /opt/alt | grep -E '^python311$|nodejs24'     # both must be listed
command -v gcc make git pg_dump pg_restore       # five paths
ls /usr/sbin/cloudlinux-selector
```

You also need Terminal access, PostgreSQL in cPanel, about 2 GB of free memory, and LiteSpeed as the web server. On hosting without CloudLinux and LiteSpeed these scripts won't work as they are. A VPS with Tabbycat's own Docker setup is then the simpler choice.

### 5.2 Create the subdomain

In cPanel, open **Domeni** and add it, or run:

```bash
uapi SubDomain addsubdomain domain=tab rootdomain=example.com dir=tab.example.com
```

The HTTPS certificate appeared by itself within an hour last time. If it doesn't, open **SSL/TLS** in cPanel or ask the host.

### 5.3 Install

```bash
git clone -b stable-2.12.2-cpanel \
  https://github.com/mikaric-mikaric/domaca-macka ~/tabbycat/src
~/tabbycat/src/cpanel/init.sh tab.example.com Europe/Belgrade
~/tabbycat/src/cpanel/deploy.sh
```

- `init.sh` creates the database, generates the passwords and writes `tabbycat.env`. It runs only once and stops if that file exists.
- `deploy.sh` installs everything else. It took about 4 minutes last time, and it can safely be run again.

### 5.4 Create the administrator before going live

```bash
~/tabbycat/src/cpanel/manage createsuperuser
```

Nothing appears while you type the password. That is normal.

### 5.5 Go live

```bash
mkdir -p ~/tabbycat-app
echo "require(require('path').join(process.env.HOME, 'tabbycat/src/cpanel/server.js'))" \
  > ~/tabbycat-app/app.js
chmod 755 ~/tabbycat-app && chmod 644 ~/tabbycat-app/app.js

/usr/sbin/cloudlinux-selector create --json --interpreter nodejs --version 24 \
  --app-root tabbycat-app --domain tab.example.com --app-uri / \
  --app-mode production --startup-file app.js
```

The last command does the same as **cPanel → Setup Node.js App → Create Application**.

### 5.6 Add the scheduled jobs

In cPanel, open **Cron poslovi** and add these two jobs:

```
17 4 * * *   $HOME/tabbycat/src/cpanel/backup.sh >> $HOME/tabbycat/logs/backup.log 2>&1
*/5 * * * *  curl -fsS -m 60 -o /dev/null https://tab.example.com/ 2>/dev/null
```

### 5.7 Check

```bash
curl -sI https://tab.example.com/ | head -n 1      # expect: HTTP/2 200
tail -n 5 ~/tabbycat/logs/supervisor.log           # expect: four "started" lines
```

Then log in, create a test tournament and change something on the page for allocating rooms or judges. Reload the page. If the change is still there, WebSockets work.

If the old server is gone but you have a backup file, do steps 5.1 to 5.3, restore the file (section 7), and skip 5.4, because the accounts are in the backup.

## 6. Updating

### 6.1 Your own small changes

Make changes in Git, not directly on the server:

1. On your computer, edit the branch, commit and push.
2. On the server, run `~/tabbycat/src/cpanel/deploy.sh --pull`.

The script saves a database backup, updates everything and restarts. The site is unavailable or slow for a few seconds.

### 6.2 Changing a setting

Edit `~/tabbycat/tabbycat.env` in cPanel's file manager, then restart. Write one `NAME=value` per line, without quotes or spaces around `=`.

| Setting | Meaning | Now |
| --- | --- | --- |
| `ALLOWED_HOSTS` | Site addresses, separated by commas | `tab.mikaric.com` |
| `TIME_ZONE` | Time zone | `Europe/Belgrade` |
| `WEB_CONCURRENCY` | Number of web processes. More use more memory | 4 (default) |
| `WEB_THREADS` | Requests handled at once by each process | 4 (default) |
| `PUBLIC_FAST_CACHE_TIMEOUT` | Seconds that frequently changing public pages are cached | 60 (default) |
| `PUBLIC_SLOW_CACHE_TIMEOUT` | Seconds that other public pages are cached | 210 (default) |

Leave `DATABASE_URL`, `REDIS_URL` and `ON_CPANEL` alone. Changing `DJANGO_SECRET_KEY` logs everyone out.

### 6.3 A new Tabbycat version

This needs Git on your computer. The example uses 2.12.3 as an invented version number.

**1. Check whether the new version still fits.** Look in its `Pipfile`:

- **Python:** the server has versions up to 3.13. If it is no longer 3.11, change `PYTHON` in `deploy.sh` and see step 5.
- **Django 5.2:** works with the version-check change used now.
- **Django 6.0 or newer:** needs a newer PostgreSQL. 6.1 needs 15. Don't lower the check for these; ask the host for an upgrade or move to a VPS.

**2. Create a new branch and copy the cPanel changes to it.**

```bash
git clone https://github.com/mikaric-mikaric/domaca-macka
cd domaca-macka
git remote add upstream https://github.com/TabbycatDebate/tabbycat
git fetch upstream --tags
git switch -c stable-2.12.3-cpanel v2.12.3
git cherry-pick v2.12.2..origin/stable-2.12.2-cpanel
```

If Git reports a conflict, it will most likely be in `tabbycat/settings/__init__.py`. Keep the new version's lines and add the `ON_CPANEL` part before the final `else:`. Match the way the lines around it write log messages. Then run `git add` on the file and `git cherry-pick --continue`.

**3. Regenerate the package list.** This step is easy to miss. Without it, the new code runs with the old packages.

```bash
pip install pipenv
pipenv requirements --hash > cpanel/requirements.txt
```

**4. Compare the `worker` line in `Procfile` with `cpanel/server.js`.** The names after `runworker` must be the same in both.

**5. Commit, push and switch the server.** The server's copy knows only one branch, so the new one has to be added first:

```bash
# on your computer
git commit -am "Update package list for 2.12.3"
git push -u origin stable-2.12.3-cpanel

# on the server
cd ~/tabbycat/src
git remote set-branches --add origin stable-2.12.3-cpanel
git fetch --depth 50 origin stable-2.12.3-cpanel
git switch stable-2.12.3-cpanel
~/tabbycat/src/cpanel/deploy.sh
```

If the Python version changed, rename the old packages folder before running `deploy.sh`: `mv ~/tabbycat/venv ~/tabbycat/venv-old`.

### 6.4 Undoing an update

```bash
cd ~/tabbycat/src
git log --oneline -5                 # find the commit that worked
git switch --detach COMMIT
~/tabbycat/src/cpanel/deploy.sh      # without --pull
```

This returns the code, not the database. If the update also changed the database structure, restore the backup made just before the update (section 7) after `git switch` and before `deploy.sh`. Results entered since that backup are lost.

To follow the branch again: `git switch stable-2.12.2-cpanel`.

## 7. Restoring a backup

**This replaces everything in the current database.** Make a fresh backup first, and make sure nobody is entering results.

```bash
~/tabbycat/src/cpanel/backup.sh
ls -lt ~/tabbycat/backups                       # choose a file

DB="$(sed -n 's/^DATABASE_URL=//p' ~/tabbycat/tabbycat.env)"
pg_restore --clean --if-exists --no-owner --single-transaction \
  -d "$DB" ~/tabbycat/backups/FILE && echo RESTORED

~/tabbycat/src/cpanel/manage clearcache
touch ~/tabbycat-app/tmp/restart.txt
```

`--single-transaction` means that if anything fails, nothing is changed. User accounts and passwords also return to what they were at the time of the backup.

If you restore a backup from before an update, `pg_restore` may stop with an error about tables that the update added. Nothing is changed in that case. Create a new, empty PostgreSQL database in cPanel, give `mikaricc_tabuser` all privileges on it, put its name at the end of `DATABASE_URL`, and restore into that one.

## 8. Troubleshooting

Start with these two commands:

```bash
tail -n 20 ~/tabbycat/logs/supervisor.log     # did a program stop or restart?
tail -n 60 ~/tabbycat/logs/web.log            # errors on pages
```

| What you see | Likely cause | What to do |
| --- | --- | --- |
| "Tabbycat is starting or temporarily unavailable" | It is starting, or cannot start | Wait 30 seconds and reload. If it stays, read both logs |
| The same program keeps restarting in `supervisor.log` | An error at startup, often a mistake in `tabbycat.env` | Read the log named after that program |
| `Bad Request (400)` | The address is missing from `ALLOWED_HOSTS` | Add it and restart |
| Pages open, but draw, judge or room edits are not saved | WebSocket problem | Check `websockets.log` and `worker.log`, then restart |
| "Server Error (500)" on one page | An error in Tabbycat | The end of `web.log` names it |
| Restart does nothing | The web server can't read the restart file | Run the `chmod` commands under this table |
| Results are correct in admin but old on public pages | Caching | Wait 3.5 minutes or run `clearcache` |
| `deploy.sh` stops at `git pull` | Files were edited on the server | `git status` in `~/tabbycat/src` shows which |
| Nothing appears when typing a password | Normal behaviour | Type it anyway and press Enter |

```bash
chmod 755 ~/tabbycat-app ~/tabbycat-app/tmp
chmod 644 ~/tabbycat-app/app.js ~/tabbycat-app/tmp/restart.txt
```

To check that nightly backups run, look for a file from about 04:17 in `~/tabbycat/backups`. Errors are written to `~/tabbycat/logs/backup.log`.

## 9. Common pitfalls

Traps 1 to 5 came up during this setup.

1. **Many visitors opening a brand-new tournament at once.** Tabbycat creates the tournament's settings on the first visit. When several first visitors arrived together, 3 requests failed and 11 settings were stored twice. Open the tournament yourself first.
2. **Going live before an administrator exists.** The first visitor can then create the administrator account.
3. **Private file permissions on `tabbycat-app`.** The web server then can't see the restart file, and restarts silently do nothing. `deploy.sh` now sets them correctly.
4. **Same name for the database and its user.** cPanel refuses it. `init.sh` uses two names.
5. **Using "Setup Python App".** Pages would work, but draw, judge and room edits would not be saved.
6. **Using GitHub's "Sync fork" and expecting an update.** That changes `develop`. The site uses `stable-2.12.2-cpanel`.
7. **Putting `develop` on the server.** It needs a newer PostgreSQL.
8. **Forgetting `cpanel/requirements.txt` in an upgrade.** See 6.3, step 3.
9. **Keeping backups only on the server.** If the hosting account is lost, so are they.
10. **Making many backups in one day.** Only the newest 30 are kept, so an old one you need may be deleted. Download it first.
11. **Updating just before or during a tournament.** An update restarts the site and can bring new problems when there is no time to fix them.
12. **Putting `tabbycat.env` or a backup in Git or a chat.** The first contains passwords. Backups contain password hashes and participants' data.
13. **Old software.** PostgreSQL 13 no longer receives updates from its developers. Raise it with the host.

## 10. Nice-to-have options

None of these are set up. They are ordered by how useful they are for tournaments.

### 10.1 Backups outside the server

Until it is automated, download files by hand. For automation, a common choice is `rclone`, which copies files to Google Drive or similar storage from a cron job. Use a private folder, because backups contain personal data.

### 10.2 Hourly backups during a tournament

Add this in **Cron poslovi** on the day, and remove it afterwards:

```
7 * * * *  $HOME/tabbycat/src/cpanel/backup.sh >> $HOME/tabbycat/logs/backup.log 2>&1
```

With 30 files kept, this covers a little over one day.

### 10.3 Uptime alerts

A free monitoring service can open the site every few minutes and notify you when it fails. The current cron job keeps the site awake but doesn't alert anyone.

### 10.4 Email

Email lets Tabbycat send invitations, password resets and notifications to participants.

The code for this is in the branch. Its settings were tested, but no real message was sent.

1. Create a mailbox in **cPanel → Nalozi e-pošte**, for example `tab@mikaric.com`.
2. Add these lines to `~/tabbycat/tabbycat.env`. cPanel shows the correct server name under **Connect Devices** for the mailbox:

```
EMAIL_HOST=MAIL_SERVER
EMAIL_PORT=465
EMAIL_HOST_USER=tab@mikaric.com
EMAIL_HOST_PASSWORD=MAILBOX_PASSWORD
```

3. Run `~/tabbycat/src/cpanel/deploy.sh --pull`. This also installs the email code if the server doesn't have it yet.
4. Send a test:

```bash
~/tabbycat/src/cpanel/manage sendtestemail YOUR_ADDRESS
```

Ask the host about its hourly sending limit before emailing all participants.

### 10.5 Two-factor login for cPanel and GitHub

cPanel access gives full control over the site and its data, and GitHub access controls the code it runs. In cPanel the option is **Dvofaktorska autentifikacija**.

### 10.6 A separate test site

This would let you try updates safely. The scripts don't support it on the same account yet: `init.sh` always uses one database name, and `deploy.sh` always restarts `tabbycat-app`. Both would need a small change.

### 10.7 Moving to a VPS

Consider it if you want the newest Tabbycat, if the host restricts long-running programs, or if tournaments grow well beyond 100 visitors. You would then be responsible for system updates and security.

## 11. Removing Tabbycat

Download a backup first. The last three steps can't be undone.

1. In **Cron poslovi**, delete the two jobs.
2. In **Setup Node.js App**, delete the app for `tab.mikaric.com`.
3. In **PostgreSQL baze podataka**, delete `mikaricc_tab` and `mikaricc_tabuser`.
4. In the file manager, delete the folders `tabbycat` and `tabbycat-app`.
5. In **Domeni**, remove the subdomain.
