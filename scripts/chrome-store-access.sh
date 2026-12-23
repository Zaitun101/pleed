#!/usr/bin/env bash
# Gives the release workflow access to the Chrome Web Store without a stored key. Run it once in
# Google Cloud Shell (https://shell.cloud.google.com); running it again changes nothing.
# It creates a Google Cloud project with a service account that has no roles, and lets only this
# repository's release.yml, run by a pushed `v*` tag, act as it. What to do with the lines it prints:
# docs/release.md, "Chrome Web Store access".
#   bash chrome-store-access.sh [project-id]      an existing project instead of a new one
set -euo pipefail

REPO="Zaitun101/pleed"
REPO_ID="1482698809" # https://api.github.com/repos/Zaitun101/pleed: a number survives a rename and cannot be squatted
POOL="github"
PROVIDER="pleed-release"
ACCOUNT="chrome-web-store"

project="${1:-}"
if [ -z "$project" ]; then
  project=$(gcloud projects list --filter="projectId:pleed-release-*" --format="value(projectId)" --limit=1)
fi
if [ -z "$project" ]; then
  project="pleed-release-$(date +%s)"
  gcloud projects create "$project" --name="pleed release"
fi
number=$(gcloud projects describe "$project" --format="value(projectNumber)")
email="$ACCOUNT@$project.iam.gserviceaccount.com"
pool="projects/$number/locations/global/workloadIdentityPools/$POOL"

gcloud services enable chromewebstore.googleapis.com iam.googleapis.com iamcredentials.googleapis.com \
  sts.googleapis.com --project="$project"

if ! gcloud iam service-accounts describe "$email" --project="$project" >/dev/null 2>&1; then
  gcloud iam service-accounts create "$ACCOUNT" --display-name="Chrome Web Store releases" --project="$project"
fi
if ! gcloud iam workload-identity-pools describe "$POOL" --location=global --project="$project" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools create "$POOL" --location=global --display-name="GitHub" --project="$project"
fi
if ! gcloud iam workload-identity-pools providers describe "$PROVIDER" --workload-identity-pool="$POOL" \
  --location=global --project="$project" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools providers create-oidc "$PROVIDER" --workload-identity-pool="$POOL" \
    --location=global --project="$project" \
    --issuer-uri="https://token.actions.githubusercontent.com" \
    --attribute-mapping="google.subject=assertion.sub,attribute.repository_id=assertion.repository_id" \
    --attribute-condition="assertion.repository_id == '$REPO_ID' && assertion.event_name == 'push' && assertion.ref.startsWith('refs/tags/v') && assertion.workflow_ref.startsWith('$REPO/.github/workflows/release.yml@refs/tags/v')"
fi

# A new service account can take a few seconds to become visible to the policy call.
for attempt in 1 2 3 4 5; do
  if gcloud iam service-accounts add-iam-policy-binding "$email" --project="$project" \
    --role="roles/iam.workloadIdentityUser" \
    --member="principalSet://iam.googleapis.com/$pool/attribute.repository_id/$REPO_ID" >/dev/null; then
    break
  fi
  if [ "$attempt" -eq 5 ]; then exit 1; fi
  sleep 10
done

cat <<DONE

Done. Nothing below is a secret.

Service account, to add in the Chrome Web Store dashboard:
  $email

GitHub repository variables:
  CWS_SERVICE_ACCOUNT    $email
  CWS_IDENTITY_PROVIDER  $pool/providers/$PROVIDER
DONE
