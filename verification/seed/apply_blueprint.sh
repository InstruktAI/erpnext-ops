#!/usr/bin/env bash
# Apply the candidate's site blueprint to a site whose company already exists.
# Usage: apply_blueprint.sh <tenant>
set -euo pipefail

site="$1.sandbox.test"

cd /home/frappe/frappe-bench
bench --site "$site" install-app site_blueprint
bench --site "$site" migrate
