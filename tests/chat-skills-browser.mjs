import assert from 'node:assert/strict';
import {test} from 'node:test';
import {chromium,expect} from '@playwright/test';
import {startChatFixture} from './fixtures/chat-experience-server.mjs';

const draft=['\x60\x60\x60skill','name: trip-brief','description: Compare cabin prices','',
  'Compare prices for the same dates.','Include fees and cite the source of each quote.','\x60\x60\x60'].join('\n');

async function setup(t,enabled=true){
  const writes=[], skills=[];
  let fresh=false;
  const fixture=await startChatFixture({features:{skills:enabled},async handleRequest({path,req,res,json}){
    if(path==='/auth/reauthenticate'){
      fresh=true;json({});return true;
    }
    if(path!=='/connections/skills')return;
    if(req.method==='GET')json({skills});
    else if(!fresh){
      res.writeHead(403,{'Content-Type':'application/json'});
      res.end('{"error":"reauthentication_required"}');
    }else{
      let raw='';for await(const chunk of req)raw+=chunk;
      assert.equal(req.headers['x-radhouse-csrf'],'synthetic');
      const item=JSON.parse(raw);writes.push(item);
      if(skills.length){
        res.writeHead(409,{'Content-Type':'application/json'});
        res.end('{"error":"skill_conflict"}');
      }else{
        skills.push({name:item.name,description:item.description});
        json({name:item.name,state:'installed'});
      }
    }
    return true;
  }});
  const turn=fixture.turns.at(-1);
  Object.assign(turn,{text:'Create a skill to compare cabin prices.',output:draft});
  const browser=await chromium.launch({headless:true,executablePath:process.env.RADHOUSE_CHROMIUM_EXECUTABLE_PATH});
  const page=await browser.newPage({viewport:{width:390,height:780}});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  t.after(async()=>{await browser.close();await fixture.close();assert.deepEqual(errors,[]);});
  await page.goto(fixture.origin);
  await expect(page.locator('.assistant .answer').last()).toContainText('trip-brief');
  return {page,fixture,writes};
}
const click=(page,name)=>page.getByRole('button',{name,exact:true}).click({timeout:4000});

test('review, confirm, use and recover a saved Markdown skill on a small screen',async t=>{
  const {page,fixture,writes}=await setup(t);
  await page.locator('#message').fill('Compare these cabins');
  await click(page,'Review skill');
  await expect(page.getByLabel('Name',{exact:true})).toHaveValue('trip-brief');
  await expect(page.getByLabel('Instructions',{exact:true})).toHaveValue(/Include fees/);
  assert.ok(await page.locator('dialog.rh-skills').evaluate(n=>n.scrollWidth<=n.clientWidth+1));
  const purpose=page.getByLabel('When to use it');
  await purpose.fill('Compare rates across sources and explain discrepancies.');
  assert.ok(await purpose.evaluate(n=>n.scrollHeight<=n.clientHeight+1));
  await click(page,'Cancel');
  assert.equal(writes.length,0);
  await click(page,'Review skill');
  await click(page,'Save skill');
  await page.getByLabel('Owner password').fill('synthetic-only');
  await click(page,'Save skill');
  await expect(page.getByRole('heading',{name:'Skill saved'})).toBeVisible();
  assert.equal(writes.length,1);
  assert.deepEqual(Object.keys(writes[0]).sort(),['description','instructions','name']);
  await click(page,'Use in chat');
  await expect(page.locator('#message')).toHaveValue('/skill trip-brief Compare these cabins');
  assert.equal(fixture.requests.length,0);
  await page.locator('#message-options-toggle').click();
  await click(page,'Skills');
  await expect(page.locator('dialog.rh-skills')).toContainText('trip-brief');
  await click(page,'Close');
  await click(page,'Review skill');
  await click(page,'Save skill');
  await expect(page.locator('dialog.rh-skills')).toContainText('This name is taken');
  await expect(page.getByLabel('Instructions',{exact:true})).toHaveValue(/Include fees/);
});

test('no skill controls when the owner setup capability is absent',async t=>{
  const {page,writes}=await setup(t,false);
  await expect(page.locator('#chat-skills')).toBeHidden();
  await expect(page.getByText('Review skill')).toHaveCount(0);
  assert.equal(writes.length,0);
});
