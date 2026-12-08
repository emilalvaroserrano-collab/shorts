"""Modal media API. Deploy with: modal deploy --env main eburon_media.py
MiniMax H3 Turbo, Wan 2.2 TI2V 5B, FLUX.2 Klein 4B.
No embedded credentials. Model weights and GPU execution are loaded on demand.
"""
import io
import math
import re
import uuid
from pathlib import Path
import modal

app = modal.App('eburon-media')
WAN = 'Wan-AI/Wan2.2-TI2V-5B-Diffusers'
FLUX = 'black-forest-labs/FLUX.2-klein-4B'
cache = modal.Volume.from_name('hf-hub-cache', create_if_missing=True)
outputs = modal.Volume.from_name('outputs', create_if_missing=True)
jobs = modal.Dict.from_name('eburon-media-jobs', create_if_missing=True)
secret = modal.Secret.from_name('huggingface-secret')
api_image = modal.Image.debian_slim(python_version='3.11').uv_pip_install('fastapi[standard]', 'python-multipart', 'pillow')
runtime = (modal.Image.debian_slim(python_version='3.11').apt_install('ffmpeg')
    .uv_pip_install('torch','torchvision','diffusers>=0.38,<1','transformers','accelerate','huggingface_hub','safetensors','sentencepiece','protobuf','pillow','numpy','imageio','imageio-ffmpeg')
    .env({'HF_HOME':'/cache/eburon-media','HF_HUB_DISABLE_TELEMETRY':'1'}))
# Source: MiniMaxAI/MiniMax-H3-Turbo-Lora, immutable Space revision.
H3 = 'MiniMaxAI/MiniMax-H3'
H3_REV = '456aa27a3524eb59a1d3573abefc72181509b7c4'
h3_runtime = (modal.Image.debian_slim(python_version='3.12')
    .apt_install('git','curl','ffmpeg')
    .uv_pip_install('torch==2.11.0','torchvision==0.26.0',extra_index_url='https://download.pytorch.org/whl/cu130')
    .uv_pip_install('diffusers @ git+https://github.com/huggingface/diffusers.git@665f578278365ea4a3318cb8c9b66ce6c01204b9','transformers==5.8.0','accelerate==1.14.0','huggingface-hub==1.24.0','av','pillow','numpy','safetensors>=0.8.0','sentencepiece','protobuf','requests')
    .run_commands('mkdir -p /opt/h3', *[f'curl -fSL --retry 3 https://huggingface.co/spaces/MiniMaxAI/MiniMax-H3-Turbo-Lora/raw/{H3_REV}/{name} -o /opt/h3/{name}' for name in ('h3_split_blocks.py','h3_lora.py')])
    .env({'PYTHONPATH':'/opt/h3','HF_HOME':'/cache/eburon-media','HF_HUB_DISABLE_TELEMETRY':'1','H3_LIGHTX':'off','H3_LORA_DEFAULT':'larry'}))
ROOT = Path('/outputs/eburon-media')
H3_CANVASES = {'16:9':((960,544),(1344,768)), '9:16':((544,960),(768,1344)), '1:1':((544,544),(768,768)), '4:3':((768,576),(1024,768)), '3:4':((576,768),(768,1024)), '21:9':((1152,512),(1536,672))}

def h3_image(data):
    from PIL import Image, ImageOps
    if not data: return None
    with Image.open(io.BytesIO(data)) as im: return ImageOps.exif_transpose(im).convert('RGB')

@app.cls(image=h3_runtime,gpu='H100',cpu=8,memory=131072,volumes={'/cache':cache},secrets=[secret],min_containers=0,max_containers=1,scaledown_window=30,timeout=1200,startup_timeout=3600)
class H3Conditioner:
    @modal.enter()
    def init(self):
        import torch
        from h3_split_blocks import MiniMaxH3ConditionerBlocks
        self.pipe=MiniMaxH3ConditionerBlocks().init_pipeline(H3)
        self.pipe.load_components(dtype=torch.bfloat16)
        self.pipe.to('cuda')
        cache.commit()

    @modal.method()
    def encode(self,prompt,data,w,h):
        import torch
        from safetensors.torch import save
        with torch.inference_mode():
            state=self.pipe(prompt=prompt,image=h3_image(data),last_image=None,width=w,height=h)
        wire=save({'prompt_embeds':state.get('prompt_embeds').cpu().contiguous(),'text_token_tags':state.get('text_token_tags').cpu().contiguous()})
        return wire,int(state.get('width')),int(state.get('height'))

@app.cls(image=h3_runtime,gpu='H200',cpu=8,memory=196608,volumes={'/cache':cache,'/outputs':outputs},secrets=[secret],min_containers=0,max_containers=1,scaledown_window=30,timeout=3600,startup_timeout=3600)
class H3Denoiser:
    @modal.enter()
    def init(self):
        import torch
        import h3_lora
        from h3_split_blocks import MiniMaxH3GeneratorBlocks
        from diffusers import ComponentsManager
        self.manager=ComponentsManager()
        self.pipe=MiniMaxH3GeneratorBlocks().init_pipeline(H3,components_manager=self.manager,collection='h3')
        self.pipe.load_components(dtype=torch.bfloat16)
        # Fuse the source Space's default Larry Turbo LoRA before GPU placement.
        with torch.no_grad():
            print(h3_lora.apply_lora(self.pipe.transformer),flush=True)
        if getattr(self.pipe.transformer,'_lora_state',{}).get('active')!='larry':
            raise RuntimeError('Turbo adapter not loaded')
        self.pipe.to('cuda')
        cache.commit()

    @modal.method()
    def generate(self,job,wire,data,w,h,frames,steps,seed):
        import torch
        from safetensors.torch import load
        from diffusers.utils import encode_video
        values=load(wire)
        with torch.inference_mode():
            state=self.pipe(prompt_embeds=values['prompt_embeds'].to('cuda'),text_token_tags=values['text_token_tags'],image=h3_image(data),last_image=None,width=w,height=h,num_frames=frames,num_inference_steps=steps,generator=torch.Generator('cpu').manual_seed(seed))
        video=state.get('videos')[0]; audio=state.get('audio')[0].cpu()
        ROOT.mkdir(parents=True,exist_ok=True)
        encode_video(video,fps=24,output_path=str(ROOT/(job+'.mp4')),audio=audio,audio_sample_rate=state.get('sampling_rate'))
        outputs.commit()
        return {'media':'video','width':w,'height':h,'frames':frames,'fps':24,'seed':seed,'audio':True}

@app.function(image=api_image,timeout=7200,max_containers=1,scaledown_window=30)
def h3_job(job,prompt,data,w,h,frames,steps,seed):
    # Wait for the conditioner before allocating the denoiser GPU.
    wire,w,h=H3Conditioner().encode.remote(prompt,data,w,h)
    return H3Denoiser().generate.remote(job,wire,data,w,h,frames,steps,seed)

RATIOS = {'9:16':(9,16),'16:9':(16,9),'1:1':(1,1),'4:5':(4,5),'3:4':(3,4),'4:3':(4,3),'3:2':(3,2),'2:3':(2,3),'21:9':(21,9),'2:1':(2,1),'5:4':(5,4),'9:21':(9,21)}

def size(ratio, resolution, video):
    a,b=RATIOS[ratio]
    # Wan uses dimensions divisible by 32; preserve approximately 720p pixel budget.
    multiple=32 if video else 16
    area=(1280*704 if resolution=='720p' else 832*480) if video else 1024*1024
    w=max(multiple, round((area*a/b)**.5/multiple)*multiple)
    h=max(multiple, round((area*b/a)**.5/multiple)*multiple)
    return w,h

@app.cls(image=runtime.uv_pip_install('ftfy==6.3.1'),gpu='L40S',cpu=6,memory=65536,volumes={'/cache':cache,'/outputs':outputs},secrets=[secret],min_containers=0,max_containers=1,scaledown_window=60,timeout=3600,startup_timeout=1800)
class Wan:
    @modal.enter()
    def init(self):
        self.pipe=None
        self.mode=None

    @modal.method()
    def generate(self, job, prompt, negative, data, w, h, frames, steps, seed):
        import gc
        import ftfy  # Fail early if Wan prompt-normalization dependency is missing.
        import torch
        from PIL import Image, ImageOps
        from diffusers import WanPipeline, WanImageToVideoPipeline, AutoencoderKLWan
        from diffusers.utils import export_to_video
        mode='i2v' if data else 't2v'
        print(f'[WAN {job}] {mode}: {w}x{h}, {frames} frames, {steps} steps',flush=True)
        if self.mode!=mode or self.pipe is None:
            self.pipe=None; self.mode=None
            gc.collect(); torch.cuda.empty_cache()
            print(f'[WAN {job}] Loading model weights / VAE',flush=True)
            vae=AutoencoderKLWan.from_pretrained(WAN,subfolder='vae',torch_dtype=torch.float32)
            cls=WanImageToVideoPipeline if data else WanPipeline
            extra={'image_encoder':None,'image_processor':None} if data else {}
            self.pipe=cls.from_pretrained(WAN,vae=vae,torch_dtype=torch.bfloat16,expand_timesteps=True,**extra)
            self.pipe.enable_model_cpu_offload()
            self.pipe.vae.enable_tiling()
            self.mode=mode
            cache.commit()
        kw=dict(prompt=prompt,negative_prompt=negative or None,width=w,height=h,num_frames=frames,num_inference_steps=steps,guidance_scale=5.0,generator=torch.Generator(device='cpu').manual_seed(seed))
        if data:
            with Image.open(io.BytesIO(data)) as im: kw['image']=ImageOps.fit(im.convert('RGB'),(w,h))
        print(f'[WAN {job}] Denoising started',flush=True)
        with torch.inference_mode(): result=self.pipe(**kw).frames[0]
        print(f'[WAN {job}] Encoding MP4',flush=True)
        ROOT.mkdir(parents=True,exist_ok=True)
        # macro_block_size=1 prevents imageio from silently resizing dimensions.
        export_to_video(result,str(ROOT/(job+'.mp4')),fps=24,macro_block_size=1)
        outputs.commit()
        return {'media':'video','width':w,'height':h,'frames':len(result),'fps':24,'seed':seed}

@app.cls(image=runtime,gpu='L40S',cpu=4,memory=32768,volumes={'/cache':cache,'/outputs':outputs},secrets=[secret],min_containers=0,max_containers=1,scaledown_window=60,timeout=900,startup_timeout=1800)
class Flux:
    @modal.enter()
    def init(self):
        import torch
        from diffusers import Flux2KleinPipeline
        self.pipe=Flux2KleinPipeline.from_pretrained(FLUX,torch_dtype=torch.bfloat16)
        self.pipe.enable_model_cpu_offload()
        cache.commit()

    @modal.method()
    def generate(self, job, prompt, w, h, seed):
        import torch
        with torch.inference_mode():
            result=self.pipe(prompt=prompt,width=w,height=h,num_inference_steps=4,guidance_scale=1.0,generator=torch.Generator(device='cpu').manual_seed(seed)).images[0]
        ROOT.mkdir(parents=True,exist_ok=True)
        result.save(ROOT/(job+'.png'),format='PNG')
        outputs.commit()
        return {'media':'image','width':result.width,'height':result.height,'seed':seed}

@app.function(image=api_image,volumes={'/outputs':outputs},min_containers=0,scaledown_window=60)
@modal.asgi_app(requires_proxy_auth=True)
def api():
    from fastapi import FastAPI, File, Form, HTTPException, UploadFile
    from fastapi.responses import FileResponse
    from PIL import Image
    import secrets
    web=FastAPI(title='Eburon Media API')
    @web.get('/health')
    def health():
        return {'status':'gateway-online','models':[{'id':'h3','model':H3,'modes':['t2v','i2v'],'adapter':'Larry Turbo','audio':True},{'id':'wan','model':WAN,'modes':['t2v','i2v']},{'id':'flux','model':FLUX,'modes':['t2i']}], 'gpu_ready':'not probed'}
    @web.post('/v1/generations',status_code=202)
    def submit(model:str=Form(...),mode:str=Form(...),prompt:str=Form(...),negative_prompt:str=Form(''),aspect_ratio:str=Form('16:9'),resolution:str=Form('720p'),duration:float=Form(5),steps:int=Form(50),seed:int|None=Form(None),image_bytes:UploadFile|None=File(None)):
        if not prompt.strip() or len(prompt)>12000 or len(negative_prompt)>12000: raise HTTPException(422,'Prompt must be 1–12000 characters')
        if aspect_ratio not in RATIOS: raise HTTPException(422,'Unsupported ratio')
        if (model,mode) not in {('h3','t2v'),('h3','i2v'),('wan','t2v'),('wan','i2v'),('flux','t2i')}: raise HTTPException(422,'Unsupported model/mode')
        if seed is None: seed=secrets.randbelow(2**32)
        if not 0<=seed<2**32: raise HTTPException(422,'Seed must be 0–4294967295')
        job=uuid.uuid4().hex
        data=None
        if mode=='i2v':
            if image_bytes is None: raise HTTPException(422,'Image required')
            data=image_bytes.file.read(20*1024**2+1)
            if len(data)>20*1024**2: raise HTTPException(413,'Image exceeds 20 MiB')
            try:
                with Image.open(io.BytesIO(data)) as im:
                    if im.width*im.height>36_000_000: raise ValueError('Too many pixels')
                    im.verify()
            except Exception: raise HTTPException(422,'Invalid image')
        elif image_bytes is not None: raise HTTPException(422,'Image not accepted in this mode')
        if model=='h3':
            if aspect_ratio not in H3_CANVASES or resolution not in ('fast','full') or not 5<=duration<=14 or not 4<=steps<=12: raise HTTPException(422,'H3 Turbo: supported canvas, 5–14 seconds, 4–12 steps')
            if negative_prompt.strip(): raise HTTPException(422,'H3 does not support negative prompts')
            w,h=H3_CANVASES[aspect_ratio][resolution=='full']; frames=17*math.ceil((duration*24-5)/17)+5
            call=h3_job.spawn(job,prompt,data,w,h,frames,steps,seed)
        elif model=='wan':
            if resolution not in ('480p','720p') or not 1<=duration<=5 or not 1<=steps<=60: raise HTTPException(422,'Wan: 480p/720p, duration 1–5 seconds, steps 1–60')
            w,h=size(aspect_ratio,resolution,True); frames=round((duration*24-1)/4)*4+1
            call=Wan().generate.spawn(job,prompt,negative_prompt,data,w,h,frames,steps,seed)
        else:
            w,h=size(aspect_ratio,'1024',False)
            call=Flux().generate.spawn(job,prompt,w,h,seed)
        jobs[job]={'call':call.object_id,'model':model}
        return {'job_id':job,'status':'submitted','width':w,'height':h}
    @web.get('/v1/jobs/{job}')
    def status(job:str):
        if not re.fullmatch(r'[a-f0-9]{32}',job): raise HTTPException(404,'Unknown job')
        rec=jobs.get(job)
        if not rec: raise HTTPException(404,'Unknown job')
        try: result=modal.FunctionCall.from_id(rec['call']).get(timeout=0)
        except (TimeoutError,modal.exception.TimeoutError): return {'status':'running','job_id':job}
        except Exception as exc: return {'status':'failed','job_id':job,'detail':f'{type(exc).__name__}: {str(exc)[:500]}'}
        return {'status':'succeeded','job_id':job,**result,'media_path':'/v1/results/'+job}
    @web.get('/v1/results/{job}')
    def result(job:str):
        if not re.fullmatch(r'[a-f0-9]{32}',job): raise HTTPException(404,'Unknown result')
        rec=jobs.get(job)
        if not rec: raise HTTPException(404,'Unknown result')
        ext='png' if rec['model']=='flux' else 'mp4'; outputs.reload()
        p=ROOT/(job+'.'+ext)
        if not p.is_file(): raise HTTPException(404,'Result not ready')
        return FileResponse(p,media_type='image/png' if ext=='png' else 'video/mp4',filename=p.name,content_disposition_type='inline')
    return web
