#!/usr/bin/env bash
# Back a site up with its files, to the one place restore.sh reads.
# Usage: back_up.sh <tenant>
set -euo pipefail

cd /home/frappe/frappe-bench
backup="$PWD/sites/before-$1"
mkdir "$backup"
bench --site "$1.sandbox.test" backup --with-files \
  --backup-path-db "$backup/database.sql.gz" \
  --backup-path-files "$backup/files.tar" \
  --backup-path-private-files "$backup/private-files.tar" \
  --backup-path-conf "$backup/site_config.json"
