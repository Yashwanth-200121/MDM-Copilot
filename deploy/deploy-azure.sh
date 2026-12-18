#!/usr/bin/env bash
# Deploys MDM Copilot to the team's Azure resource group as ONE Container App (consumption plan) with five containers
# that talk over localhost: web (runtime + frontend, the public URL), backend, Postgres, Qdrant and Neo4j.
# Same steps as deploy-azure.ps1, for machines where PowerShell scripts are blocked. Uses only services the hackathon
# policy allows: Container Registry (Basic), Container Apps (consumption), Log Analytics. Images are built in Azure.
# Chat and embedding keys are read from the repo-root .env and stored as Container App secrets.
#
# The databases keep no data across a restart: each start reloads the mock data and the SOP index (~1-2 minutes).
#
# Run in Git Bash from the repo root, after `az login --tenant Welspungroup.onmicrosoft.com`:
#   bash deploy/deploy-azure.sh             build and deploy
#   bash deploy/deploy-azure.sh --skip-build    redeploy the newest images (e.g. after changing .env)
set -euo pipefail

RG="${RG:-rg-hackathon-Code-Titans}"
LOCATION="${LOCATION:-centralindia}"
SUBSCRIPTION="${SUBSCRIPTION:-07db5e50-4e07-4390-b07f-9616c2be9fd4}"
REGISTRY="${REGISTRY:-mdmcopilottitans}"     # globally unique, 5-50 lowercase letters and digits
APP="${APP:-mdm-copilot}"
ENV_NAME="${ENV_NAME:-mdm-copilot-env}"
WORKSPACE="${WORKSPACE:-mdm-copilot-logs}"
SKIP_BUILD=0
[ "${1:-}" = "--skip-build" ] && SKIP_BUILD=1

# Behind the Zscaler proxy the Azure CLI rejects HTTPS ("CERTIFICATE_VERIFY_FAILED"): use the CLI's own CA list
# plus the Zscaler root (built once into ~/.azure/ca-bundle-zscaler.pem), as Microsoft documents for proxies.
if [ -z "${REQUESTS_CA_BUNDLE:-}" ] && [ -f "$HOME/.azure/ca-bundle-zscaler.pem" ]; then
  export REQUESTS_CA_BUNDLE="$(cygpath -w "$HOME/.azure/ca-bundle-zscaler.pem" 2>/dev/null || echo "$HOME/.azure/ca-bundle-zscaler.pem")"
fi

# Build logs contain characters Windows' default code page can't print; without this the CLI crashes mid-build
export PYTHONIOENCODING=utf-8 PYTHONUTF8=1

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
step() { printf '\033[36m==> %s\033[0m\n' "$*"; }
exists() { "$@" -o none >/dev/null 2>&1; }

PY="$(command -v python || command -v python3 || command -v py || true)"
[ -n "$PY" ] || { echo "Python is needed to write the app definition; install it or add it to PATH." >&2; exit 1; }
[ -f .env ] || { echo "No .env in $ROOT. Copy .env.example to .env and add your keys." >&2; exit 1; }

# ---------------------------------------------------------------- subscription and CLI extension
step "Select subscription"
az account set --subscription "$SUBSCRIPTION"
if az extension show --name containerapp -o none 2>/dev/null; then
  step "containerapp CLI extension already installed"
else
  step "Install the containerapp CLI extension"
  az extension add --name containerapp --only-show-errors
fi

# ---------------------------------------------------------------- container registry (Basic)
if ! exists az acr show -n "$REGISTRY" -g "$RG"; then
  step "Create container registry $REGISTRY (Basic)"
  az acr create -n "$REGISTRY" -g "$RG" -l "$LOCATION" --sku Basic --admin-enabled true -o none
fi
LOGIN_SERVER="$(az acr show -n "$REGISTRY" -g "$RG" --query loginServer -o tsv | tr -d '\r')"
ACR_USER="$(az acr credential show -n "$REGISTRY" -g "$RG" --query username -o tsv | tr -d '\r')"
ACR_PASS="$(az acr credential show -n "$REGISTRY" -g "$RG" --query 'passwords[0].value' -o tsv | tr -d '\r')"

# database images: copied into the registry once (avoids Docker Hub pull limits at start-up)
for pair in "pgvector:pg16=docker.io/pgvector/pgvector:pg16" \
            "qdrant:v1.13.4=docker.io/qdrant/qdrant:v1.13.4" \
            "neo4j:5.26-community=docker.io/library/neo4j:5.26-community"; do
  target="${pair%%=*}"; source="${pair#*=}"
  repo="${target%%:*}"; tag="${target#*:}"
  if ! az acr repository show-tags -n "$REGISTRY" --repository "$repo" -o tsv 2>/dev/null | tr -d '\r' | grep -qx "$tag"; then
    step "Import $source into the registry"
    az acr import -n "$REGISTRY" --source "$source" --image "$target" --force -o none
  fi
done

# ---------------------------------------------------------------- build our two images in Azure
if [ "$SKIP_BUILD" = 1 ]; then
  VERSION="$(az acr repository show-tags -n "$REGISTRY" --repository mdm-backend --orderby time_desc --top 1 -o tsv | tr -d '\r')"
  [ -n "$VERSION" ] || { echo "--skip-build: no image in the registry yet; run without it first." >&2; exit 1; }
  step "Using existing images, version $VERSION"
else
  VERSION="$(date +%Y%m%d-%H%M%S)"
  # Start the build in Azure without streaming its log (the CLI can crash printing progress bars on Windows),
  # then wait for the result. One retry: npm/pip downloads on the build agent occasionally time out.
  cloud_build() {
    local attempt run status
    for attempt in 1 2; do
      run="$(az acr build -r "$REGISTRY" -g "$RG" -f "$1" -t "$2" --platform linux/amd64 --no-logs --no-wait . 2>&1 \
        | sed -n 's/.*Queued a build with ID: *\([A-Za-z0-9]*\).*/\1/p' | tail -1)"
      [ -n "$run" ] || { echo "Could not start the build of $2." >&2; exit 1; }
      echo "  build run $run started (attempt $attempt)"
      while :; do
        status="$(az acr task show-run -r "$REGISTRY" -g "$RG" --run-id "$run" --query status -o tsv)"
        case "$status" in Succeeded|Failed|Canceled|Error|Timeout) break ;; esac
        sleep 15
      done
      [ "$status" = Succeeded ] && { echo "  $2 built"; return 0; }
      echo "  build run $run ended: $status (log: az acr task logs -r $REGISTRY --run-id $run)" >&2
    done
    exit 1
  }
  step "Build backend image in Azure (a few minutes)"
  cloud_build deploy/backend.Dockerfile "mdm-backend:$VERSION"
  step "Build web image in Azure (a few minutes)"
  cloud_build deploy/web.Dockerfile "mdm-web:$VERSION"
fi

# ---------------------------------------------------------------- logs and Container Apps environment
if ! exists az monitor log-analytics workspace show -g "$RG" -n "$WORKSPACE"; then
  step "Create Log Analytics workspace $WORKSPACE"
  az monitor log-analytics workspace create -g "$RG" -n "$WORKSPACE" -l "$LOCATION" --retention-time 30 -o none
fi
if ! exists az containerapp env show -g "$RG" -n "$ENV_NAME"; then
  WS_ID="$(az monitor log-analytics workspace show -g "$RG" -n "$WORKSPACE" --query customerId -o tsv | tr -d '\r')"
  WS_KEY="$(az monitor log-analytics workspace get-shared-keys -g "$RG" -n "$WORKSPACE" --query primarySharedKey -o tsv | tr -d '\r')"
  step "Create Container Apps environment $ENV_NAME (consumption only, a few minutes)"
  az containerapp env create -g "$RG" -n "$ENV_NAME" -l "$LOCATION" --enable-workload-profiles false \
    --logs-destination log-analytics --logs-workspace-id "$WS_ID" --logs-workspace-key "$WS_KEY" -o none
fi
ENV_ID="$(az containerapp env show -g "$RG" -n "$ENV_NAME" --query id -o tsv | tr -d '\r')"

# ---------------------------------------------------------------- app definition (holds secrets: deleted after use)
SPEC="$(mktemp -t mdm-copilot-app.XXXXXX)"
trap 'rm -f "$SPEC"' EXIT
# MSYS_NO_PATHCONV: Git Bash would otherwise rewrite ENV_ID ("/subscriptions/...") into a Windows file path
MSYS_NO_PATHCONV=1 LOCATION="$LOCATION" ENV_ID="$ENV_ID" LOGIN_SERVER="$LOGIN_SERVER" ACR_USER="$ACR_USER" \
ACR_PASS="$ACR_PASS" VERSION="$VERSION" "$PY" deploy/app_spec.py .env > "$SPEC"
grep -q '"managedEnvironmentId": "/subscriptions/' "$SPEC" || { echo "App definition has a bad environment id; stopping." >&2; exit 1; }
SPEC_WIN="$(cygpath -w "$SPEC" 2>/dev/null || echo "$SPEC")"

if exists az containerapp show -g "$RG" -n "$APP"; then
  step "Update Container App $APP"
  az containerapp update -g "$RG" -n "$APP" --yaml "$SPEC_WIN" -o none
else
  step "Create Container App $APP"
  az containerapp create -g "$RG" -n "$APP" --yaml "$SPEC_WIN" -o none
fi

FQDN="$(az containerapp show -g "$RG" -n "$APP" --query properties.configuration.ingress.fqdn -o tsv | tr -d '\r')"
echo
printf '\033[32mMDM Copilot is deploying at: https://%s\033[0m\n' "$FQDN"
echo "The first start takes a few minutes while the backend loads data. Follow it with:"
echo "  az containerapp logs show -g $RG -n $APP --container backend --follow"
