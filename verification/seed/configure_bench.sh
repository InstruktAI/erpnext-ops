#!/usr/bin/env bash
# Point an empty bench at the slot's own database, queues, mailbox and Chromium.
set -euo pipefail

cd /home/frappe/frappe-bench
ls -1 apps >sites/apps.txt
bench set-config -g db_host db
bench set-config -gp db_port 3306
bench set-config -g redis_cache redis://redis-cache:6379
bench set-config -g redis_queue redis://redis-queue:6379
bench set-config -g redis_socketio redis://redis-queue:6379
# The websocket server asks the bench who a connection belongs to, at this address.
bench set-config -g webserver_host backend
bench set-config -gp webserver_port 8000
bench set-config -g mail_server mail
bench set-config -gp mail_port 1025
bench set-config -gp disable_mail_smtp_authentication 1
bench set-config -g auto_email_id office@sandbox.test
# Use the Chromium binary shipped in the bench image so offline PDF rendering never downloads one.
bench set-config -g chromium_path /usr/lib/chromium/chromium-headless-shell
