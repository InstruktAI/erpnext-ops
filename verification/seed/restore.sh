#!/usr/bin/env bash
# Put a site back to its backup, under the image that made it.
# Usage: restore.sh <tenant>
#
# The restore replaces the database but only adds files, so the files the newer
# image left are cleared first. The site keeps its site_config.json, and with it
# the key its stored passwords are encrypted with.
set -euo pipefail

cd /home/frappe/frappe-bench
site="$1.sandbox.test"
backup="$PWD/sites/before-$1"
rm -rf "sites/$site/public/files" "sites/$site/private/files"
bench --site "$site" restore "$backup/database.sql.gz" \
  --db-root-password "$VERIFY_PASSWORD" \
  --with-public-files "$backup/files.tar" \
  --with-private-files "$backup/private-files.tar"
bench --site "$site" clear-cache
