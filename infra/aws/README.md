# AWS Hybrid Deployment

Always-on CPU serving node (`api` + `caddy` with HTTPS & basic auth) paired with an on-demand `g4dn.xlarge` spot worker synced via S3.

## 1. Serving Node Setup

1. Point your domain's DNS `A` record to your serving EC2 instance's public IP, and open ports `80` and `443` in its security group.
2. Generate a Caddy password hash:
   ```bash
   docker run --rm caddy:2-alpine caddy hash-password --plaintext 'your-password'
   ```
3. Add the following to `.env` in the repo root:
   ```env
   DOMAIN=notes.example.com
   BASIC_AUTH_USER=admin
   BASIC_AUTH_HASH=$2a$14$...
   ```
4. Start the serving stack:
   ```bash
   docker compose -f infra/aws/docker-compose.serve.yml up -d --build
   ```

## 2. GPU Spot Worker

1. Sync local `/data` to S3 before launching the worker:
   ```bash
   aws s3 sync ./data s3://YOUR_BUCKET/data
   ```
2. Launch a `g4dn.xlarge` spot instance (syncs S3 -> `/data`, runs `worker --once`, syncs `/data` -> S3, and terminates):
   ```bash
   export S3_BUCKET=YOUR_BUCKET
   export AMI_ID=ami-xxxxxxxxxxxxxxxxx
   export SUBNET_ID=subnet-xxxxxxxx
   export SECURITY_GROUP_ID=sg-xxxxxxxx
   export IAM_INSTANCE_PROFILE=reel2notes-worker-profile
   export WORKER_IMAGE=your-registry/reel2notes-worker:latest

   chmod +x infra/aws/start-gpu-spot.sh
   ./infra/aws/start-gpu-spot.sh
   ```
3. Pull updated results back to the serving node:
   ```bash
   aws s3 sync s3://YOUR_BUCKET/data ./data
   ```
