#!/bin/bash
set -e

# Color output for logs
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

log_info() {
    echo -e "${GREEN}[INFO]${NC} $1"
}

log_warn() {
    echo -e "${YELLOW}[WARN]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# Trap SIGTERM for graceful shutdown
shutdown_handler() {
    log_info "Received shutdown signal, attempting graceful shutdown..."
    
    # Check if rsnapshot is running
    if [ -f /backup/.rsnapshot.pid ]; then
        PID=$(cat /backup/.rsnapshot.pid)
        if kill -0 "$PID" 2>/dev/null; then
            log_info "Rsnapshot (PID: $PID) is running, waiting up to 30 seconds..."
            
            # Wait up to 30 seconds for rsnapshot to finish
            for i in {1..30}; do
                if ! kill -0 "$PID" 2>/dev/null; then
                    log_info "Rsnapshot finished gracefully"
                    break
                fi
                sleep 1
            done
            
            # If still running, log warning
            if kill -0 "$PID" 2>/dev/null; then
                log_warn "Rsnapshot still running after 30s, forcing shutdown"
            fi
        fi
    fi
    
    log_info "Shutting down container"
    exit 0
}

trap shutdown_handler SIGTERM SIGINT

# Set default values for environment variables
export UID=${UID:-1000}
export GID=${GID:-1000}
export TZ=${TZ:-UTC}
export CRON_10MIN=${CRON_10MIN:-"*/10 * * * *"}
export CRON_HOURLY=${CRON_HOURLY:-"0 * * * *"}
export CRON_DAILY=${CRON_DAILY:-"30 3 * * *"}
export CRON_WEEKLY=${CRON_WEEKLY:-"0 4 * * 0"}
export CRON_MONTHLY=${CRON_MONTHLY:-"30 4 1 * *"}
export RETAIN_10MIN=${RETAIN_10MIN:-144}
export RETAIN_HOURLY=${RETAIN_HOURLY:-168}
export RETAIN_DAILY=${RETAIN_DAILY:-90}
export RETAIN_WEEKLY=${RETAIN_WEEKLY:-52}
export RETAIN_MONTHLY=${RETAIN_MONTHLY:-24}
export TELEGRAM_BOT_TOKEN=${TELEGRAM_BOT_TOKEN:-""}
export TELEGRAM_CHAT_ID=${TELEGRAM_CHAT_ID:-""}
export SSH_KEY_PATH=${SSH_KEY_PATH:-"/home/backupuser/.ssh/ssh-key"}
export DELETION_NOTIFICATION_INTERVAL=${DELETION_NOTIFICATION_INTERVAL:-14}

log_info "Starting backup container setup..."

# Update user/group IDs if they differ from defaults
CURRENT_UID=$(id -u backupuser)
CURRENT_GID=$(id -g backupuser)

log_info "Starting backup container setup..."

# Update user/group IDs if they differ from defaults
CURRENT_UID=$(id -u backupuser)
CURRENT_GID=$(id -g backupuser)

if [ "$UID" != "$CURRENT_UID" ] || [ "$GID" != "$CURRENT_GID" ]; then
    log_info "Updating backupuser UID:GID to $UID:$GID"
    
    # If target UID exists, remove that user first (except backupuser itself)
    if id "$UID" >/dev/null 2>&1; then
        EXISTING_USER=$(id -nu "$UID")
        if [ "$EXISTING_USER" != "backupuser" ]; then
            log_info "Removing existing user $EXISTING_USER with UID $UID"
            userdel "$EXISTING_USER" 2>/dev/null || true
        fi
    fi
    
    # If target GID exists, remove that group first (except backupuser group)
    if getent group "$GID" >/dev/null 2>&1; then
        EXISTING_GROUP=$(getent group "$GID" | cut -d: -f1)
        if [ "$EXISTING_GROUP" != "backupuser" ]; then
            log_info "Removing existing group $EXISTING_GROUP with GID $GID"
            groupdel "$EXISTING_GROUP" 2>/dev/null || true
        fi
    fi
    
    # Now update backupuser
    groupmod -g "$GID" backupuser 2>/dev/null || true
    usermod -u "$UID" -g "$GID" backupuser 2>/dev/null || true
    
    log_info "Updated backupuser to $(id backupuser)"
fi

# Set timezone
if [ -f "/usr/share/zoneinfo/$TZ" ]; then
    ln -sf "/usr/share/zoneinfo/$TZ" /etc/localtime
    echo "$TZ" > /etc/timezone
    log_info "Timezone set to $TZ"
else
    log_warn "Timezone $TZ not found, using UTC"
fi

# Create necessary directories
mkdir -p /backup/logs /backup/snapshots
chown -R "$UID:$GID" /backup
chmod -R 0770 /backup

# Validate SSH key
if [ ! -f "$SSH_KEY_PATH" ]; then
    log_error "SSH key not found at /backup/ssh-key"
    log_error "Please mount your SSH key with: -v /path/to/key:$SSH_KEY_PATH:ro"
    exit 1
fi

# Check SSH key permissions (should be 600 or 400)
SSH_KEY_PERMS=$(stat -c %a "$SSH_KEY_PATH")
if [ "$SSH_KEY_PERMS" != "600" ] && [ "$SSH_KEY_PERMS" != "400" ]; then
    log_error "SSH key has incorrect permissions: $SSH_KEY_PERMS"
    log_error "SSH key must have permissions 600 or 400"
    log_error "Fix with: chmod 600 /path/to/your/ssh-key"
    exit 1
fi
log_info "SSH key validated"

# Validate backup directory is writable
if ! su - backupuser -c "touch /backup/.write-test 2>/dev/null"; then
    log_error "Backup directory /backup is not writable by user $UID:$GID"
    exit 1
fi
rm -f /backup/.write-test

# Validate required environment variables for Python script
REQUIRED_VARS=("VPS_HOST" "VPS_PORT" "VPS_USER" "VPS_SSH_FINGERPRINT" "TELEGRAM_BOT_TOKEN" "TELEGRAM_CHAT_ID")
for var in "${REQUIRED_VARS[@]}"; do
    if [ -z "${!var}" ]; then
        log_error "Required environment variable $var is not set"
        exit 1
    fi
done

log_info "Configuration validated successfully"

# Create cron file with environment variables
log_info "Setting up cron jobs..."
CRON_FILE="/tmp/backup-cron"

cat > "$CRON_FILE" << EOF
# Environment variables for cron
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
TZ=$TZ
UID=$UID
GID=$GID
VPS_HOST=$VPS_HOST
VPS_PORT=$VPS_PORT
VPS_USER=$VPS_USER
VPS_SSH_FINGERPRINT=$VPS_SSH_FINGERPRINT
VPS_NAME=$VPS_NAME
RETAIN_10MIN=$RETAIN_10MIN
RETAIN_HOURLY=$RETAIN_HOURLY
RETAIN_DAILY=$RETAIN_DAILY
RETAIN_WEEKLY=$RETAIN_WEEKLY
RETAIN_MONTHLY=$RETAIN_MONTHLY
BACKUP_SOURCES=${BACKUP_SOURCES:-/etc,/home}
TELEGRAM_BOT_TOKEN=${TELEGRAM_BOT_TOKEN:-24}
TELEGRAM_CHAT_ID=${TELEGRAM_CHAT_ID:-24}
SSH_KEY_PATH=${SSH_KEY_PATH:-"/home/backupuser/.ssh/ssh-key"}
DELETION_NOTIFICATION_INTERVAL=$DELETION_NOTIFICATION_INTERVAL

# Backup schedules
$CRON_10MIN /usr/bin/python3 /usr/local/bin/backup_script.py >> /backup/logs/cron.log 2>&1
$CRON_HOURLY /usr/bin/rsnapshot -c /backup/rsnapshot.conf hourly >> /backup/logs/cron.log 2>&1
$CRON_DAILY /usr/bin/rsnapshot -c /backup/rsnapshot.conf daily >> /backup/logs/cron.log 2>&1
$CRON_WEEKLY /usr/bin/rsnapshot -c /backup/rsnapshot.conf weekly >> /backup/logs/cron.log 2>&1
$CRON_MONTHLY /usr/bin/rsnapshot -c /backup/rsnapshot.conf monthly >> /backup/logs/cron.log 2>&1

EOF

# Install cron jobs for backupuser
crontab -u backupuser "$CRON_FILE"
rm "$CRON_FILE"

log_info "Cron jobs installed:"
crontab -u backupuser -l | grep -v "^#" | grep -v "^$"

# Tail log file to container stdout
log_info "Container ready, tailing logs..."
touch /backup/logs/backup_script.log /backup/logs/cron.log
chown -R "$UID:$GID" /backup/logs/ /home/backupuser
chmod 0770 /backup/logs/backup_script.log /backup/logs/cron.log

# Run Python script once on startup
log_info "Running initial backup setup..."
if ! su -p backupuser -c "cd /backup && /usr/bin/python3 /usr/local/bin/backup_script.py setup"; then
    log_error "Initial backup setup failed - check logs at /backup/logs/backup_script.log"
    exit 1
fi

log_info "Initial setup complete"

# Start cron
log_info "Starting cron daemon..."
cron

# Tail both backup and cron logs, keep container running
tail -F /backup/logs/backup_script.log /backup/logs/cron.log 2>/dev/null &

# Wait indefinitely (trap will handle shutdown)
wait

