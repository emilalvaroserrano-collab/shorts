import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { createGateway, modalURL } from '../api/gateway.js';

const env={STUDIO_ACCESS_MODE:'vercel-protected',MODAL_MEDIA_API_URL:'https://example.modal.run',MODAL_PROXY_TOKEN:'wk-test.ws-test'};
async function withServer(fetchImpl, action, serverEnv=env) {
  const server=http.createServer(createGateway({env:serverEnv,fetchImpl}));
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const base='http://127.0.0.1:'+server.address().port+'/api/gateway?route=';
  const req=(route,opts={})=>fetch(base+encodeURIComponent(route),opts);
  try {await action(req);} finally {server.closeAllConnections();await new Promise(r=>server.close(r));}
}
test('Modal URL validation',()=>{
  assert.equal(modalURL('https://example.modal.run/'),'https://example.modal.run');
  for(const s of ['http://example.modal.run','https://evil.example/','https://example.modal.run/a','https://example.modal.run/?x=y','https://example.modal.run@evil.example/'])assert.throws(()=>modalURL(s));
});
test('platform-protected route restrictions and CPU-only catalog',async()=>{
  const calls=[];
  await withServer(async(url,options)=>{
    calls.push([url,options.method,options.headers.Authorization]);
    return Response.json({models:[{id:'flux'},{id:'wan'},{id:'h3'}]});
  },async req=>{
    assert.equal((await req('media/v1/arbitrary')).status,404);
    const c=await req('catalog');assert.equal(c.status,200);
    assert.deepEqual((await c.json()).models,['flux','wan','h3']);
    assert.deepEqual(calls,[['https://example.modal.run/health','GET','Bearer wk-test.ws-test']]);
  });
});
test('multipart generation, polling and large streamed result',async()=>{
  const job='a'.repeat(32);const calls=[];
  await withServer(async(url,o)=>{
    calls.push(url);
    if(url.endsWith('/generations')){
      assert.equal(o.method,'POST');assert.ok(o.headers['Content-Type'].includes('multipart/form-data'));
      assert.ok(Buffer.isBuffer(o.body));assert.ok(o.body.toString().includes('flux'));
      return Response.json({job_id:job,status:'submitted'},{status:202});
    }
    if(url.includes('/jobs/'))return Response.json({status:'succeeded'});
    if(url.includes('/results/'))return new Response(new Uint8Array(6_000_000),{headers:{'content-type':'image/png'}});
    throw Error('Unexpected request');
  },async req=>{
    const f=new FormData();f.append('model','flux');f.append('mode','t2i');f.append('prompt','test');
    const a=await req('media/v1/generations',{method:'POST',body:f});assert.equal(a.status,202);assert.equal((await a.json()).job_id,job);
    assert.equal((await(await req('media/v1/jobs/'+job)).json()).status,'succeeded');
    const b=await req('media/v1/results/'+job);assert.equal(b.status,200);assert.equal((await b.arrayBuffer()).byteLength,6_000_000);
    assert.equal(calls.length,3);
  });
});
test('reject non-multipart submission without contacting upstream',async()=>{
  await withServer(async()=>{throw Error('Must not contact Modal');},async req=>{
    assert.equal((await req('media/v1/generations',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'})).status,415);
  });
});
test('upstream authentication errors are not confused with studio login',async()=>{
  await withServer(async()=>new Response('Unauthorized',{status:401}),async req=>{
    assert.equal((await req('media/health')).status,502);
  });
});

test('fail closed if platform protection has not been explicitly configured',async()=>{
  for(const value of [undefined,'','public','wrong']){
    let calls=0;
    await withServer(async()=>{calls++;throw Error('Must not contact Modal');},async req=>{
      assert.equal((await req('catalog')).status,503);
      const f=new FormData();f.append('model','flux');
      assert.equal((await req('media/v1/generations',{method:'POST',body:f})).status,503);
      assert.equal(calls,0);
    },{...env,STUDIO_ACCESS_MODE:value});
  }
});
test('platform-protected connection needs no application access key',async()=>{
  await withServer(async()=>Response.json({models:[{id:'flux'}]}),async req=>{
    const r=await req('catalog');
    assert.equal(r.status,200);
    assert.deepEqual((await r.json()).models,['flux']);
  });
});
