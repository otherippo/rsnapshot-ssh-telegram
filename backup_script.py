#!/usr/bin/env python3
"""
Secure backup script using rsnapshot over SSH.
Pulls data from main server to backup server with deletion tracking.
Designed to run every 10 minutes via cron.
"""

import subprocess
import sys
import logging
import os
from pathlib import Path
from datetime import datetime
import json
import hashlib
import urllib.request
import urllib.parse
import base64

# ============================================================================
# CONFIGURATION
# ============================================================================

CONFIG = {
    # SSH connection details
    'ssh_user': os.environ['VPS_USER'],
    'ssh_host': os.environ['VPS_HOST'],  # Main server IP
    'ssh_key': os.environ.get('SSH_KEY_PATH', '/home/backupuser/.ssh/ssh-key'),  # Private key path
    'ssh_port': os.environ['VPS_PORT'],
    'ssh_fingerprint': os.environ['VPS_SSH_FINGERPRINT'],
    'vps_name': os.environ['VPS_NAME'],
    
    # Paths on main server to backup (add all paths you need)
    'remote_paths': os.environ.get('BACKUP_SOURCES', '/etc,/home').split(','),
    
    # Local backup configuration
    'backup_root': '/backup/snapshots',
    'rsnapshot_config': '/backup/rsnapshot.conf',
    'deletion_log': '/backup/deleted_files.json',
    
    # Retention policy (keep as many as possible)
    'retain_10min': int(os.environ.get('RETAIN_10MIN', 144)),      # 24 hours of 10-min snapshots
    'retain_hourly': int(os.environ.get('RETAIN_HOURLY', 168)),     # 7 days of hourly snapshots
    'retain_daily': int(os.environ.get('RETAIN_DAILY', 90)),       # 90 days of daily snapshots
    'retain_weekly': int(os.environ.get('RETAIN_WEEKLY', 52)),      # 52 weeks of weekly snapshots
    'retain_monthly': int(os.environ.get('RETAIN_MONTHLY', 24)),     # 24 months of monthly snapshots
    
    # Logging
    'log_file': '/backup/logs/backup_script.log',
    'log_level': logging.INFO,

    # Size anomaly detection
    'size_growth_threshold_gb': 5.0,  # Alert if growth exceeds this in one interval
    'size_history_file': '/backup/backup_size_history.txt',

    # Telegram configuration
    'telegram_bot_token': os.environ['TELEGRAM_BOT_TOKEN'],      # Get from @BotFather
    'telegram_chat_id': os.environ['TELEGRAM_CHAT_ID'],      # Your chat ID or group chat ID

    # Interval since last "Deletion Report" (days)
    'deletion_notification_interval': int(os.environ.get('DELETION_NOTIFICATION_INTERVAL', 14)),
}

# ============================================================================
# LOGGING SETUP
# ============================================================================

logging.basicConfig(
    level=CONFIG['log_level'],
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(CONFIG['log_file']),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)

# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

def generate_rsnapshot_config():
    """
    Generate rsnapshot configuration file if it doesn't exist.
    This creates a config optimized for frequent snapshots with maximum retention.
    """
    config_path = Path(CONFIG['rsnapshot_config'])
    
    if config_path.exists():
        logger.info(f"Rsnapshot config already exists at {config_path}")
        return
    
    logger.info(f"Generating rsnapshot config at {config_path}")
    
    config_content = f"""# Rsnapshot configuration - AUTO-GENERATED
# DO NOT EDIT MANUALLY - regenerate using backup script

config_version	1.2

# Snapshot root directory
snapshot_root	{CONFIG['backup_root']}/

# External programs
cmd_cp		/usr/bin/cp
cmd_rm		/usr/bin/rm
cmd_rsync	/usr/bin/rsync
cmd_ssh		/usr/bin/ssh
cmd_logger	/usr/bin/logger

# Rsync options - CRITICAL: no --delete flag to preserve deleted files
rsync_short_args	-a
rsync_long_args	--numeric-ids --relative --delete-excluded

# SSH options
ssh_args	-i {CONFIG['ssh_key']} -p {CONFIG['ssh_port']} -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/home/backupuser/.ssh/known_hosts

# Verbose level (1-5)
verbose		2
loglevel	3

# Lockfile to prevent concurrent runs
lockfile	/backup/rsnapshot.pid

# Retention intervals
retain	10min	{CONFIG['retain_10min']}
retain	hourly	{CONFIG['retain_hourly']}
retain	daily	{CONFIG['retain_daily']}
retain	weekly	{CONFIG['retain_weekly']}
retain	monthly	{CONFIG['retain_monthly']}

# Backup points - remote sources via SSH
"""
    
    # Add each remote path as a backup point
    for remote_path in CONFIG['remote_paths']:
        # Create a safe directory name from the path
        safe_name = remote_path.strip('/').replace('/', '_')
        config_content += f"backup\t{CONFIG['ssh_user']}@{CONFIG['ssh_host']}:{remote_path}\t{safe_name}/\n"
    
    # Write config file
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(config_content)
    config_path.chmod(0o600)
    
    logger.info("Rsnapshot config generated successfully")


def verify_ssh_connection():
    """
    Verify SSH connection to main server before attempting backup.
    Sets up known_hosts with expected fingerprint on first run.
    Returns True if connection successful, False otherwise.
    """
    logger.info(f"Verifying SSH connection to {CONFIG['ssh_user']}@{CONFIG['ssh_host']}")
    
    logger.info(f"Verifying SSH connection to {CONFIG['ssh_user']}@{CONFIG['ssh_host']}")
    
    # Set up known_hosts file
    ssh_dir = Path('/home/backupuser/.ssh')
    ##ssh_dir.mkdir(mode=0o700, exist_ok=True)
    known_hosts_file = ssh_dir / 'known_hosts'
    
    # Get expected fingerprint from environment
    expected_fingerprint = os.environ.get('VPS_SSH_FINGERPRINT', '').strip()
    
    if not expected_fingerprint:
        logger.error("VPS_SSH_FINGERPRINT environment variable not set")
        return False
    
    # Check if host key already exists in known_hosts
    host_entry = f"[{CONFIG['ssh_host']}]:{CONFIG['ssh_port']}" if CONFIG['ssh_port'] != 22 else CONFIG['ssh_host']
    
    try:
        # Get the actual host key
        logger.info("Fetching SSH host key...")
        keyscan_result = subprocess.run([
            'ssh-keyscan',
            '-p', str(CONFIG['ssh_port']),
            '-t', 'rsa,ecdsa,ed25519',
            CONFIG['ssh_host']
        ], capture_output=True, text=True, timeout=10)
        
        if keyscan_result.returncode != 0:
            logger.error(f"Failed to fetch host key: {keyscan_result.stderr}")
            return False
        
        # Parse the fetched keys and verify fingerprint
        fetched_keys = [line for line in keyscan_result.stdout.split('\n') 
                       if line and not line.startswith('#')]
        
        if not fetched_keys:
            logger.error("No host keys found")
            return False
        
        # Verify at least one key matches the expected fingerprint
        fingerprint_match = False
        matching_key = None
        
        for key_line in fetched_keys:
            # Calculate fingerprint of this key
            try:
                # Extract just the key part (format: hostname keytype base64key)
                parts = key_line.split()
                if len(parts) >= 3:
                    key_data = parts[2]
                    
                    # Calculate SHA256 fingerprint
                    import base64
                    key_bytes = base64.b64decode(key_data)
                    fingerprint = hashlib.sha256(key_bytes).digest()
                    fingerprint_b64 = base64.b64encode(fingerprint).decode().rstrip('=')
                    fingerprint_str = f"SHA256:{fingerprint_b64}"
                    
                    logger.debug(f"Checking key fingerprint: {fingerprint_str}")
                    
                    if fingerprint_str == expected_fingerprint:
                        logger.info(f"✓ Host key fingerprint matches: {fingerprint_str}")
                        fingerprint_match = True
                        matching_key = key_line
                        break
            except Exception as e:
                logger.warning(f"Error calculating fingerprint for key: {e}")
                continue
        
        if not fingerprint_match:
            logger.error(f"Host key fingerprint mismatch!")
            logger.error(f"Expected: {expected_fingerprint}")
            logger.error(f"Available fingerprints from host:")
            for key_line in fetched_keys:
                try:
                    parts = key_line.split()
                    if len(parts) >= 3:
                        key_data = parts[2]
                        key_bytes = base64.b64decode(key_data)
                        fingerprint = hashlib.sha256(key_bytes).digest()
                        fingerprint_b64 = base64.b64encode(fingerprint).decode().rstrip('=')
                        logger.error(f"  SHA256:{fingerprint_b64}")
                except:
                    pass
            return False
        
        # Add the verified key to known_hosts
        logger.info("Adding verified host key to known_hosts")
        with open(known_hosts_file, 'a') as f:
            f.write(f"{matching_key}\n")
        
        known_hosts_file.chmod(0o600)
        
    except subprocess.TimeoutExpired:
        logger.error("SSH keyscan timed out")
        return False
    except Exception as e:
        logger.error(f"Error setting up known_hosts: {e}")
        return False
    
    # Now test the actual SSH connection
    
    try:
        result = subprocess.run([
            'ssh',
            '-i', CONFIG['ssh_key'],
            '-p', str(CONFIG['ssh_port']),
            '-o', 'StrictHostKeyChecking=yes',
            '-o', 'ConnectTimeout=10',
            '-o', 'BatchMode=yes',
            f"{CONFIG['ssh_user']}@{CONFIG['ssh_host']}",
            'echo "SSH_OK"'
        ], capture_output=True, text=True, timeout=15)
        
        if result.returncode == 0 and 'SSH_OK' in result.stdout:
            logger.info("SSH connection verified successfully")
            return True
        else:
            logger.error(f"SSH connection failed: {result.stderr}")
            return False
            
    except subprocess.TimeoutExpired:
        logger.error("SSH connection timed out")
        return False
    except Exception as e:
        logger.error(f"SSH verification error: {e}")
        return False


def get_file_list_from_remote():
    """
    Get list of all files currently on the remote server.
    Returns a set of file paths (relative to backup points).
    """
    logger.info("Fetching current file list from remote server")
    all_files = set()
    
    for remote_path in CONFIG['remote_paths']:
        try:
            result = subprocess.run([
                'ssh',
                '-i', CONFIG['ssh_key'],
                '-p', str(CONFIG['ssh_port']),
                f"{CONFIG['ssh_user']}@{CONFIG['ssh_host']}",
                f'find {remote_path} -type f -o -type l'
            ], capture_output=True, text=True, timeout=300)
            
            if result.returncode == 0:
                files = result.stdout.strip().split('\n')
                for f in files:
                    if f:  # Skip empty lines
                        # Store with remote path prefix for tracking
                        all_files.add(f"{remote_path}::{f}")
                logger.info(f"Found {len(files)} files in {remote_path}")
            else:
                logger.error(f"Failed to list files in {remote_path}: {result.stderr}")
                
        except Exception as e:
            logger.error(f"Error listing files from {remote_path}: {e}")
    
    return all_files


def track_deleted_files(current_files):
    """
    Compare current file list with previous backup to detect deletions.
    Logs deleted files with timestamp for manual review.
    Sends summary notification every x days.
    """
    deletion_log_path = Path(CONFIG['deletion_log'])
    
    # Load previous file list and deletion records
    previous_files = set()
    deletion_records = []
    last_notification_timestamp = None
    
    if deletion_log_path.exists():
        try:
            with open(deletion_log_path, 'r') as f:
                data = json.load(f)
                previous_files = set(data.get('last_file_list', []))
                deletion_records = data.get('deleted_files', [])
                last_notification_timestamp = data.get('last_notification_sent')
        except Exception as e:
            logger.warning(f"Could not load previous deletion log: {e}")
    
    # Detect deleted files
    deleted_files = previous_files - current_files
    current_timestamp = datetime.now().isoformat()
    
    if deleted_files:
        logger.warning(f"Detected {len(deleted_files)} deleted files on remote server")
        
        for file_path in deleted_files:
            deletion_records.append({
                'file': file_path,
                'deleted_detected': current_timestamp,
                'checksum': hashlib.md5(file_path.encode()).hexdigest()[:8]
            })
            logger.warning(f"Deleted file detected: {file_path}")
    
    # Check if x days have passed since last notification
    should_notify = False
    files_deleted_since_last_notification = 0
    
    if last_notification_timestamp:
        try:
            last_notification = datetime.fromisoformat(last_notification_timestamp)
            days_since_notification = (datetime.now() - last_notification).days
            
            if days_since_notification >= CONFIG['deletion_notification_interval']:
                should_notify = True
                
                # Count files deleted since last notification
                for record in deletion_records:
                    if record.get('file') is not None:  # Skip null markers
                        deleted_time = datetime.fromisoformat(record['deleted_detected'])
                        if deleted_time > last_notification:
                            files_deleted_since_last_notification += 1
        except Exception as e:
            logger.error(f"Error parsing notification timestamp: {e}")
    else:
        # First run - set notification time but don't notify yet
        last_notification_timestamp = current_timestamp
    
    # Send notification if threshold reached
    if should_notify and files_deleted_since_last_notification > 0:
        notification_msg = (
            f"📊 Deletion Report ({CONFIG['deletion_notification_interval']}-day summary)\n\n"
            f"Files deleted since last report: {files_deleted_since_last_notification}\n"
            f"Total deletions tracked: {len([r for r in deletion_records if r.get('file') is not None])}\n\n"
            f"Review deletion log: {deletion_log_path}"
        )
        logger.info(f"Sending deletion summary: {files_deleted_since_last_notification} files")
        send_alert(notification_msg, level='INFO')
        
        # Add null marker to indicate notification was sent
        deletion_records.append({
            'file': None,
            'deleted_detected': None,
            'notification_sent': current_timestamp,
            'files_reported': files_deleted_since_last_notification
        })
        
        last_notification_timestamp = current_timestamp
    
    # Save updated log
    try:
        deletion_log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(deletion_log_path, 'w') as f:
            json.dump({
                'last_file_list': list(current_files),
                'last_check': current_timestamp,
                'last_notification_sent': last_notification_timestamp,
                'deleted_files': deletion_records[-10000:]  # Keep last 10k records
            }, f, indent=2)
    except Exception as e:
        logger.error(f"Failed to save deletion log: {e}")


def run_rsnapshot_backup(interval='10min'):
    """
    Execute rsnapshot backup for the specified interval.
    Returns True if successful, False otherwise.
    """
    logger.info(f"Starting rsnapshot backup (interval: {interval})")
    
    try:
        result = subprocess.run([
            'rsnapshot',
            '-c', CONFIG['rsnapshot_config'],
            interval
        ], capture_output=True, text=True, timeout=3600)  # 1 hour timeout
        
        if result.returncode == 0:
            logger.info(f"Rsnapshot backup completed successfully")
            logger.debug(f"Rsnapshot output: {result.stdout}")
            return True
        elif result.returncode == 2:
            logger.warning(f"Backup {interval} completed with warnings (exit code 2: partial transfer of some files)")
            logger.warning(f"Warning output: {result.stderr}")
            return True  # Still consider it successful
        else:
            logger.error(f"Rsnapshot backup failed with code {result.returncode}")
            logger.error(f"Error output: {result.stderr}")
            return False
            
    except subprocess.TimeoutExpired:
        logger.error("Rsnapshot backup timed out after 1 hour")
        return False
    except Exception as e:
        logger.error(f"Rsnapshot execution error: {e}")
        return False


def check_backup_size():
    """
    Monitor backup size and log warnings if it grows unexpectedly.
    Sudden size increases might indicate ransomware encryption.
    """
    backup_root = Path(CONFIG['backup_root'])
    size_history_file = Path(CONFIG['size_history_file'])
    
    if not backup_root.exists():
        logger.warning(f"Backup root {backup_root} does not exist yet")
        return
    
    try:
        # Get current size
        result = subprocess.run([
            'du', '-sb', str(backup_root)
        ], capture_output=True, text=True, timeout=60)
        
        if result.returncode != 0:
            logger.error("Failed to get backup size")
            return
        
        size_bytes = int(result.stdout.split()[0])
        size_gb = size_bytes / (1024**3)
        timestamp = datetime.now().isoformat()
        
        logger.info(f"Total backup size: {size_gb:.4f} GB")
        
        # Read previous size if exists
        previous_size_bytes = None
        if size_history_file.exists():
            try:
                with open(size_history_file, 'r') as f:
                    lines = f.readlines()
                    if lines:
                        last_line = lines[-1].strip()
                        if last_line:
                            # Format: timestamp,size_bytes
                            parts = last_line.split(',')
                            if len(parts) == 2:
                                previous_size_bytes = int(parts[1])
            except Exception as e:
                logger.warning(f"Could not read previous size: {e}")
        
        # Write current size to history
        size_history_file.parent.mkdir(parents=True, exist_ok=True)
        with open(size_history_file, 'a') as f:
            f.write(f"{timestamp},{size_bytes}\n")
        
        # Check for anomalous growth
        if previous_size_bytes is not None:
            growth_bytes = size_bytes - previous_size_bytes
            growth_gb = growth_bytes / (1024**3)
            
            if growth_gb > CONFIG['size_growth_threshold_gb']:
                alert_msg = (
                    f"⚠️ ANOMALOUS BACKUP GROWTH DETECTED!\n"
                    f"Growth: {growth_gb:.4f} GB in last interval\n"
                    f"Previous: {previous_size_bytes / (1024**3):.4f} GB\n"
                    f"Current: {size_gb:.4f} GB\n"
                    f"This may indicate ransomware encryption!"
                )
                logger.error(alert_msg)
                send_alert(alert_msg, level='CRITICAL')
            elif growth_gb > CONFIG['size_growth_threshold_gb'] * 0.5:
                # Warning threshold at 50% of critical
                logger.warning(f"Elevated backup growth: {growth_gb:.4f} GB")
        
    except Exception as e:
        logger.error(f"Failed to check backup size: {e}")


def send_alert(message, level='ERROR'):
    """
    Send alert notification via Telegram.
    Includes last 10 log lines for context. <-- not used for now
    """
    
    # Send Telegram notification
    if CONFIG.get('telegram_bot_token') and CONFIG.get('telegram_chat_id'):
        try:
            # Get last 10 lines from log file
            log_context = ""
            """ dont use this for now, might expose sensitive data over insecure channels

            log_file = Path(CONFIG['log_file'])
            if log_file.exists():
                try:
                    with open(log_file, 'r') as f:
                        lines = f.readlines()
                        last_lines = lines[-10:] if len(lines) >= 10 else lines
                        log_context = "\n📋 Recent log entries:\n```\n" + "".join(last_lines) + "```"
                except Exception as e:
                    log_context = f"\n(Could not read log: {e})"
            """
            
            # Format message based on level
            emoji_map = {
                'INFO': 'ℹ️',
                'WARNING': '⚠️',
                'ERROR': '🚨',
                'CRITICAL': '🔥'
            }
            emoji = emoji_map.get(level, '📢')
            
            vps_name = CONFIG.get('vps_name') if CONFIG.get('vps_name') else 'Unknown VPS_NAME'
            
            full_message = f"{emoji} **{level}** - Backup Server\n{vps_name}\n\n{message}{log_context}"
            
            # Send via Telegram API            
            url = f"https://api.telegram.org/{CONFIG['telegram_bot_token']}/sendMessage"
            data = {
                'chat_id': CONFIG['telegram_chat_id'],
                'text': full_message,
                'parse_mode': 'Markdown'
            }
            
            req = urllib.request.Request(
                url,
                data=urllib.parse.urlencode(data).encode('utf-8'),
                method='POST'
            )
            
            with urllib.request.urlopen(req, timeout=10) as response:
                if response.status == 200:
                    logger.info("Telegram alert sent successfully")
                else:
                    logger.error(f"Telegram API returned status {response.status}")
                    
        except Exception as e:
            logger.error(f"Failed to send Telegram alert: {e}")
    else:
        logger.warning("Telegram credentials not configured, alert not sent")


# ============================================================================
# MAIN EXECUTION
# ============================================================================

def main():
    """
    Main backup execution flow.
    """
    logger.info("=" * 70)
    logger.info("Starting backup process")
    logger.info("=" * 70)
    
    # Step 1: Generate rsnapshot config if needed
    try:
        generate_rsnapshot_config()
    except Exception as e:
        logger.error(f"Failed to generate rsnapshot config: {e}")
        send_alert(f"Backup config generation failed: {e}")
        return 1
    
    # Step 2: Verify SSH connection
    if not verify_ssh_connection():
        logger.error("Cannot proceed without SSH connection")
        send_alert("Backup failed: SSH connection unavailable")
        return 1
    
    # Step 3: Get current file list from remote
    try:
        current_files = get_file_list_from_remote()
        logger.info(f"Total files on remote: {len(current_files)}")
    except Exception as e:
        logger.error(f"Failed to get remote file list: {e}")
        current_files = set()
    
    # Step 4: Track deletions
    try:
        track_deleted_files(current_files)
    except Exception as e:
        logger.error(f"Failed to track deletions: {e}")
    
    # Step 5: Run rsnapshot backup
    backup_success = run_rsnapshot_backup('10min')
    
    if not backup_success:
        send_alert("Rsnapshot backup failed - check logs immediately", level='CRITICAL')
        return 1
    
    # Step 6: Check backup size for anomalies
    try:
        check_backup_size()
    except Exception as e:
        logger.error(f"Failed to check backup size: {e}")
    
    logger.info("Backup process completed successfully")
    logger.info("=" * 70)
    return 0


if __name__ == '__main__':
    try:
        exit_code = main()
        sys.exit(exit_code)
    except KeyboardInterrupt:
        logger.warning("Backup interrupted by user")
        sys.exit(130)
    except Exception as e:
        logger.critical(f"Unexpected error: {e}", exc_info=True)
        send_alert(f"Backup script crashed: {e}", level='CRITICAL')
        sys.exit(1)
