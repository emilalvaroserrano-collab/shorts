import { timingSafeEqual } from 'node:crypto';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';

const LIMIT = 4_100_000;
const JOB = '[a-f0-9]{32}';
const SAFE_PATH = new RegExp('^media/v1/(jobs|results)/'+JOB+'$');

export function modalURL(value) {
  if (!value) return null;
  let u;
  try { u = new URL(value.trim()); } catch { throw new Error('Invalid Modal URL'); }
  if (u.protocol !== 'https:' || !u.hostname.endsWith('.modal.run') ||
      u.username || u.password || u.port || u.search || u.hash ||
      u.pathname !== '/') throw new Error('Expected an HTTPS Modal origin');
  return u.origin;
}
function sameSecret(a, b) {
  const x = Buffer.from(String(a || '')), y = Buffer.from(String(b || ''));
  return x.length === y.length && timingSafeEqual(x, y);
}
function json(res, status, data) {
  res.statusCode = status;
  res.setHeader('Content-Type', 'application/json; charset=utf-8');
  res.end(JSON.stringify(data));
}
function fail(status, message) {
  const e = new Error(message); e.status = status; return e;
}
async function multipart(req) {
  const type = String(req.headers['content-type'] || '');
  if (!/^multipart\/form-data;\s*boundary=/i.test(type)) throw fail(415, 'Expected multipart/form-data');
  if (Number(req.headers['content-length'] || 0) > LIMIT) throw fail(413, 'Upload exceeds 4.1 MB');
  const parts = []; let size = 0;
  for await (const part of req) {
    const chunk = Buffer.isBuffer(part) ? part : Buffer.from(part);
    size += chunk.length;
    if (size > LIMIT) throw fail(413, 'Upload exceeds 4.1 MB');
    parts.push(chunk);
  }
  if (!size) throw fail(400, 'Empty request');
  return { type, body: Buffer.concat(parts) };
}
function readToken(value) {
  const s = String(value || '').trim().replace(/^Bearer\s+/i, '');
  if (!/^wk-[A-Za-z0-9_-]+\.ws-[A-Za-z0-9_-]+$/.test(s)) throw fail(503, 'Set a valid Modal proxy token in Vercel environment variables');
  return s;
}
function ltxQuery(query) {
  const p = new URLSearchParams();
  const prompt = query.get('prompt') || '';
  const negative = query.get('negative_prompt') || '';
  const frames = Number(query.get('num_frames'));
  const steps = Number(query.get('num_inference_steps'));
  if (!prompt.trim() || prompt.length > 12000 || negative.length > 12000 ||
      !Number.isInteger(frames) || frames < 25 || frames > 241 || (frames - 1) % 8 ||
      !Number.isInteger(steps) || steps < 1 || steps > 60) throw fail(422, 'Invalid LTX generation parameters');
  for (const [k,v] of Object.entries({prompt,negative_prompt:negative,num_frames:String(frames),num_inference_steps:String(steps)})) p.set(k,v);
  if (query.has('seed')) {
    const seed = query.get('seed');
    if (!/^\d+$/.test(seed) || Number(seed) > 4294967295) throw fail(422,'Invalid seed');
    p.set('seed',seed);
  }
  return p;
}
export function createGateway({ env = process.env, fetchImpl = fetch } = {}) {
  return async function gateway(req, res) {
    res.setHeader('Cache-Control', 'private, no-store');
    res.setHeader('X-Content-Type-Options', 'nosniff');
    res.setHeader('Referrer-Policy', 'no-referrer');
    try {
      const access = String(env.STUDIO_ACCESS_KEY || '').trim();
      if (access.length < 24) throw fail(503,'Configure STUDIO_ACCESS_KEY (at least 24 characters) in Vercel');
      if (!sameSecret(req.headers['x-studio-key'], access)) throw fail(401,'Invalid studio access key');
      const query = new URL(req.url, 'http://localhost').searchParams;
      const route = query.get('route') || '';
      const method = req.method;
      if (!['GET','POST'].includes(method)) throw fail(405,'Method not allowed');
      const media = modalURL(env.MODAL_MEDIA_API_URL || env.HOSTEDIMAGEN_API_BASE_URL);
      const ltx = modalURL(env.MODAL_LTX_API_URL);
      const token = readToken(env.MODAL_PROXY_TOKEN || env.HOSTEDIMAGEN_API_TOKEN || env.VIDEO_API_KEY);
      const legacyToken = env.MODAL_LTX_PROXY_TOKEN ? readToken(env.MODAL_LTX_PROXY_TOKEN) : token;
      const call = (url, auth, opts = {}) => fetchImpl(url, {
        method:'GET', ...opts, redirect:'error',
        headers:{Authorization:'Bearer '+auth, Accept:'*/*', ...(opts.headers||{})},
        signal:AbortSignal.timeout(opts.timeout || 20000)
      });
      if (route === 'catalog' && method === 'GET') {
        const mediaProbe = async () => {
          if (!media) return { media:false,models:[],mediaError:'MODAL_MEDIA_API_URL not set' };
          try {
            const r = await call(media+'/health',token);
            if (!r.ok) return {media:false,models:[],mediaError:'Upstream HTTP '+r.status};
            const j = await r.json();
            const models = (Array.isArray(j.models)?j.models:[]).map(x=>x.id).filter(x=>['h3','wan','flux'].includes(x));
            return {media:models.length>0,models,mediaError:models.length?'':'No supported models advertised'};
          } catch { return {media:false,models:[],mediaError:'Modal health request failed'}; }
        };
        const ltxProbe = async () => {
          if (!ltx) return false;
          try { const r=await call(ltx+'/openapi.json',legacyToken); return r.ok && !!(await r.json()).paths?.['/']?.post; }
          catch {return false;}
        };
        const [m,l] = await Promise.all([mediaProbe(),ltxProbe()]);
        return json(res,200,{...m,legacy:l});
      }
      let url, auth, isBinary=false, isPost=false, timeout=20000;
      if (method==='GET' && (route==='media/health'||SAFE_PATH.test(route))) {
        if (!media) throw fail(503,'MODAL_MEDIA_API_URL not configured');
        url=media+'/'+route.slice(6); auth=token; isBinary=route.startsWith('media/v1/results/');
        if(isBinary)timeout=270000;
      } else if(method==='POST' && route==='media/v1/generations') {
        if (!media) throw fail(503,'MODAL_MEDIA_API_URL not configured');
        url=media+'/v1/generations';auth=token;isPost=true;timeout=30000;
      } else if(method==='GET' && route==='ltx/openapi.json') {
        if(!ltx)throw fail(503,'Legacy LTX is not configured');
        url=ltx+'/openapi.json';auth=legacyToken;
      } else if(method==='POST' && route==='ltx/generate') {
        if(!ltx)throw fail(503,'Legacy LTX is not configured');
        url=ltx+'/?'+ltxQuery(query);auth=legacyToken;isPost=true;isBinary=true;timeout=270000;
      } else throw fail(404,'Unsupported API route');
      const options={method,timeout};
      if(isPost){const {type,body}=await multipart(req);options.body=body;options.headers={'Content-Type':type};}
      const upstream=await call(url,auth,options);
      if(!upstream.ok){
        await upstream.body?.cancel();
        const status=upstream.status===401||upstream.status===403?502:upstream.status;
        return json(res,status,{error:'Modal upstream HTTP '+upstream.status,detail:upstream.status===401||upstream.status===403?'Verify the proxy token and environment access.':'Check the model parameters or Modal logs.'});
      }
      if(isBinary){
        const type=(upstream.headers.get('content-type')||'').split(';')[0].toLowerCase();
        if(!['image/png','video/mp4','application/octet-stream'].includes(type)||!upstream.body){
          await upstream.body?.cancel();throw fail(502,'Expected a generated media stream');
        }
        res.statusCode=upstream.status;
        res.setHeader('Content-Type',type);
        // Deliberately omit Content-Length and stream instead of buffering large MP4s.
        res.flushHeaders?.();
        await pipeline(Readable.fromWeb(upstream.body),res);
        return;
      }
      const body=await upstream.text();
      if(body.length>1_000_000)throw fail(502,'Unexpected upstream response size');
      let data;try{data=JSON.parse(body.replaceAll(token,'[redacted]').replaceAll(legacyToken,'[redacted]'));}catch{throw fail(502,'Expected Modal JSON response');}
      return json(res,upstream.status,data);
    } catch(e) {
      if(res.headersSent){res.destroy();return;}
      if(e.status)return json(res,e.status,{error:e.message});
      const timed=e.name==='TimeoutError'||e.name==='AbortError';
      return json(res,timed?504:502,{error:timed?'Modal request timed out; check the existing job before retrying.':'Modal gateway request failed; verify configuration and deployment.'});
    }
  };
}
export default createGateway();
