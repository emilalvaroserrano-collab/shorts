# Eburon Hosted Media Studio — Vercel + Modal

Cloud-ready frontend and Vercel-protected server-side gateway for the existing Modal inference deployments. No GPU is deployed to Vercel. The original local studio and Modal server source remain intact.

## Deploy to Vercel

1. Import https://github.com/emilalvaroserrano-collab/shorts into Vercel. Use the repository root, Other framework, Node.js 22, and enable Fluid Compute. The included vercel.json sets the build command, static output directory, and function duration.
2. Add the following server-only environment variables to Production (and Preview if needed):

| Name | Value |
| --- | --- |
| MODAL_MEDIA_API_URL | Actual deployed HTTPS URL of eburon-media/api in Modal main |
| MODAL_PROXY_TOKEN | Combined wk-... .ws-... proxy token, without spaces (not the CLI API token) |
| STUDIO_ACCESS_MODE | `vercel-protected` — set only after enabling Vercel Authentication for All Deployments |
| MODAL_LTX_API_URL | Optional: actual existing LTX HTTPS endpoint |
| MODAL_LTX_PROXY_TOKEN | Optional: only if LTX has a different token |

Get the current gateway URL from an authorized Mac or VM: 
```bash
python3 -c 'import modal; print(modal.Function.from_name("eburon-media","api",environment_name="main").get_web_url())'
```
If this returns an error, inspect your existing Modal deployment. Do not guess the hostname or redeploy unnecessarily.

The existing combined proxy token is stored locally at ~/.config/hostedvidgen/proxy-token. Set the token directly in Vercel's encrypted environment-variable interface or, from a linked Vercel CLI project:
```bash
vercel env add MODAL_PROXY_TOKEN production < "$HOME/.config/hostedvidgen/proxy-token"
```
Enable **Vercel Authentication → All Deployments** in the project's Security / Deployment Protection settings, including the production domain and every API route. Do not configure public exceptions or share bypass links/secrets. Only then set `STUDIO_ACCESS_MODE=vercel-protected` and redeploy. The flag is an operator confirmation, not independent identity verification: the gateway delegates user authorization to Vercel. If the flag is missing, all gateway routes fail closed. If protection is disabled while the flag remains set, anyone could invoke paid GPU jobs. Remove the obsolete `STUDIO_ACCESS_KEY` variable. Never use NEXT_PUBLIC_ or VITE_ prefixes for Modal credentials.

3. Deploy, open the protected Vercel site, sign in to Vercel if required. Modal connects automatically; no app password field is needed. Test a selected model's API or use Refresh connection. Health checks do not run GPU inference.

## Models and execution

- FLUX: text-to-image.
- WAN: text-to-video and image-to-video.
- H3 Turbo: text-to-video and image-to-video, native audio; expensive GPU usage requires a confirmation.
- LTX: optional existing synchronous I2V endpoint. The cloud version preserves native output rather than performing local FFmpeg cropping. The synchronous request may time out on Vercel (300s limit); check Modal before resubmitting. Use the asynchronous WAN/H3 routes for long jobs.

The Vercel gateway forwards only known Modal API routes. The browser submits multipart requests, receives a job ID, polls CPU-only status endpoints, and streams the generated PNG or MP4 back through the authenticated gateway. Accepted job IDs are persisted in browser localStorage (no credentials), allowing resume after reconnect or reload. Stop waiting does not cancel remote inference. Requests with ambiguous submission outcomes are not automatically retried. One pending job per browser is enforced in the UI, not as a distributed global rate limit. Keep All Deployments protection enabled, verify unauthenticated requests are blocked, and consider Vercel firewall/rate limits for multi-user deployments.

Reference images are normalized to PNG with a 960px maximum long edge and 3.8 MiB maximum, allowing for Vercel's standard 4.5 MB request body limit. Responses are streamed to avoid buffering large MP4 files; validate large media downloads on the actual Vercel deployment. Raw worker logs remain in Modal dashboard; the UI displays actual API job statuses rather than simulated GPU progress.

## GPU billing

Original server GPU autoscaling remains unchanged: min_containers=0, max_containers=1; H3 30s, WAN/FLUX 60s idle scale-down. No cron jobs or keepalives are added. The gateway checks once on page load, on Refresh/Test, or during an active job. The deployed Modal GPU settings must be verified separately; storage and Vercel usage may still incur charges.

## Develop / verify

```bash
npm test
npm run build
npx vercel dev
```

The tests use mocked Modal responses; they do not incur GPU costs. Configure .env.local for local Vercel development. No secrets are needed at build time.

## Existing local / Modal deployment

The original hosted-media-studio-v3.1.html, local_bridge.py, launch.py, requirements.txt and eburon_media.py remain unchanged. Use the existing Python launcher for Mac-only features such as live raw Modal logs and local FFmpeg cropping. Only deploy eburon_media.py to Modal if intentionally updating the existing app. Vercel never deploys the GPU server.

