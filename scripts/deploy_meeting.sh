#!/usr/bin/env bash
# Deploy berel-phone with Meeting Berel to Cloud Run. No secret values appear here: they live in Secret Manager.
# Usage (from the repo root, in Cloud Shell):
#   PROJECT=my-project REGION=europe-west1 TWILIO_ACCOUNT_SID=AC... bash scripts/deploy_meeting.sh
# Needs existing secrets: gemini key (already on the service), recall-api-key, an admin code secret.
# Then run once:  curl -X POST -H "x-twilio-auth-token: <token>" https://<service>/api/admin/twilio-setup
set -euo pipefail
: "${PROJECT:?set PROJECT}" "${REGION:=europe-west1}" "${SERVICE:=berel-phone}" "${TWILIO_ACCOUNT_SID:?set TWILIO_ACCOUNT_SID}"
: "${RECALL_SECRET:=recall-api-key}" "${ADMIN_SECRET:=chavruta-admin-code}" "${CONFIG_SECRET:=berel-phone-twilio}"
gcloud config set project "$PROJECT" >/dev/null
SA=$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(spec.template.spec.serviceAccountName)' 2>/dev/null || true)
if [ -z "$SA" ]; then
  SA="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')-compute@developer.gserviceaccount.com"
fi
echo "service account: $SA"
gcloud secrets describe "$CONFIG_SECRET" >/dev/null 2>&1 || gcloud secrets create "$CONFIG_SECRET" --replication-policy=automatic
for role in roles/secretmanager.secretAccessor roles/secretmanager.secretVersionAdder; do
  gcloud secrets add-iam-policy-binding "$CONFIG_SECRET" --member="serviceAccount:$SA" --role="$role" --condition=None >/dev/null
done
for s in "$RECALL_SECRET" "$ADMIN_SECRET"; do
  gcloud secrets add-iam-policy-binding "$s" --member="serviceAccount:$SA" --role=roles/secretmanager.secretAccessor --condition=None >/dev/null
done
URL=$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)' 2>/dev/null || true)
ENVS="TWILIO_CONFIG_SECRET=$CONFIG_SECRET,TWILIO_ACCOUNT_SID=$TWILIO_ACCOUNT_SID"
[ -n "$URL" ] && ENVS="$ENVS,PUBLIC_BASE_URL=${PUBLIC_BASE_URL:-$URL}"
gcloud run deploy "$SERVICE" --source . --region "$REGION" --project "$PROJECT" --quiet \
  --allow-unauthenticated --timeout 3600 --max-instances 1 \
  --update-secrets "RECALL_API_KEY=$RECALL_SECRET:latest,ADMIN_CODE=$ADMIN_SECRET:latest" \
  --update-env-vars "$ENVS"
echo "DEPLOY_DONE $(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.latestReadyRevisionName)')"
