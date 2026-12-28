'use strict';
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const {setTimeout:delay}=require('node:timers/promises');
const {chromium}=require('playwright');

const port=Number(process.env.STREAM_UI_BROWSER_TEST_PORT||41983);
const baseURL='http://127.0.0.1:'+port;
const python=process.env.PYTHON||'python';

async function waitForServer(child){
  let lastError=null;
  for(let attempt=0;attempt<120;attempt++){
    if(child.exitCode!==null)throw new Error('Stream fixture server exited early.');
    try{
      const response=await fetch(baseURL,{signal:AbortSignal.timeout(1000)});
      if(response.ok)return;
      lastError=new Error('HTTP '+response.status);
    }catch(error){lastError=error;}
    await delay(150);
  }
  throw new Error('Stream fixture server did not become ready: '+String(lastError));
}

(async()=>{
  const server=spawn(python,['python/test/stream_browser_fixture_server.py'],{
    cwd:process.cwd(),
    env:{...process.env,STREAM_BROWSER_TEST_PORT:String(port),PYTHONPATH:'python'}
  });
  let serverOutput='';
  server.stdout.on('data',chunk=>{serverOutput+=chunk.toString();});
  server.stderr.on('data',chunk=>{serverOutput+=chunk.toString();});
  let browser=null;
  try{
    await waitForServer(server);
    browser=await chromium.launch({headless:true,args:['--no-sandbox']});
    const page=await browser.newPage({viewport:{width:1365,height:900}});
    const pageErrors=[];
    page.on('pageerror',error=>pageErrors.push(error.message));
    const response=await page.goto(baseURL,{waitUntil:'domcontentloaded',timeout:20000});
    assert.equal(response.status(),200,'City Stream dashboard should render');
    await page.waitForFunction(()=>window.StreamUI&&document.querySelector('#menu_live_status'));
    assert.equal(await page.locator('#menu_live_status').getAttribute('data-mode'),'city');
    await page.evaluate(()=>window.updateZoomStatus());
    assert.equal(await page.locator('#menu_live_status use').getAttribute('href'),'#stream-icon-city',
      'Updating the mode label must preserve the reusable mode icon');
    assert.equal(await page.locator('#menu_live_status [data-mode-label]').textContent(),'LIVE · CITY');
    assert.ok(await page.locator('.stream-icon-defs symbol').count()>=20,
      'The dashboard should render the shared SVG sprite');
    assert.ok(await page.locator('.dock-title').count()>=6,
      'Settings dock panels should use the shared icon-and-label component');

    const race=await page.request.get(baseURL+'/__test/stream?mode=race');
    assert.equal(race.status(),200,'Race Stream dashboard should render');
    const raceHtml=await race.text();
    assert.match(raceHtml,/id="menu_live_status" data-mode="race"/);
    assert.match(raceHtml,/href="#stream-icon-flag"/);
    assert.ok(raceHtml.includes('id="stream_confirm_dialog"'));

    await page.evaluate(()=>{
      const trigger=document.createElement('button');
      trigger.type='button';trigger.id='stream_ui_focus_origin';trigger.textContent='Focus origin';
      document.body.appendChild(trigger);trigger.focus();
      window.__streamConfirmResult='pending';
      window.StreamUI.confirm({
        title:'Accessible confirmation',
        message:'Use Tab to move through the actions, then Escape to cancel.',
        confirmLabel:'Continue'
      }).then(result=>{window.__streamConfirmResult=result;});
    });
    const dialog=page.locator('#stream_confirm_dialog');
    await page.waitForFunction(()=>document.querySelector('#stream_confirm_dialog').classList.contains('is-open'),null,{timeout:5000});
    await page.waitForFunction(()=>document.activeElement.id==='stream_confirm_accept',null,{timeout:3000});
    assert.equal(await page.evaluate(()=>document.activeElement.id),'stream_confirm_accept',
      'The confirmation dialog should move focus to its primary action');
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'stream_confirm_cancel',
      'Tab should cycle within the modal');
    await page.keyboard.press('Shift+Tab');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'stream_confirm_accept',
      'Shift+Tab should cycle within the modal');
    await page.keyboard.press('Escape');
    await page.waitForFunction(()=>window.__streamConfirmResult===false,null,{timeout:3000});
    assert.equal(await dialog.getAttribute('aria-hidden'),'true');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'stream_ui_focus_origin',
      'Closing the modal should restore focus to the previous control');
    assert.equal(await page.locator('body').evaluate(node=>node.classList.contains('stream-dialog-open')),false,
      'Closing the last modal should release the page scroll lock');

    await page.evaluate(()=>window.showToast('UI design-system toast',4000,'success'));
    await page.waitForFunction(()=>document.querySelector('#toast').dataset.visible==='true');
    assert.equal(await page.locator('#toast').getAttribute('data-tone'),'success');
    assert.equal(await page.locator('#toast .toast-message').textContent(),'UI design-system toast');
    assert.equal(await page.locator('#toast use').getAttribute('href'),'#stream-icon-check');

    assert.deepEqual(pageErrors,[],'Stream UI should not throw uncaught browser exceptions');
    console.log('Stream UI design-system smoke test passed: City/Race identity, SVG sprite, shared dock icons, modal focus trap/restoration, Escape cancellation and typed toast.');
  }catch(error){
    error.message+='\nFixture server output:\n'+serverOutput;
    throw error;
  }finally{
    if(browser)await browser.close().catch(()=>{});
    server.kill('SIGTERM');
    await Promise.race([new Promise(resolve=>server.once('exit',resolve)),delay(3000)]);
    if(server.exitCode===null)server.kill('SIGKILL');
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
