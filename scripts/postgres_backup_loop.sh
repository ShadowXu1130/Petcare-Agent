#!/bin/sh
set -eu

: "${PGHOST:=postgres}"
: "${PGPORT:=5432}"
: "${PGUSER:=petcare}"
: "${PGDATABASE:=pet_care_agent_main}"
: "${BACKUP_DIR:=/backups}"
: "${BACKUP_INTERVAL_SECONDS:=86400}"
: "${BACKUP_RETENTION_DAYS:=14}"
: "${BACKUP_RETRY_SECONDS:=300}"

validate_positive_integer() {
    case "$2" in
        ''|*[!0-9]*) echo "$1 must be a positive integer" >&2; return 1 ;;
    esac
    if [ "$2" -lt 1 ]; then
        echo "$1 must be a positive integer" >&2
        return 1
    fi
}

validate_positive_integer BACKUP_INTERVAL_SECONDS "$BACKUP_INTERVAL_SECONDS"
validate_positive_integer BACKUP_RETENTION_DAYS "$BACKUP_RETENTION_DAYS"
validate_positive_integer BACKUP_RETRY_SECONDS "$BACKUP_RETRY_SECONDS"

umask 077
mkdir -p "$BACKUP_DIR"

backup_once() {
    stamp=$(date -u '+%Y%m%dT%H%M%SZ')
    base="pet-care-auto-${stamp}-$$"
    temporary="$BACKUP_DIR/.${base}.dump.tmp"
    checksum_temporary="$BACKUP_DIR/.${base}.sha256.tmp"
    backup="$BACKUP_DIR/${base}.dump"

    if ! pg_dump --format=custom --no-owner --no-acl --file="$temporary"; then
        rm -f "$temporary" "$checksum_temporary"
        echo '{"event":"postgres_backup_failed","stage":"pg_dump"}' >&2
        return 1
    fi
    if ! pg_restore --list "$temporary" >/dev/null; then
        rm -f "$temporary" "$checksum_temporary"
        echo '{"event":"postgres_backup_failed","stage":"archive_validation"}' >&2
        return 1
    fi
    if ! sha256sum "$temporary" > "$checksum_temporary"; then
        rm -f "$temporary" "$checksum_temporary"
        echo '{"event":"postgres_backup_failed","stage":"checksum"}' >&2
        return 1
    fi
    if ! mv "$temporary" "$backup"; then
        rm -f "$temporary" "$checksum_temporary"
        echo '{"event":"postgres_backup_failed","stage":"publish_archive"}' >&2
        return 1
    fi
    if ! mv "$checksum_temporary" "$backup.sha256"; then
        echo '{"event":"postgres_backup_failed","stage":"publish_checksum"}' >&2
        return 1
    fi

    size_bytes=$(wc -c < "$backup" | tr -d ' ')
    printf '{"event":"postgres_backup_succeeded","file":"%s","size_bytes":%s}\n' \
        "$base.dump" "$size_bytes"

    find "$BACKUP_DIR" -maxdepth 1 -type f \
        -name 'pet-care-auto-*.dump' -mtime "+$BACKUP_RETENTION_DAYS" \
        -exec sh -c 'for file do rm -f "$file" "$file.sha256"; done' sh {} +
    return 0
}

echo '{"event":"postgres_backup_service_started"}'
while :; do
    if backup_once; then
        sleep "$BACKUP_INTERVAL_SECONDS"
    else
        sleep "$BACKUP_RETRY_SECONDS"
    fi
done
