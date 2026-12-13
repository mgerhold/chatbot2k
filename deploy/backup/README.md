# Backups of the deployed instance

`backup_chatbot2k.sh` packs everything the deployed bot needs into a ZIP file, encrypts it with
[age](https://age-encryption.org) and uploads it to OneDrive with rclone. `restore_chatbot2k.sh`
puts such a backup back in place.

## What is backed up

All paths are relative to the deployment directory (`/var/www/vhosts/coder2k.net/chatbot2k`):

| Path | Contents |
|---|---|
| `storage/database.sqlite` | The database, as a consistent snapshot taken with SQLite's online backup API while the bot keeps running |
| `static/` | Soundboard and entrance-sound files (`static/soundboard/`) and the static files served by the bot |
| `data/` | Files read by scripts (`DATA_ROOT_PATH`) |
| `.env` | All secrets, including the Twitch tokens that the bot refreshes itself |
| `compose.yml`, `deploy.env` | Enough to set up the bot on a fresh server |
| `manifest.txt` | Time, host, running image and Alembic revision (informational) |

The Docker image itself is not backed up; it can be pulled again from GHCR.

## Encryption

Backups are encrypted for a single age public key, which is hard-coded in `backup_chatbot2k.sh`.
The server can create backups but cannot read them. The private key
(`AGE-SECRET-KEY-1...`) is only kept in the password vault. Without it, no backup can be restored.

To decrypt a backup by hand (e.g. on your own machine):

```bash
age --decrypt --identity key.txt --output backup.zip chatbot2k-backup-20261213T033000Z.zip.age
```

## Schedule and retention

| Kind | When | File name | OneDrive folder | Kept on the server | Kept in OneDrive |
|---|---|---|---|---|---|
| Weekly backup | Sundays 03:30 (cron) | `chatbot2k-backup-<UTC timestamp>.zip.age` | `Strato-Server/chatbot2k_backups/` | last 5 | forever |
| Pre-deploy snapshot | before every deploy | `chatbot2k-pre-deploy-<UTC timestamp>.zip.age` | `Strato-Server/chatbot2k_backups/pre-deploy/` | last 5 | 90 days |

Local copies live in `/var/backups/chatbot2k/`. If a weekly upload fails, the script exits with an
error, so cron sends a failure mail. If the upload of a pre-deploy snapshot fails, the deploy still
goes ahead because the local copy is enough for a rollback. If creating the snapshot itself fails,
the deploy is aborted.

## Installation on the server

As root:

1. Install the scripts (the server needs `age`, `zip`, `unzip`, `python3` and an rclone remote named
   `onedrive`):

   ```bash
   install -o root -g root -m 0755 backup_chatbot2k.sh restore_chatbot2k.sh /usr/local/bin/
   ```

2. Add the weekly job to root's crontab (`crontab -e`):

   ```
   30 3 * * 0 /usr/local/bin/backup_chatbot2k.sh >> /var/log/backup_chatbot2k.log 2>&1 || printf "To: you@example.com\nSubject: chatbot2k backup FAILED on $(hostname)\n\nSee /var/log/backup_chatbot2k.log\n" | /usr/sbin/sendmail -t
   ```

3. Allow the deploy user to take a pre-deploy snapshot, and nothing else, with
   `visudo -f /etc/sudoers.d/chatbot2k-backup`:

   ```
   deploy-chatbot2k ALL=(root) NOPASSWD: /usr/local/bin/backup_chatbot2k.sh --pre-deploy
   ```

4. In the forced-command deploy script `/usr/local/bin/deploy-chatbot2k.sh`, take the snapshot
   right before pulling the new image:

   ```bash
   sudo -n /usr/local/bin/backup_chatbot2k.sh --pre-deploy

   docker compose --env-file deploy.env pull
   ```

5. Run a first backup by hand and check that it shows up in OneDrive:

   ```bash
   /usr/local/bin/backup_chatbot2k.sh
   ```

After changing a script in this repository, repeat step 1.

## Restoring

As root on the server:

```bash
restore_chatbot2k.sh --list                                         # local and OneDrive backups
restore_chatbot2k.sh chatbot2k-backup-20261213T033000Z.zip.age      # by name (downloaded if needed)
restore_chatbot2k.sh /path/to/chatbot2k-backup-20261213T033000Z.zip.age
```

The script:

1. downloads the backup from OneDrive if it is not on the server,
2. asks for the private key (input is hidden; the key is never written to disk) and decrypts the
   backup,
3. shows the manifest and asks you to type `restore`,
4. stops the bot and moves the current `.env`, `compose.yml`, `deploy.env`, `storage/`, `static/`
   and `data/` to `pre-restore-<timestamp>/` in the deployment directory,
5. puts the backed-up files in place, owned by the owner of the deployment directory, and
6. starts the bot again. On startup, the bot migrates an older database to the current schema.

Delete the `pre-restore-<timestamp>/` directory once everything works; it contains secrets.

On a fresh server, install Docker, `age` and `unzip`, create the `deploy-chatbot2k` user, copy
`restore_chatbot2k.sh` and the backup file to the server and run the script with the path to the
backup. It creates the deployment directory if it does not exist.
