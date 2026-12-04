#!/usr/bin/env bash
# Delete everything deploy.sh made: the resource group and the app registration.
#   infra/teardown.sh [--rg NAME]
set -euo pipefail
RG=stop-switch
[[ "${1:-}" == "--rg" ]] && RG=$2
APP_ID=$(az ad app list --display-name "stop-switch-$RG" --query "[0].appId" -o tsv)
echo "Deleting resource group $RG${APP_ID:+ and app registration $APP_ID}."
read -r -p "Type the resource group name to confirm: " ok
[[ "$ok" == "$RG" ]] || { echo "not deleted"; exit 1; }
az group delete -n "$RG" --yes --no-wait
[[ -n "$APP_ID" ]] && az ad app delete --id "$APP_ID"
# Foundry accounts are soft-deleted; purge so the name can be reused.
echo "Then purge the Foundry account once the group is gone: az cognitiveservices account list-deleted"
