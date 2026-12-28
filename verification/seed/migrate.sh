#!/usr/bin/env bash
# Bring a site to the image it now runs on, as a deployment does after switching.
# Usage: migrate.sh <tenant>
set -euo pipefail

cd /home/frappe/frappe-bench
bench --site "$1.sandbox.test" migrate
