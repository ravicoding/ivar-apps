#!/usr/bin/env bash
# Upload the page to https://ivarsolutions.net/spy/ pointed at the stack's Function URL,
# then invalidate CloudFront so the change shows right away.
# Usage: ./deploy-web.sh [stack-name]
set -euo pipefail
STACK="${1:-spy-gap}"
BUCKET=ivarsolutions.net
DIST=E376XRRSBZVJL0
cd "$(dirname "$0")"
API_URL=$(aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)
[[ -n "$API_URL" && "$API_URL" != "None" ]] || { echo "No ApiUrl on stack $STACK; run ./deploy.sh first" >&2; exit 1; }
OUT=$(mktemp -d); trap 'rm -rf "$OUT"' EXIT
printf 'window.SPY_GAP_API = "%s";\n' "$API_URL" > "$OUT/config.js"
aws s3 cp web/index.html "s3://$BUCKET/spy/index.html" --content-type "text/html; charset=utf-8" --cache-control "no-cache"
aws s3 cp web/rules/index.html "s3://$BUCKET/spy/rules/index.html" --content-type "text/html; charset=utf-8" --cache-control "no-cache"
aws s3 cp "$OUT/config.js" "s3://$BUCKET/spy/config.js" --content-type "application/javascript" --cache-control "no-cache"
aws cloudfront create-invalidation --distribution-id "$DIST" --paths "/spy" "/spy/*" --query 'Invalidation.Id' --output text
echo "Open: https://$BUCKET/spy/  and  https://$BUCKET/spy/rules/"
