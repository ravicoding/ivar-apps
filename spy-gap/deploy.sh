#!/usr/bin/env bash
# Deploy the SPY gap Lambda stack (no extra packages; boto3 ships with the Lambda runtime).
# Usage: ./deploy.sh [deploy-bucket] [stack-name] [Param=Value ...]
#   first time with a password:  ./deploy.sh daylog-deploy-ravi-160275 spy-gap AppPassword=...
#   later deploys keep the existing password: ./deploy.sh
set -euo pipefail
BUCKET="${1:-daylog-deploy-ravi-160275}"
STACK="${2:-spy-gap}"
shift $(( $# >= 2 ? 2 : $# ))
cd "$(dirname "$0")"
rm -rf src/__pycache__
aws cloudformation package --template-file template.yaml --s3-bucket "$BUCKET" \
  --s3-prefix "$STACK" --output-template-file .packaged.yaml >/dev/null
aws cloudformation deploy --template-file .packaged.yaml --stack-name "$STACK" \
  --capabilities CAPABILITY_IAM CAPABILITY_AUTO_EXPAND ${1:+--parameter-overrides "$@"}
FN=$(aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='FunctionName'].OutputValue" --output text)
# Adds the default rule(s) only if the table has no rules yet.
aws lambda invoke --function-name "$FN" --cli-binary-format raw-in-base64-out \
  --payload '{"action":"seed_defaults"}' /dev/stdout --query StatusCode --output text
aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs" --output table
