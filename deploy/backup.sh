#!/bin/sh
# Dumps the database on start and then every 24 hours into ./backups, keeping BACKUP_KEEP_DAYS days.
set -u
while true; do
	file="/backups/twiggy-$(date -u +%Y%m%d-%H%M%S).dump"
	if pg_dump -Fc -f "$file.partial"; then
		mv "$file.partial" "$file"
		echo "Backup written: $file"
	else
		rm -f "$file.partial"
		echo "Backup FAILED" >&2
	fi
	find /backups -name 'twiggy-*.dump' -mtime +"${BACKUP_KEEP_DAYS:-14}" -delete
	sleep 86400
done
