# Eburon Hosted Media Studio v3.1

Complete original image and video generation studio, using Modal GPU inference.

## Models

- FLUX.2 Klein 4B: text-to-image, L40S
- MiniMax H3 Turbo (Larry LoRA): text-to-video and image-to-video with native audio, H100 conditioner + H200 denoiser
- Wan 2.2 TI2V 5B: text-to-video and image-to-video, L40S
- LTX Video: image-to-video via the separate existing HostedVidgen deployment (client integration only; LTX server source is not part of the original studio).

## Run locally

Requires Python 3.11+, access to the existing Modal workspace, and an authorized Modal proxy token.

```bash
git clone https://github.com/emilalvaroserrano-collab/shorts.git
cd shorts
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
modal setup
python launch.py
```

Use the existing Modal profile if already configured. The original local bridge reads the proxy token from `~/.config/hostedvidgen/proxy-token` or `VIDEO_API_KEY`; keep it private. The original launcher can create a proxy token when no valid one is found, so supply your existing token to avoid creating another. It discovers the deployed eburon-media/api endpoint in the main environment. The browser UI is served on loopback, not directly from a static GitHub Pages deployment. The bridge streams Modal logs and forwards authenticated requests. FFmpeg is used for legacy LTX output formatting.

## Deploy only when intentionally updating the existing application

```bash
modal deploy --env main eburon_media.py
```

Requires the existing Modal secret `huggingface-secret` for model access. This is not needed to merely connect to an existing deployment. Do not deploy a duplicate app. No raw credential values belong in Git.

## Scale-to-zero

The original GPU workers use min_containers=0, max_containers=1, with 30-second idle windows for H3 and 60-second idle windows for WAN and FLUX. The CPU API gateway has min_containers=0 and a 60-second idle window. GPU compute stops after scale-down; persistent volumes and other infrastructure may still cost money. Live settings of the separate LTX deployment are not verified.

## Source layout

- hosted-media-studio-v3.1.html: complete original standalone HTML with embedded bridge and server source
- local_bridge.py: extracted original Python local HTTP bridge
- eburon_media.py: extracted original Modal GPU server
- launch.py: launch the original bridge against the HTML UI
- requirements.txt: local dependencies

## API

GET /health; POST /v1/generations (multipart form); GET /v1/jobs/{job_id}; GET /v1/results/{job_id}. Proxy authentication is required. The LTX client uses its separate synchronous endpoint.

## Verification

The extracted Python source and inline JavaScript passed syntax checks. Live GPU generation, credentials and deployment health need to be tested from the authorized Modal environment. Importing this repository does not run inference or deploy anything.
