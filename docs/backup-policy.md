# Backup and restore

The optional `backup` profile saves the database and application configuration
in an encrypted restic repository. The database holds profiles, recent
episodes, the event journal, jobs and transcripts. Manage model weights,
audio caches and custom video assets separately.

The backup uses a SQLCipher export and verifies database integrity.
Keep the database key with the corresponding database. The complete
configuration, including that key, is stored inside the encrypted snapshot.

## Configuration

- Set `BACKUP_PASSWORD` and save a separate recovery copy of the password.
- Set `YANDEX_DISK_TARGET` to the restic repository URI and configure the
  matching remote in `BACKUP_RCLONE_DIR/rclone.conf`.
- Choose a private `BACKUP_STAGE` outside the checkout. Restrict access to
  the staging directory and the repository credentials.
- Optional backup settings can go in the ignored file
  `deploy/private-local/backup.defaults`. Its values override `.env` for the
  backup service. Keep required credentials in `.env` for the wrapper scripts.
- `BACKUP_HOST` selects a stable snapshot label for backup, retention and
  restore. Use the existing label if you already have snapshots.
- Adjust `BACKUP_KEEP_DAILY` and `BACKUP_KEEP_WEEKLY` to suit your policy.

Keep credentials out of Git. Do not initialize a new repository over an
existing backup. Run `scripts/backup.sh --build` for the first backup and
`scripts/backup.sh` for subsequent runs. Schedule maintenance using
`scripts/restic-maintenance.sh weekly` and `scripts/restic-maintenance.sh monthly`.
Copy the example units without their `.example` suffix and adapt the files in [deploy/systemd](../deploy/systemd/) to your service
account and installation directory. Avoid overlapping jobs.

## Validate a restore

Run `scripts/restore.sh validate latest` to check a snapshot in staging.
Compare the restored counts with the manifest. For an older snapshot, supply
its ID instead of `latest`. Validation leaves the running database untouched.

To recover an installation, first preserve the current data. Restore the
selected snapshot into a separate private directory, check its contents and
stop all writers before replacing the database. Restore the matching settings
and permissions. Start a single bot instance and confirm successful polling
and access to an existing transcript.
