FROM ubuntu:24.04

# Install required packages
RUN apt-get update && \
    apt-get install -y \
    rsnapshot \
    openssh-client \
    cron \
    python3 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Copy Python script
COPY backup_script.py /usr/local/bin/backup_script.py
RUN chmod +x /usr/local/bin/backup_script.py

# Copy entrypoint script
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Create backup user with high UID/GID to avoid conflicts (will be overridden at runtime)
RUN groupadd -g 9999 backupuser || true && \
    useradd -u 9999 -g 9999 -m -s /bin/bash backupuser || true

# Set working directory
WORKDIR /backup

# Health check - verify log was updated recently (default: within 25 hours)
HEALTHCHECK --interval=1h --timeout=10s --start-period=5m --retries=3 \
    CMD [ -f /backup/logs/backup.log ] && \
        [ $(find /backup/logs/backup.log -mmin -1500 -print 2>/dev/null) ] || exit 1

ENTRYPOINT ["/entrypoint.sh"]

