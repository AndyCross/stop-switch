#!/usr/bin/env bash
# Deploy stop-switch to Azure: infrastructure, image and sign-in, in one go.
# Rerunnable. Needs the Azure CLI, signed in (az login), with rights to create
# a resource group, role assignments and an Entra app registration.
#
#   infra/deploy.sh [--rg NAME] [--location REGION] [--owner-email ADDRESS] [--no-my-ip]
#
# The signed-in user becomes the named operator (allowed to press Stop and to
# restart) and a Postgres administrator, so `stopswitch stop` works straight
# against the database when the app is down.
set -euo pipefail

RG=stop-switch
LOCATION=swedencentral
PREFIX=stopsw
OWNER_EMAIL=""
MY_IP=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --rg) RG=$2; shift 2 ;;
    --location) LOCATION=$2; shift 2 ;;
    --prefix) PREFIX=$2; shift 2 ;;
    --owner-email) OWNER_EMAIL=$2; shift 2 ;;
    --no-my-ip) MY_IP=0; shift ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done

cd "$(dirname "$0")/.."
AZ_CLI_APP=04b07795-8ddb-461a-bbee-02f9e1bf7b46   # Azure CLI, pre-authorised so `az account get-access-token` works

ME_ID=$(az ad signed-in-user show --query id -o tsv)
ME_UPN=$(az ad signed-in-user show --query userPrincipalName -o tsv)
ME_NAME=$(az ad signed-in-user show --query displayName -o tsv)
OWNER_EMAIL=${OWNER_EMAIL:-$(az ad signed-in-user show --query "mail || userPrincipalName" -o tsv)}
echo "operator and duty owner: $ME_NAME ($ME_UPN), alerts to $OWNER_EMAIL"

# ------------------------------------------------- Entra app for Easy Auth
APP_NAME="stop-switch-$RG"
APP_ID=$(az ad app list --display-name "$APP_NAME" --query "[0].appId" -o tsv)
if [[ -z "$APP_ID" ]]; then
  APP_ID=$(az ad app create --display-name "$APP_NAME" --sign-in-audience AzureADMyOrg \
    --enable-id-token-issuance true --query appId -o tsv)
  az ad sp create --id "$APP_ID" >/dev/null
  echo "created app registration $APP_NAME ($APP_ID)"
fi
OBJ_ID=$(az ad app show --id "$APP_ID" --query id -o tsv)
SCOPE_ID=$(az ad app show --id "$APP_ID" --query "api.oauth2PermissionScopes[?value=='user_impersonation'].id | [0]" -o tsv)
if [[ -z "$SCOPE_ID" ]]; then
  SCOPE_ID=$(python3 -c 'import uuid; print(uuid.uuid4())')
  az rest --method PATCH --url "https://graph.microsoft.com/v1.0/applications/$OBJ_ID" --body "{
    \"identifierUris\": [\"api://$APP_ID\"],
    \"api\": {\"requestedAccessTokenVersion\": 2, \"oauth2PermissionScopes\": [{
      \"id\": \"$SCOPE_ID\", \"value\": \"user_impersonation\", \"type\": \"User\", \"isEnabled\": true,
      \"adminConsentDisplayName\": \"Use the stop switch\", \"adminConsentDescription\": \"Call the stop switch as the signed-in user.\",
      \"userConsentDisplayName\": \"Use the stop switch\", \"userConsentDescription\": \"Call the stop switch as you.\"}]}}"
  az rest --method PATCH --url "https://graph.microsoft.com/v1.0/applications/$OBJ_ID" --body "{
    \"api\": {\"preAuthorizedApplications\": [{\"appId\": \"$AZ_CLI_APP\", \"delegatedPermissionIds\": [\"$SCOPE_ID\"]}]}}"
fi
SECRET=$(az ad app credential reset --id "$APP_ID" --append --display-name "easyauth-$(date +%Y%m%d)" --years 1 --query password -o tsv 2>/dev/null)

# ------------------------------------------------------- infrastructure
az group create -n "$RG" -l "$LOCATION" -o none
deploy() {
  az deployment group create -g "$RG" -n stop-switch -f infra/main.bicep -o json --query properties.outputs \
    -p location="$LOCATION" prefix="$PREFIX" image="$1" \
       ownerEmail="$OWNER_EMAIL" ownerName="$ME_NAME" \
       authClientId="$APP_ID" authClientSecret="$SECRET" \
       operators="$ME_UPN" operatorObjectId="$ME_ID" operatorUpn="$ME_UPN"
}
CURRENT=$(az containerapp show -g "$RG" -n "$PREFIX-app" --query "properties.template.containers[0].image" -o tsv 2>/dev/null || true)
OUT=$(deploy "${CURRENT:-mcr.microsoft.com/k8se/quickstart:latest}")
out() { python3 -c "import json,sys; print(json.load(sys.stdin)['$1']['value'])" <<<"$OUT"; }
FQDN=$(out appFqdn); REGISTRY=$(out registry); PG_HOST=$(out postgresHost); PG_SERVER=$(out postgresServer)

az ad app update --id "$APP_ID" --web-redirect-uris "https://$FQDN/.auth/login/aad/callback"

# ----------------------------------------------------------------- image
TAG=$(git rev-parse --short HEAD 2>/dev/null || date +%Y%m%d%H%M%S)
az acr build -r "$REGISTRY" -t "stop-switch:$TAG" . -o none
OUT=$(deploy "$REGISTRY.azurecr.io/stop-switch:$TAG")

if [[ $MY_IP == 1 ]]; then
  IP=$(curl -fsS https://api.ipify.org)
  az postgres flexible-server firewall-rule create -g "$RG" -n "$PG_SERVER" --rule-name operator-ip \
    --start-ip-address "$IP" --end-ip-address "$IP" -o none
fi

cat <<EOF

Deployed.
  Console:         https://$FQDN   (sign in as $ME_UPN; the switch starts PAUSED)
  Foundry project: $(out foundryProject) on $(out foundryEndpoint)

Call the API with a token:
  TOKEN=\$(az account get-access-token --scope api://$APP_ID/user_impersonation --query accessToken -o tsv)
  curl -H "Authorization: Bearer \$TOKEN" https://$FQDN/api/status

The stop that works when the app is down, straight against Postgres:
  export STOPSWITCH_PG_DSN="host=$PG_HOST dbname=stopswitch user=$ME_UPN sslmode=require"
  stopswitch stop --as "$ME_UPN" --reason "why"
EOF
