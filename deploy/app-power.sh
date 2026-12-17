#!/usr/bin/env bash
# Start, stop or check the deployed MDM Copilot app (Git Bash).
#   bash deploy/app-power.sh stop     # no compute charges while stopped
#   bash deploy/app-power.sh start    # app is usable ~2 minutes later (data is reseeded on start)
#   bash deploy/app-power.sh status
set -euo pipefail

SUBSCRIPTION="${SUBSCRIPTION:-07db5e50-4e07-4390-b07f-9616c2be9fd4}"
RESOURCE_GROUP="${RESOURCE_GROUP:-rg-hackathon-Code-Titans}"
APP_NAME="${APP_NAME:-mdm-copilot}"
API="api-version=2024-03-01"

# Zscaler: the Azure CLI needs the corporate root added to its CA bundle (Windows path, not /c/...)
if [ -z "${REQUESTS_CA_BUNDLE:-}" ] && [ -f "$HOME/.azure/ca-bundle-zscaler.pem" ]; then
  export REQUESTS_CA_BUNDLE="$(cygpath -w "$HOME/.azure/ca-bundle-zscaler.pem")"
fi
# Keep Git Bash from turning "/subscriptions/..." into a Windows file path
export MSYS_NO_PATHCONV=1

URL="https://management.azure.com/subscriptions/$SUBSCRIPTION/resourceGroups/$RESOURCE_GROUP/providers/Microsoft.App/containerApps/$APP_NAME"

status() { az rest --method get --url "$URL?$API" --query "properties.runningStatus" -o tsv; }

case "${1:-status}" in
  start|stop)
    az rest --method post --url "$URL/$1?$API" >/dev/null
    echo "Requested $1. Waiting for it to settle..."
    for _ in $(seq 1 24); do
      s="$(status)"; echo "  status: $s"
      case "$1:$s" in start:Running|stop:Stopped) break ;; esac
      sleep 10
    done
    if [ "$1" = start ]; then
      fqdn="$(az rest --method get --url "$URL?$API" --query "properties.configuration.ingress.fqdn" -o tsv)"
      echo "URL: https://$fqdn  (give the backend ~2 minutes to load its data)"
    fi
    ;;
  status) status ;;
  *) echo "usage: bash deploy/app-power.sh start|stop|status" >&2; exit 2 ;;
esac
