import assert from 'node:assert/strict';
import {test} from 'node:test';
import {pathToFileURL} from 'node:url';
import {startChatFixture} from './fixtures/chat-experience-server.mjs';

const moduleUrl=process.env.RADHOUSE_PLAYWRIGHT_MODULE
  ? pathToFileURL(process.env.RADHOUSE_PLAYWRIGHT_MODULE).href
  : new URL('../node_modules/@playwright/test/index.mjs',import.meta.url).href;
const {chromium,expect}=await import(moduleUrl);

async function setup(t) {
  const streams=new Map(),stops=[];
  let polls=0,release;
  const stopPending=new Promise(resolve=>{release=resolve;});
  const fixture=await startChatFixture({
    features:{reply_streaming:true,reply_stop:true},
    async handleRequest({req,res,path,json,turns,requests}){
      if(path==='/chat/reply')polls++;
      if(path==='/auth/logout'){json({});return true;}
      if(path==='/chat/messages' && req.method==='POST'){
        let body='';for await(const chunk of req)body+=chunk;
        const data=JSON.parse(body);requests.push(data);
        turns.push({...data,seq:turns.length+1,status:'waiting'});
        json({turns,accepted_request_id:data.request_id});
        return true;
      }
      const match=path.match(/^\/chat\/messages\/([^/]+)\/(stop|events)$/);
      if(!match)return false;
      const [,id,operation]=match;
      if(operation==='events'){
        res.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-store'});
        res.write(': ready\n\n');
        streams.set(id,res);
      }else{
        stops.push({id,method:req.method,csrf:req.headers['x-radhouse-csrf']});
        const status=await stopPending;
        if(status!==200){res.writeHead(status);res.end('{"error":"assistant_unavailable"}');}
        else json({turns,stopped_request_id:id,status:'cancelled'});
      }
      return true;
    }
  });
  const active=fixture.turns.at(-1);
  Object.assign(active,{status:'running',output:null});
  const browser=await chromium.launch({headless:true,executablePath:process.env.RADHOUSE_CHROMIUM_EXECUTABLE_PATH});
  const page=await browser.newPage({viewport:{width:1280,height:800}});
  const errors=[];
  page.on('pageerror',error=>errors.push(error.message));
  t.after(async()=>{
    release(503);
    for(const stream of streams.values())stream.end();
    await browser.close();
    await fixture.close();
    assert.deepEqual(errors,[]);
  });
  await page.goto(fixture.origin);
  await expect.poll(()=>streams.has(active.request_id)).toBe(true);
  function event(id,seq,name,delta){
    const data=JSON.stringify({request_id:id,seq,event:name,delta});
    streams.get(id).write(`id: ${seq}\nevent: ${name}\ndata: ${data}\n\n`);
  }
  return {page,fixture,active,stops,streams,release,event,polls:()=>polls};
}

test('SSE deltas are transient, Stop preserves the next draft and only the server advances the queue',async t=>{
  const {page,fixture,active,stops,streams,release,event}=await setup(t);
  const id=active.request_id;
  const stop=page.getByRole('button',{name:'Stop reply'});
  await expect(stop).toBeEnabled();
  const preview=page.locator('.live-answer');
  event(id,0,'message.delta','Hello');
  await expect(preview).toHaveText('Hello');
  event(id,0,'message.delta','duplicate');
  event(id,1,'message.delta',' <img src=x>');
  await expect(preview).toHaveText('Hello <img src=x>');
  await expect(preview.locator('img')).toHaveCount(0);
  for(const width of [390,320]){
    await page.setViewportSize({width,height:760});
    for(const button of [stop,page.locator('#send')]){
      const box=await button.boundingBox();
      assert.ok(box && box.x>=0 && box.x+box.width<=width && box.height>=44);
    }
    assert.ok(await page.locator('#compose').evaluate(form=>form.scrollWidth<=form.clientWidth+1));
  }
  await page.locator('#message').fill('One follow-up');
  await page.locator('#send').click();
  await expect(page.getByRole('button',{name:'Cancel follow-up'})).toBeVisible();
  await expect(preview).toHaveText('Hello <img src=x>');
  assert.equal(streams.size,1);
  const next=fixture.turns.at(-1);
  await page.locator('#message').fill('Please keep this draft');
  await stop.click();
  await expect(stop).toBeDisabled();
  await expect.poll(()=>stops.length).toBe(1);
  assert.deepEqual(stops,[{id,method:'POST',csrf:'synthetic'}]);
  Object.assign(active,{status:'cancelled',error:'reply_cancelled',output:'Saved partial'});
  next.status='running';
  release(200);
  await expect(page.locator('[data-request-id="fixture-11"] .answer')).toHaveText('Saved partial');
  await expect(page.locator('[data-request-id="fixture-11"] .turn-error')).toHaveText('Reply stopped.');
  await expect.poll(()=>streams.has(next.request_id)).toBe(true);
  await expect(stop).toBeEnabled();
  event(next.request_id,1,'message.delta','Second');
  await expect(preview).toHaveText('Second');
  Object.assign(next,{status:'completed',output:'**Saved second answer**'});
  event(next.request_id,2,'run.completed');
  await expect(page.locator('.answer strong').last()).toHaveText('Saved second answer');
  await expect(stop).toBeHidden();
  await expect(preview).toHaveCount(0);
  await expect(page.locator('#message')).toHaveValue('Please keep this draft');
  assert.equal(fixture.requests.length,1);
});

test('a failed stop leaves the reply live and a disconnected stream falls back to polling',async t=>{
  const {page,active,streams,release,event,polls}=await setup(t);
  const stop=page.locator('#stop-reply');
  event(active.request_id,1,'message.delta','Partial');
  await expect(page.locator('.live-answer')).toHaveText('Partial');
  release(503);
  await stop.click();
  await expect(page.locator('#notice')).toContainText('couldn’t confirm');
  await expect(stop).toBeEnabled();
  streams.get(active.request_id).end();
  await expect.poll(polls).toBeGreaterThan(0);
  await expect(page.locator('.live-answer')).toHaveText('Partial');
  Object.assign(active,{status:'completed',output:'Confirmed'});
  await expect(page.locator('.answer').last()).toHaveText('Confirmed');
  await expect(page.locator('#notice')).toBeHidden();
  await expect(stop).toBeHidden();
});

test('sign out clears the partial answer and closes the event stream',async t=>{
  const {page,active,streams,event}=await setup(t);
  event(active.request_id,1,'message.delta','Visible while signed in');
  await expect(page.locator('.live-answer')).toBeVisible();
  await page.locator('#logout').click();
  await expect(page.locator('#login-view')).toBeVisible();
  await expect(page.locator('#messages')).toBeEmpty();
  await expect.poll(()=>streams.get(active.request_id).destroyed).toBe(true);
});

test('public updates become live text, never private tool details, then a saved answer',async t=>{
  const {page,active,streams,event}=await setup(t);
  const id=active.request_id;
  function emit(seq,name,fields){
    streams.get(id).write(`event: ${name}\ndata: ${JSON.stringify({request_id:id,run_id:'sample',seq,event:name,...fields})}\n\n`);
  }
  await page.setViewportSize({width:390,height:740});
  emit(1,'message.interim',{text:'Comparing the two cabins…'});
  await expect(page.locator('.live-note')).toHaveText('Comparing the two cabins…');
  emit(2,'tool.started',{preview:'PRIVATE TOOL INPUT'});
  emit(3,'reasoning.available',{text:'PRIVATE REASONING'});
  await expect(page.locator('.live-step')).toHaveText('Using a tool…');
  await expect(page.locator('#messages')).not.toContainText('PRIVATE');
  emit(4,'message.delta',{delta:'Birch 🌲'});
  emit(5,'message.interim',{already_streamed:true,text:'duplicate'});
  emit(6,'message.delta',{delta:' costs $340.'});
  await expect(page.locator('.live-answer')).toHaveText('Birch 🌲 costs $340.');
  await expect(page.locator('.live-step')).toHaveText('Writing…');
  await expect(page.locator('.live-note')).toBeHidden();
  await expect(page.locator('.live-preview button')).toHaveCount(0);
  assert.ok(await page.locator('.live-preview').evaluate(n=>n.scrollWidth<=n.clientWidth+1));
  Object.assign(active,{status:'completed',output:'**Saved answer**'});
  event(id,7,'run.completed');
  await expect(page.locator('.answer strong').last()).toHaveText('Saved answer');
  await expect(page.locator('.live-preview')).toHaveCount(0);
});

test('stream revocation clears visible text immediately',async t=>{
  const {page,active,streams,event}=await setup(t);
  event(active.request_id,1,'message.delta','Private partial');
  await expect(page.locator('.live-answer')).toHaveText('Private partial');
  streams.get(active.request_id).write('event: run.error\ndata: {"event":"run.error","error":"authentication_required"}\n\n');
  await expect(page.locator('#login-view')).toBeVisible();
  await expect(page.locator('#messages')).toBeEmpty();
});
