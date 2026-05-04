# rsnapshot-ssh-telegram

A Dockerized, pull-style backup solution using [rsnapshot](https://rsnapshot.org/) over SSH. Designed for high-frequency snapshots (as often as every 10 minutes) with deep retention, deletion tracking, and Telegram notifications.

> **Note:** While an image is occasionally pushed to Docker Hub (`max1r/rsnapshot-ssh-telegram`), **building from source is recommended** to ensure you have the latest updates, security patches, and base image revisions.

## Features

- **Pull-style backups** via SSH — the backup server initiates connections; no inbound access is required on the target.
- **High-frequency snapshots** — 10-minute, hourly, daily, weekly, and monthly intervals.
- **Deep retention** — configurable retention for each interval (e.g., 24 months of monthly snapshots).
- **Deletion tracking** — detects files removed from the source and logs them, with periodic Telegram summaries.
- **Anomaly detection** — alerts on sudden backup size spikes (potential ransomware indicator).
- **SSH hardening** — strict host key checking with SHA256 fingerprint verification.
- **Telegram integration** — real-time alerts for failures, deletions, and anomalies.
- **Graceful shutdowns** — waits for in-flight rsnapshot processes on container stop.

## Quick Start

### 1. Clone and build

```bash
git clone https://github.com/YOURUSER/rsnapshot-ssh-telegram.git
cd rsnapshot-ssh-telegram
docker build -t rsnapshot-ssh-telegram:latest .
```

### 2. Prepare your SSH key and backup directory

```bash
mkdir -p ./backup-data
chmod 600 /path/to/your/backup-key
```

The key **must** have permissions `600` or `400`; the container validates this on startup.

### 3. Configure and run

Copy `example-docker-compose.yml` to `docker-compose.yml` and fill in your values:

```yaml
services:
  backup:
    image: rsnapshot-ssh-telegram:latest
    build: .
    container_name: backup-server
    restart: unless-stopped
    volumes:
      - /path/to/backup-key:/home/backupuser/.ssh/ssh-key:ro
      - ./backup-data:/backup
    environment:
      - UID=1000
      - GID=1000
      - TZ=Europe/Berlin
      - VPS_HOST=203.0.113.10
      - VPS_PORT=22
      - VPS_USER=root
      - VPS_SSH_FINGERPRINT=SHA256:xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
      - VPS_NAME=production-vps
      - TELEGRAM_BOT_TOKEN=123456:ABC-DEF...
      - TELEGRAM_CHAT_ID=-100123456789
      - BACKUP_SOURCES=/etc,/home,/var/www
```

Start the container:

```bash
docker compose up -d
```

Logs are streamed to container stdout and written to `/backup/logs/`.

## Configuration

All behavior is driven by environment variables.

| Variable | Required | Default | Description |
|---|---|---|---|
| `VPS_HOST` | Yes | — | IP or hostname of the server to back up. |
| `VPS_PORT` | Yes | — | SSH port of the remote server. |
| `VPS_USER` | Yes | — | SSH username. |
| `VPS_SSH_FINGERPRINT` | Yes | — | Expected SHA256 host key fingerprint (e.g., `SHA256:...`). |
| `TELEGRAM_BOT_TOKEN` | Yes | — | Bot token from @BotFather. |
| `TELEGRAM_CHAT_ID` | Yes | — | Target chat ID or group ID for alerts. |
| `DELETION_NOTIFICATION_INTERVAL` | No | `14` | Days between deletion summary reports. |
| `VPS_NAME` | No | — | Friendly name used in Telegram notifications. |
| `BACKUP_SOURCES` | No | `/etc,/home` | Comma-separated list of remote paths to back up. |
| `SSH_KEY_PATH` | No | `/home/backupuser/.ssh/ssh-key` | Path to the private key inside the container. |
| `RETAIN_10MIN` | No | `144` | Number of 10-minute snapshots to keep. |
| `RETAIN_HOURLY` | No | `168` | Number of hourly snapshots to keep. |
| `RETAIN_DAILY` | No | `90` | Number of daily snapshots to keep. |
| `RETAIN_WEEKLY` | No | `52` | Number of weekly snapshots to keep. |
| `RETAIN_MONTHLY` | No | `24` | Number of monthly snapshots to keep. |
| `CRON_10MIN` | No | `*/10 * * * *` | Cron expression for 10-minute backups. |
| `CRON_HOURLY` | No | `0 * * * *` | Cron expression for hourly rotation. |
| `CRON_DAILY` | No | `30 3 * * *` | Cron expression for daily rotation. |
| `CRON_WEEKLY` | No | `0 4 * * 0` | Cron expression for weekly rotation. |
| `CRON_MONTHLY` | No | `30 4 1 * *` | Cron expression for monthly rotation. |
| `UID` | No | `1000` | User ID to run backups as. |
| `GID` | No | `1000` | Group ID to run backups as. |
| `TZ` | No | `UTC` | Container timezone. |

## SSH Key Setup

1. Generate a dedicated key pair:
   ```bash
   ssh-keygen -t ed25519 -f backup-key -N ""
   ```
2. Install the public key on your target server (`~/.ssh/authorized_keys`).
3. Set strict permissions on the host:
   ```bash
   chmod 600 /path/to/backup-key
   ```
4. Get the server's SHA256 fingerprint:
   ```bash
   ssh-keyscan -p <port> -t rsa,ecdsa,ed25519 <host>
   # or
   ssh-keygen -lf <(ssh-keyscan -t ed25519 <host> 2>/dev/null)
   ```
   Set `VPS_SSH_FINGERPRINT` to the `SHA256:...` value.

## Telegram Setup

1. Message [@BotFather](https://t.me/botfather) on Telegram to create a bot and get your **Bot Token**.
2. Start a chat with your bot (or add it to a group).
3. Get your **Chat ID**:
   - For direct messages: visit `https://api.telegram.org/bot<TOKEN>/getUpdates` and look for `"chat":{"id":123456789`.
   - For groups, the ID is typically a negative number (e.g., `-100123456789`).

Set both values as `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.

## Retention Policy

rsnapshot uses a rotating snapshot system. Each interval retains a fixed number of snapshots before the oldest is rotated out.

- **10-minute**: Default 144 snapshots = 24 hours of granularity.
- **Hourly**: Default 168 snapshots = 7 days.
- **Daily**: Default 90 snapshots = 3 months.
- **Weekly**: Default 52 snapshots = 1 year.
- **Monthly**: Default 24 snapshots = 2 years.

To customize, override the `RETAIN_*` environment variables. Storage usage scales with the number of snapshots and the change rate of your data; rsnapshot uses hard links for unchanged files, so only deltas consume extra space.

## Monitoring & Alerts

The script sends Telegram alerts for:

- **Backup failures** — SSH connection issues or rsnapshot errors.
- **Deletion reports** — Summary of files deleted from the source, sent at a configurable interval (default: every 14 days).
- **Anomalous growth** — If the backup grows by more than 5 GB in a single interval, a critical alert is fired (potential ransomware encryption).

Logs are written to:
- `/backup/logs/backup_script.log` — Main backup script output.
- `/backup/logs/cron.log` — Cron execution output.

## Security Notes

- **Host key verification** is enforced. The container refuses to connect if the remote fingerprint does not match `VPS_SSH_FINGERPRINT`.
- **Strict key permissions** are enforced on startup. The container exits if the SSH key is too permissive.
- **Pull-only architecture** means the backup server never exposes an inbound port.
- **Least-privilege user** — Backups run as a non-root user (`backupuser`) inside the container, with configurable UID/GID to match host ownership.

## Troubleshooting

| Issue | Solution |
|---|---|
| `SSH key has incorrect permissions` | Run `chmod 600 /path/to/key` on the host before mounting. |
| `Host key fingerprint mismatch` | Verify the remote fingerprint with `ssh-keyscan` and update `VPS_SSH_FINGERPRINT`. |
| Container exits immediately | Check that all required environment variables are set. The entrypoint validates them on startup. |
| No Telegram alerts | Ensure `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are correct. Check `/backup/logs/backup_script.log`. |
| Backup directory not writable | Ensure the mounted `/backup` volume is writable by the configured `UID`/`GID`. |

## License

[MIT](LICENSE)
