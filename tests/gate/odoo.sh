#!/bin/sh
# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# Inside the gate's Odoo container: wait for both mocks, install, then serve on 127.0.0.1 only.
# Everything Odoo logs, at debug level, goes to /shared. One core logger stays at INFO: at DEBUG it
# prints the arguments of every RPC call ("call model.method(args)"), so whatever an administrator
# types into a form (a password, a client secret) lands in the log whatever the addon does. It is
# odoo.service.model on 19 and later, odoo.api on 18. Missivus logs under neither.
set -eu
until [ -e /shared/ready-journal ] && [ -e /shared/ready-elsewhere ]; do sleep 0.5; done
series="$(python3 -c 'import odoo.release as r; print(r.version_info[0])')"
demo=""
rpc_logger="odoo.service.model"
if [ "$series" -lt 19 ]; then
  demo="--without-demo=all"
  rpc_logger="odoo.api"
fi
set -- --db_host=db --db_user=odoo --db_password=odoo -d gate \
  --addons-path=/usr/lib/python3/dist-packages/odoo/addons,/mnt/addons,/gate/addons \
  --data-dir=/tmp/odoo-data --log-level=debug --log-handler="${rpc_logger}:INFO"
# shellcheck disable=SC2086
odoo "$@" $demo --logfile=/shared/install.log --stop-after-init \
  -i missivus_mail_graph,missivus_gate_careless,website,portal,auth_signup \
  || { touch /shared/install-failed; exit 1; }
touch /shared/ready-installed
exec odoo "$@" --logfile=/shared/odoo.log --workers=0 --max-cron-threads=0 \
  --http-interface=127.0.0.1 --http-port=8069
