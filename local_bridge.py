
import sys, os, re, json, subprocess, pathlib, webbrowser, secrets, urllib.request, urllib.error, shutil, tempfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qsl, urlencode
from html import unescape
import base64
import collections, time

FILE=pathlib.Path(sys.argv[1]).resolve()
API='https://emilalvaroserrano--hostedvidgen-inference-web.us-east.modal.run'
MEDIA_API=None
if '--deploy' in sys.argv:
    # Only deploy when explicitly requested; old hostedvidgen app is not touched.
    payload=FILE.read_text().split('<!-- MODAL_SERVER_BEGIN\n')[1].split('\nMODAL_SERVER_END -->')[0]
    with tempfile.TemporaryDirectory(prefix='eburon-deploy-') as td:
        server=pathlib.Path(td)/'eburon_media.py'
        server.write_bytes(base64.b64decode(payload))
        subprocess.run([sys.executable,'-m','modal','deploy','--env','main',str(server)],check=True)
try:
    import modal
    MEDIA_API=modal.Function.from_name('eburon-media','api',environment_name='main').get_web_url().rstrip('/')
    if urlsplit(MEDIA_API).scheme!='https' or not (urlsplit(MEDIA_API).hostname or '').endswith('.modal.run'): raise RuntimeError('Unexpected gateway URL')
    print('Multi-model API discovered:',MEDIA_API,flush=True)
except Exception as exc:
    MEDIA_API=None
    print('Multi-model API not deployed or discoverable. Existing LTX is still available.',flush=True)
TOKEN_RE=re.compile(r'wk-[A-Za-z0-9_-]+\.ws-[A-Za-z0-9_-]+')
TOKEN_FILE=pathlib.Path.home()/'.config'/'hostedvidgen'/'proxy-token'

def valid(s):
    s=s.strip().removeprefix('Bearer ').strip()
    return s if TOKEN_RE.fullmatch(s) else ''

def credential():
    if '--fresh' not in sys.argv:
        t=valid(os.environ.get('VIDEO_API_KEY',''))
        if t: return t
        if TOKEN_FILE.is_file():
            t=valid(TOKEN_FILE.read_text())
            if t: return t
        for p in [FILE.parent/'hostedvidgen.html',pathlib.Path.home()/'Downloads'/'hostedvidgen.html']:
            if p.is_file() and p!=FILE:
                m=re.search(r'<input\b[^>]*\bid=[\"\']token[\"\'][^>]*>',p.read_text(errors='ignore'),re.I)
                if m:
                    v=re.search(r'\bvalue=[\"\']([^\"\']+)[\"\']',m.group(0),re.I)
                    if v and valid(unescape(v.group(1))): return valid(unescape(v.group(1)))
        try:
            t=valid(subprocess.check_output(['pbpaste'],text=True))
            if t: return t
        except (OSError,subprocess.SubprocessError): pass
    import modal
    ws=modal.Workspace.from_context()
    t=ws.proxy_tokens.create(name='hostedvidgen-local-studio')
    ws.proxy_tokens.allow(t.token_id,'main')
    return valid(f'{t.token_id}.{t.token_secret}')

try:
    TOKEN=credential()
    if not TOKEN: raise RuntimeError('No valid proxy token could be configured.')
    TOKEN_FILE.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd=os.open(TOKEN_FILE,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,'w') as f: f.write(TOKEN)
    TOKEN_FILE.chmod(0o600)
except Exception as e:
    print('Credential setup failed:',str(e),file=sys.stderr)
    sys.exit(1)

FFMPEG_LOCK=threading.Lock()
ALLOWED_RATIOS={(9,16),(16,9),(1,1),(4,5),(3,4),(4,3),(3,2),(2,3),(21,9),(2,1),(5,4),(9,21)}
def ffmpeg_binary():
    with FFMPEG_LOCK:
        exe=shutil.which('ffmpeg')
        if exe: return exe
        try:
            import imageio_ffmpeg
        except ImportError:
            print('Installing local FFmpeg binary (imageio-ffmpeg) for aspect-ratio formatting...',flush=True)
            subprocess.run([sys.executable,'-m','pip','install','--disable-pip-version-check','imageio-ffmpeg'],check=True,timeout=180,stdout=subprocess.DEVNULL)
            import importlib
            importlib.invalidate_caches()
            import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
def format_video(body,ratio):
    a,b=ratio
    with tempfile.TemporaryDirectory(prefix='hostedvidgen-') as td:
        src=pathlib.Path(td)/'source.mp4'; dst=pathlib.Path(td)/'output.mp4'
        src.write_bytes(body)
        # largest exact even-sized crop inside the native result, preserving duration and FPS
        vf=f"crop=w='2*{a}*floor(min(iw/{a},ih/{b})/2)':h='2*{b}*floor(min(iw/{a},ih/{b})/2)':x='(iw-ow)/2':y='(ih-oh)/2',setsar=1"
        subprocess.run([ffmpeg_binary(),'-hide_banner','-loglevel','error','-y','-i',str(src),'-map','0:v:0','-map','0:a?','-vf',vf,'-c:v','libx264','-crf','18','-preset','fast','-pix_fmt','yuv420p','-c:a','aac','-movflags','+faststart',str(dst)],check=True,timeout=180,capture_output=True)
        return dst.read_bytes(),f'Local FFmpeg crop: {a}:{b}; original playback duration preserved'


# Tail historical logs and follow live logs separately (Modal CLI forbids combining them).
LOG_LOCK=threading.Lock()
LOG_STOP=threading.Event()
LOG_BUFFER=collections.deque(maxlen=1500)
LOG_SEQ=0
LOG_STATE='Connecting to Modal logs'
LOG_PROC=None
ANSI=re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
def add_log(line):
    global LOG_SEQ
    line=ANSI.sub('',line).strip()
    line=TOKEN_RE.sub('[redacted proxy token]',line)
    line=re.sub(r'\b(?:ws|as|ak|wk)-[A-Za-z0-9_-]{12,}\b|\bhf_[A-Za-z0-9]{12,}\b','[redacted credential]',line)
    if not line:return
    with LOG_LOCK:
        LOG_SEQ+=1
        LOG_BUFFER.append({'id':LOG_SEQ,'text':line[:16000]})
def log_state(state):
    global LOG_STATE
    with LOG_LOCK: LOG_STATE=state

def run_log_command(flags):
    global LOG_PROC
    cmd=[sys.executable,'-m','modal','app','logs','eburon-media','--env','main','--timestamps','--show-function-id','--show-container-id',*flags]
    env={**os.environ,'PYTHONUNBUFFERED':'1','NO_COLOR':'1','TERM':'dumb'}
    proc=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',errors='replace',bufsize=1,env=env)
    with LOG_LOCK: LOG_PROC=proc
    try:
        if LOG_STOP.is_set():proc.terminate()
        for line in proc.stdout:
            if LOG_STOP.is_set():break
            add_log(line)
        return proc.wait()
    finally:
        if proc.poll() is None:proc.terminate()
        with LOG_LOCK:
            if LOG_PROC is proc:LOG_PROC=None

def follow_logs():
    try:
        log_state('Loading recent Modal logs')
        run_log_command(['--tail','150'])
    except Exception as exc:add_log('[Bridge] History error: '+str(exc))
    while not LOG_STOP.is_set():
        try:
            log_state('Following Modal logs')
            rc=run_log_command(['--follow'])
            if not LOG_STOP.is_set():add_log(f'[Bridge] Log stream ended (exit {rc}); reconnecting.')
        except Exception as exc:add_log('[Bridge] Log stream error: '+str(exc))
        log_state('Log stream reconnecting')
        if LOG_STOP.wait(5):break
    log_state('Log monitor stopped')

def logs_json(after):
    with LOG_LOCK:
        return {'lines':[r for r in LOG_BUFFER if r['id']>after],'cursor':LOG_SEQ,'state':LOG_STATE,'dropped':bool(LOG_BUFFER and after<LOG_BUFFER[0]['id']-1)}

def stop_logs():
    LOG_STOP.set()
    with LOG_LOCK:proc=LOG_PROC
    if proc and proc.poll() is None:
        try:proc.terminate()
        except OSError:pass

CAP=secrets.token_urlsafe(24)
ROOT='/'+CAP+'/'
PAGE=FILE.read_text().encode()
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**kw): return None
opener=urllib.request.build_opener(NoRedirect())
class Handler(BaseHTTPRequestHandler):
    def log_message(self,fmt,*args): pass
    def send_bytes(self,status,body,ctype='application/json',extra=None):
        self.send_response(status)
        self.send_header('Content-Type',ctype)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        if extra:
            for k,v in extra.items(): self.send_header(k,v)
        self.end_headers()
        try: self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError): pass
    def err(self,status,msg):
        print(f'Local bridge {self.command} -> {status}: {msg}',flush=True)
        self.send_bytes(status,json.dumps({'detail':msg}).encode())
    def process(self,method):
        host='127.0.0.1:'+str(self.server.server_port)
        origin='http://'+host
        if self.headers.get('Host')!=host: return self.err(403,'Invalid host')
        if self.headers.get('Origin') not in (None,origin): return self.err(403,'Invalid origin')
        path=urlsplit(self.path)
        if method=='GET' and path.path in ('/favicon.ico',ROOT+'favicon.ico'):
            return self.send_bytes(204,b'', 'image/x-icon')
        if method=='GET' and path.path==ROOT:
            return self.send_bytes(200,PAGE,'text/html; charset=utf-8')
        if self.headers.get('X-HostedVidgen-Local')!='1': return self.err(403,'Local bridge request missing required header (not a Modal authentication error)')
        ratio=(3,2)
        media=False
        if method=='GET' and path.path==ROOT+'api/logs':
            try: after=max(0,int(dict(parse_qsl(path.query)).get('after','0')))
            except ValueError: return self.err(400,'Invalid log cursor')
            return self.send_bytes(200,json.dumps(logs_json(after)).encode())
        if method=='GET' and path.path==ROOT+'api/catalog':
            return self.send_bytes(200,json.dumps({'legacy':True,'media':bool(MEDIA_API)}).encode())
        elif path.path.startswith(ROOT+'media/'):
            media=True
            if not MEDIA_API: return self.err(503,'Multi-model API not deployed. Restart with --deploy.')
            route=path.path[len(ROOT+'media/'):]
            if method=='GET' and (route=='health' or re.fullmatch(r'v1/(jobs|results)/[a-f0-9]{32}',route)):
                url=MEDIA_API+'/'+route; data=None
            elif method=='POST' and route=='v1/generations':
                url=MEDIA_API+'/'+route
                ctype=self.headers.get('Content-Type','')
                if not ctype.startswith('multipart/form-data;'): return self.err(415,'Expected multipart form')
                try: n=int(self.headers.get('Content-Length','0'))
                except ValueError: return self.err(400,'Invalid content length')
                if not 0<n<=22*1024*1024: return self.err(413,'Input exceeds 22 MiB')
                data=self.rfile.read(n)
            else: return self.err(404,'Unknown media route')
        elif method=='GET' and path.path==ROOT+'api/openapi.json':
            url=API+'/openapi.json'; data=None
        elif method=='POST' and path.path==ROOT+'api/':
            params=parse_qsl(path.query,keep_blank_values=True)
            try:
                ratio=tuple(map(int,dict(params).get('local_ratio','3:2').split(':')))
            except ValueError: return self.err(400,'Invalid aspect ratio')
            if ratio not in ALLOWED_RATIOS: return self.err(400,'Unsupported aspect ratio')
            url=API+'/?'+urlencode([(k,v) for k,v in params if k!='local_ratio'])
            ctype=self.headers.get('Content-Type','')
            if not ctype.startswith('multipart/form-data;'): return self.err(415,'Expected multipart image upload')
            try: n=int(self.headers.get('Content-Length','0'))
            except ValueError: return self.err(400,'Invalid content length')
            if not 0<n<=42*1024*1024: return self.err(413,'Image upload exceeds allowed size')
            data=self.rfile.read(n)
        else: return self.err(404,'Unknown route')
        headers={'Authorization':'Bearer '+TOKEN,'Accept':'*/*','Accept-Encoding':'identity'}
        if data is not None: headers['Content-Type']=ctype
        req=urllib.request.Request(url,data=data,headers=headers,method=method)
        try:
            try: resp=opener.open(req,timeout=620)
            except urllib.error.HTTPError as e: resp=e
            with resp:
                status=resp.code
                body=resp.read(256*1024*1024+1)
                if len(body)>256*1024*1024: return self.err(502,'Upstream response too large')
                ctype=resp.headers.get('Content-Type','application/octet-stream')
                call=resp.headers.get('modal-function-call-id')
                print(method,path.path.rsplit('/',1)[-1] or '/', '->',status,flush=True)
                if status in (401,403):
                    return self.err(status,'Upstream Modal returned '+str(status)+'. If the proxy token was revoked or lacks main access, restart the launcher with --fresh.')
                extra={'modal-function-call-id':call} if call else {}
                if not media and method=='POST' and status==200 and (ctype.startswith('video/') or body[4:8]==b'ftyp'):
                    try:
                        body,fmt=format_video(body,ratio)
                        extra['X-HostedVidgen-Format']=fmt
                        ctype='video/mp4'
                    except Exception as e:
                        print('Local formatting failed:',str(e),flush=True)
                        extra['X-HostedVidgen-Format']='Local crop failed; original video returned. See terminal.'
                self.send_bytes(status,body,ctype,extra)
        except (urllib.error.URLError,TimeoutError,OSError) as e:
            self.err(502,'Modal connection failed: '+str(e))
    def do_GET(self): self.process('GET')
    def do_POST(self): self.process('POST')

httpd=ThreadingHTTPServer(('127.0.0.1',0),Handler)
url=f'http://127.0.0.1:{httpd.server_port}{ROOT}'
print('HostedVidgen Studio ready:',url,flush=True)
print('Keep this terminal open. Ctrl+C stops the local server.',flush=True)
threading.Thread(target=follow_logs,daemon=True,name="modal-log-monitor").start()
webbrowser.open(url)
try: httpd.serve_forever()
except KeyboardInterrupt: pass
finally:
    stop_logs()
    httpd.server_close()
