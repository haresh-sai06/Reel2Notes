# AWS Hybrid Deployment

Always-on CPU serving node (`api` + `caddy` with HTTPS and an application sign-in) paired with an on-demand `g4dn.xlarge` spot worker synced via S3.

## 1. Serving Node Setup

1. Point your domain's DNS `A` record to your serving EC2 instance's public IP, and open ports `80` and `443` in its security group.
2. Copy `.env.example` to `.env`, then add these values to the file:
   ```env
   DOMAIN=notes.example.com
   REEL2NOTES_AUTH_USERNAME=admin
   REEL2NOTES_AUTH_PASSWORD=use-a-unique-password-at-least-12-characters
   REEL2NOTES_AUTH_SESSION_SECRET=<output-of-python-secrets-token_urlsafe-32>
   ```
   If your password contains `$`, wrap the value in single quotes in `.env` so Compose treats it literally.
   Generate the session secret with:
   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
   Keep `.env` private. The login is application-level; there is no public account registration. The app session expires after 12 hours and its cookie is restricted to HTTPS.
3. Start the serving stack:
   ```bash
   docker compose --env-file .env -f infra/aws/docker-compose.serve.yml up -d --build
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
