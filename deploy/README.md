# Scheduled PostgreSQL backup (systemd)

These units run `scripts/backup_db.sh` once a day at 03:17 UTC. The database
URL is read from an environment file, never from the unit or the command line.

## Install

1. Copy the units:

   ```sh
   sudo install -m 0644 deploy/factory-backup.service /etc/systemd/system/
   sudo install -m 0644 deploy/factory-backup.timer /etc/systemd/system/
   ```

2. Create the environment file (owner `root`, mode `0600`):

   ```sh
   sudo install -d -m 0755 /etc/factory
   sudo install -m 0600 /dev/null /etc/factory/backup.env
   sudoedit /etc/factory/backup.env
   ```

   Content:

   ```sh
   FACTORY_DB_URL=postgresql+psycopg://factory:secret@localhost:5432/factory
   ```

   Optional overrides, also in this file:

   ```sh
   FACTORY_BACKUP_REPO_DIR=/opt/translation-factory
   FACTORY_BACKUP_DEST=/srv/backups/factory
   ```

   Edit `User=` in the service if the repository is not owned by `factory`.
   `pg_dump` must be installed on the host (`postgresql-client`).

3. Enable the timer:

   ```sh
   sudo systemctl daemon-reload
   sudo systemctl enable --now factory-backup.timer
   ```

## Verify

```sh
systemctl list-timers factory-backup.timer
sudo systemctl start factory-backup.service
journalctl -u factory-backup.service -n 50 --no-pager
```

A successful run ends with the absolute path of the new dump. The service logs
the URL with its password masked as `***`; the environment file itself must stay
outside the repository and out of `journalctl`.

## Retention and off-host copies

The timer creates one dump per day; it does not delete old ones. Add a retention
job (for example `find /srv/backups/factory -maxdepth 1 -name 'factory-*.dump'
-mtime +30 -delete`) and copy dumps off the host. Dumps contain the whole
database, including encrypted LLM keys, so keep the directory `0600`/`0700`,
unserved, and out of git.

Test a restore with `scripts/restore_db.sh` on a disposable database before
trusting the backups; see `docs/deployment.md`.
