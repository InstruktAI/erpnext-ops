#!/usr/bin/env bash
# Create one tenant site that answers on its own https origin.
# Usage: create_site.sh <tenant>
set -euo pipefail

tenant="$1"
site="${tenant}.sandbox.test"

cd /home/frappe/frappe-bench
bench new-site "$site" \
  --db-name "$tenant" \
  --mariadb-user-host-login-scope=% \
  --db-root-password "$VERIFY_PASSWORD" \
  --admin-password "$VERIFY_PASSWORD" \
  --install-app erpnext \
  --install-app hrms
bench --site "$site" set-config host_name "https://${site}"
