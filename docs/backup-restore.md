# Backups & restore

The `backup` service in `docker-compose.yaml` (code in `backup/`) copies the
database every night at 03:00 UTC, checks the copy is readable, encrypts it
with `BACKUP_PASSPHRASE` and uploads it to the Cloudflare R2 bucket
`tetherle-backups`:

| Folder     | Written                      | Lifecycle rule deletes after |
|------------|------------------------------|------------------------------|
| `daily/`   | every night                  | 8 days                       |
| `weekly/`  | Sundays                      | 30 days                      |
| `monthly/` | the 1st of each month        | 190 days                     |
| `manual/`  | `backup.sh manual` (deploys) | 30 days                      |

The script never deletes anything; the bucket's lifecycle rules do.
Each nightly run reports to `HEALTHCHECK_URL` (healthchecks.io), which emails
you when no successful backup has arrived for over a day.

**Not in the backup:** the production `.env`. Keep a copy of it in your
password manager. `SECRET_KEY` in particular can't be replaced without logging
everyone out and resetting anonymous players, and without `BACKUP_PASSPHRASE`
the backups can't be opened by anyone.

---

## One-time setup

### 1. R2 API token
Cloudflare dashboard → **R2** → **Manage API tokens** → **Create API token**:
- Permissions: **Object Read & Write**
- Specify bucket: **tetherle-backups** only
- Create, then copy the **Access Key ID** and **Secret Access Key** (shown
  once) and the **Account ID** (also on the R2 overview page).

### 2. Lifecycle rules
R2 → `tetherle-backups` → **Settings** → **Object lifecycle rules**, add one
rule per row of the table above: prefix `daily/` → delete after 8 days, and so on.

Optional: if the bucket settings offer **Bucket lock rules**, add one for
7 days on the whole bucket. Then even someone who takes over the server can't
delete recent backups.

### 3. healthchecks.io
Create a check with period **1 day**, grace **2 hours**; copy its ping URL
(`https://hc-ping.com/<uuid>`).

### 4. Production `.env`
```
BACKUP_PASSPHRASE=<long passphrase — also in your password manager>
R2_ACCOUNT_ID=<account id>
R2_ACCESS_KEY_ID=<access key id>
R2_SECRET_ACCESS_KEY=<secret access key>
HEALTHCHECK_URL=https://hc-ping.com/<uuid>
```

### 5. Deploy and check
```bash
docker compose up -d --build
docker compose logs backup               # "scheduled daily at 03:00 UTC"
docker compose exec backup backup.sh manual
```
The manual run should end with `backup: uploaded manual/...` and `done`; the
file appears under `manual/` in the R2 dashboard.

---

## Every deploy

```bash
docker compose exec backup backup.sh manual
# ...then deploy as usual
```

---

## Restore drill (every few months, on your laptop)

Proves the backups actually work. Touches nothing on the server.

```bash
# 1. Download the newest file from R2 → tetherle-backups → daily/ (dashboard
#    "Download" button), then decrypt it (asks for BACKUP_PASSPHRASE):
gpg -d -o db.dump tetherle-<date>.dump.gpg

# 2. Load it into a throwaway database:
docker run -d --rm --name restore_drill -p 5434:5432 \
  -e POSTGRES_USER=tetherle -e POSTGRES_PASSWORD=drill -e POSTGRES_DB=tetherle_db \
  postgres:16-alpine
sleep 5
docker cp db.dump restore_drill:/tmp/db.dump
docker exec restore_drill pg_restore -U tetherle -d tetherle_db --no-owner /tmp/db.dump

# 3. Check the numbers look like production:
docker exec restore_drill psql -U tetherle -d tetherle_db -c \
  "select (select count(*) from daily_puzzle) puzzles,
          (select count(*) from puzzle_progress) progress,
          (select count(*) from app_user) accounts"

# 4. Optional: play against it (Ctrl+C to stop):
DATABASE_URL=postgresql://tetherle:drill@localhost:5434/tetherle_db g_env/bin/uvicorn app:app --port 8010
#    → http://localhost:8010 shows production's puzzles

# 5. Clean up — db.dump is unencrypted player data:
docker stop restore_drill
rm db.dump tetherle-*.dump.gpg
```

---

## Restoring production (emergency)

On the VPS, in `~/tetherle`:

```bash
# 1. See what's there and pick a file (newest is last):
docker compose exec backup rclone lsf r2:tetherle-backups/daily/
#    (or manual/, weekly/, monthly/)

# 2. Download + decrypt it inside the backup container:
docker compose exec backup sh -c 'rclone copyto r2:tetherle-backups/daily/<FILE> /tmp/b.gpg &&
  printf %s "$BACKUP_PASSPHRASE" | gpg --batch --pinentry-mode loopback --passphrase-fd 0 -d -o /tmp/db.dump /tmp/b.gpg'
docker compose cp backup:/tmp/db.dump ./db.dump

# 3. Keep a copy of the current (broken) state, just in case:
docker compose exec backup backup.sh manual

# 3b. Save the list of deleted accounts from the live database, if it still
#     answers — the backup only knows deletions made before it was taken:
docker compose exec -T db pg_dump -U tetherle -d tetherle_db -t deleted_account \
  --data-only --inserts --on-conflict-do-nothing > deleted_accounts.sql

# 4. Stop the game, replace the database, start again:
docker compose stop web
docker compose exec -T db psql -U tetherle -d postgres \
  -c "DROP DATABASE tetherle_db WITH (FORCE);" -c "CREATE DATABASE tetherle_db OWNER tetherle;"
docker compose cp ./db.dump db:/tmp/db.dump
docker compose exec db pg_restore -U tetherle -d tetherle_db --no-owner /tmp/db.dump
docker compose start web

# 4b. Delete again every account deleted since that backup was made
#     (accounts.py, "Deleting an account"):
docker compose exec -T db psql -q -U tetherle -d tetherle_db < deleted_accounts.sql
docker compose exec web python accounts.py --reapply-deletions
#     If step 3b failed (database gone), find deletions made after the backup
#     in the logs and add them to deleted_account by hand before re-applying:
#     docker compose logs web | grep '"account deleted"'

# 5. Check the site, then delete the unencrypted copies:
rm ./db.dump deleted_accounts.sql
docker compose exec backup rm -f /tmp/db.dump /tmp/b.gpg
docker compose exec db rm -f /tmp/db.dump
```

Players lose whatever happened between that backup and now (at most a day
with the nightly copy).
