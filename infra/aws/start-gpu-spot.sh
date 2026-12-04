#!/usr/bin/env bash
set -euo pipefail

# Launch an on-demand g4dn.xlarge spot instance to process queued jobs and terminate on exit.
: "${S3_BUCKET:?Set S3_BUCKET (e.g. my-reel2notes-bucket)}"
: "${AMI_ID:?Set AMI_ID (Deep Learning / Docker + NVIDIA AMI)}"
: "${SUBNET_ID:?Set SUBNET_ID}"
: "${SECURITY_GROUP_ID:?Set SECURITY_GROUP_ID}"
: "${IAM_INSTANCE_PROFILE:?Set IAM_INSTANCE_PROFILE (needs S3 read/write)}"

AWS_REGION="${AWS_REGION:-us-east-1}"
WORKER_IMAGE="${WORKER_IMAGE:-reel2notes-worker:local}"
KEY_NAME="${KEY_NAME:-}"

USER_DATA=$(cat <<EOF
#!/usr/bin/env bash
set -euo pipefail

cleanup() {
  aws s3 sync /data "s3://${S3_BUCKET}/data" --region "${AWS_REGION}" || true
  shutdown -h now
}
trap cleanup EXIT

mkdir -p /data
aws s3 sync "s3://${S3_BUCKET}/data" /data --region "${AWS_REGION}"

docker run --rm --gpus all \
  -v /data:/data \
  "${WORKER_IMAGE}" \
  python -m reel2notes worker --once
EOF
)

USER_DATA_B64=$(printf '%s' "${USER_DATA}" | base64 -w 0 2>/dev/null || printf '%s' "${USER_DATA}" | base64)

EXTRA_ARGS=()
if [[ -n "${KEY_NAME}" ]]; then
  EXTRA_ARGS+=(--key-name "${KEY_NAME}")
fi

INSTANCE_ID=$(aws ec2 run-instances \
  --region "${AWS_REGION}" \
  --image-id "${AMI_ID}" \
  --instance-type g4dn.xlarge \
  --subnet-id "${SUBNET_ID}" \
  --security-group-ids "${SECURITY_GROUP_ID}" \
  --iam-instance-profile "Name=${IAM_INSTANCE_PROFILE}" \
  --instance-market-options '{"MarketType":"spot","SpotOptions":{"SpotInstanceType":"one-time"}}' \
  --instance-initiated-shutdown-behavior terminate \
  --user-data "${USER_DATA_B64}" \
  "${EXTRA_ARGS[@]}" \
  --query 'Instances[0].InstanceId' \
  --output text)

echo "Launched GPU spot instance: ${INSTANCE_ID}"
