# Tabbycat on cPanel hosting

Tabbycat 2.12.2 with the additions needed for shared hosting with CloudLinux, LiteSpeed and
PostgreSQL 13. Tabbycat's own code is unchanged; everything extra is in this folder and
`tabbycat/settings/cpanel.py`.

See [GUIDE.md](GUIDE.md) for the full guide: reasons, updates, restoring and troubleshooting.

| File | Purpose |
| --- | --- |
| `server.js` | Runs as the cPanel Node.js app. Starts Tabbycat's processes and forwards pages and WebSockets to them. |
| `init.sh` | One-time setup: database and `~/tabbycat/tabbycat.env` (settings and secrets, not in Git). |
| `deploy.sh` | Installs or updates everything. `--pull` fetches the newest commit first. |
| `manage` | Runs Tabbycat management commands. |
| `backup.sh` | Saves the database to `~/tabbycat/backups`, keeping the newest 30. |

## Common tasks

    ~/tabbycat/src/cpanel/manage changepassword NAME     # set a password
    ~/tabbycat/src/cpanel/manage createsuperuser         # add an administrator
    ~/tabbycat/src/cpanel/deploy.sh --pull               # update
    ~/tabbycat/src/cpanel/backup.sh                      # back up now
    touch ~/tabbycat-app/tmp/restart.txt                 # restart
    tail ~/tabbycat/logs/*.log                           # logs

## New installation

    git clone -b stable-2.12.2-cpanel https://github.com/mikaric-mikaric/domaca-macka ~/tabbycat/src
    ~/tabbycat/src/cpanel/init.sh tab.example.com Europe/Belgrade
    ~/tabbycat/src/cpanel/deploy.sh
    ~/tabbycat/src/cpanel/manage createsuperuser

Create the administrator before the site goes public: until an account exists, Tabbycat lets
the first visitor create it.

Then add a Node.js app in cPanel with application root `tabbycat-app` and startup file `app.js`:

    require(require('path').join(process.env.HOME, 'tabbycat/src/cpanel/server.js'))

and two cron jobs, to keep the site running and to back up nightly:

    */5 * * * * curl -fsS -m 60 -o /dev/null https://tab.example.com/ 2>/dev/null
    17 4 * * * $HOME/tabbycat/src/cpanel/backup.sh

## Limits

- Keep one copy of the database outside the server too, especially during a tournament.
- Email is off until `EMAIL_HOST`, `EMAIL_HOST_USER` and `EMAIL_HOST_PASSWORD` are in
  `tabbycat.env`. Optional: `EMAIL_PORT` (465 by default, or 587) and `DEFAULT_FROM_EMAIL`.
  Restart afterwards.
- After creating a tournament, open its admin page yourself before sharing the link. Tabbycat
  creates the tournament's settings on the first visit, and several first visitors at the same
  moment can get an error and leave duplicate settings behind.
- Django 5.2 officially supports PostgreSQL 14 and newer. The full test suite passes on 13.
