'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const {spawn}=require('node:child_process');
const {setTimeout:delay}=require('node:timers/promises');
const {chromium}=require('playwright');
const vm=require('node:vm');

const port=Number(process.env.STREAM_BROWSER_TEST_PORT||41982);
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
    for(const backend of ['avis','carla']){
      const profile=backend==='avis'?'city':'race';
      const response=await fetch(baseURL+'/__test/simulator-editor?backend='+backend+'&profile='+profile);
      assert.equal(response.status,200,backend+' simulator template should render');
      const html=await response.text();
      assert.ok(!html.includes('{% include'),'Jinja partials must be expanded before serving '+backend);
      assert.ok(html.includes('simulator-editor--'+backend));
      assert.ok(html.includes('simulator-profile--'+profile));
      const scriptStart=html.indexOf('<script>');
      const scriptEnd=html.indexOf('</script>',scriptStart);
      assert.ok(scriptStart>=0&&scriptEnd>scriptStart,backend+' runtime script should render');
      const runtimeScript=html.slice(scriptStart+8,scriptEnd);
      new vm.Script(runtimeScript,{filename:'simulator-'+backend+'.inline.js'});
      assert.ok(html.includes('simulator-base.css'));
      assert.ok(html.includes('simulator-'+backend+'.css'));
      if(backend==='carla'){
        assert.ok(runtimeScript.includes('function initCarlaScene('),'CARLA scene module must be included');
        assert.ok(runtimeScript.includes('function initCameraEditor('),'CARLA camera module must be included');
      }else{
        assert.ok(!runtimeScript.includes('function initCarlaScene('),'AVIS must not include CARLA scene code');
      }
    }
    browser=await chromium.launch({headless:true,args:['--no-sandbox']});
    const page=await browser.newPage({viewport:{width:1365,height:900}});
    // Regression-test the simulator editor with its real Stream stylesheet.
    // The right-hand settings stack must terminate at the content edge with no
    // sticky overlap or horizontal overflow at desktop, tablet and mobile sizes.
    const simulatorTemplate=fs.readFileSync('python/stream/templates/simulator_editor.html','utf8');
    const streamCssFiles=['stream-base.css','stream-workspace.css','stream-responsive.css','stream-panels.css','stream-vision.css'];
    const simulatorCssFiles=['simulator-base.css','simulator-avis.css','simulator-carla.css'];
    const readStyles=files=>files.map(file=>fs.readFileSync('python/stream/static/css/'+file,'utf8')).join(String.fromCharCode(10));
    const sharedStreamCss=readStyles(streamCssFiles);
    const simulatorEditorCss=readStyles(simulatorCssFiles);
    assert.doesNotMatch(simulatorTemplate,/<style>/i,'Simulator styles must be external CSS assets');
    assert.ok(simulatorTemplate.includes('simulator-avis.css'),'AVIS must have a dedicated stylesheet');
    assert.ok(simulatorTemplate.includes('simulator-carla.css'),'CARLA must have a dedicated stylesheet');
    const layoutPage=await browser.newPage({viewport:{width:1365,height:900}});
    const layoutHtml='<!doctype html><html><head><style>'+sharedStreamCss+
      '</style><style>'+simulatorEditorCss+'</style></head><body>'+
      '<header class="sim-top">AVIS Stream</header><main class="sim-layout avis-layout">'+
      '<div class="stack"><section class="panel"><div class="panel-content" style="height:420px">Camera</div></section></div>'+
      '<div class="stack"><section class="panel" style="height:60px">Run controls</section>'+
      '<section class="panel sim-settings-panel" id="sim-settings-panel"><div class="panel-head">Editor</div>'+
      '<div class="panel-content"><form id="settings-form"><div class="avis-settings-toolbar">AVIS</div>'+
      '<div class="setting-block"><div class="grid-two"><div class="field"><label>Host</label><input value="127.0.0.1"></div>'+
      '<div class="field"><label>Port</label><input value="25001"></div></div></div></form></div></section></div></main></body></html>';
    for(const width of [1440,1365,1200,1100,1024,1021,1020,900,520]){
      await layoutPage.setViewportSize({width,height:900});
      await layoutPage.setContent(layoutHtml,{waitUntil:'domcontentloaded'});
      const geometry=await layoutPage.evaluate(()=>{
        const main=document.querySelector('.sim-layout'),panel=document.querySelector('#sim-settings-panel');
        const mainRect=main.getBoundingClientRect(),panelRect=panel.getBoundingClientRect();
        return {
          contentRight:mainRect.right-parseFloat(getComputedStyle(main).paddingRight),
          panelRight:panelRect.right,panelWidth:panelRect.width,
          viewportWidth:innerWidth,
          documentWidth:Math.max(document.documentElement.scrollWidth,document.body.scrollWidth),
          columns:getComputedStyle(main).gridTemplateColumns.trim().split(/\s+/).length
        };
      });
      assert.ok(Math.abs(geometry.panelRight-geometry.contentRight)<=1,
        'Settings must fit the exact right content edge at '+width+': '+JSON.stringify(geometry));
      assert.ok(geometry.panelWidth>=300,'Settings panel must stay readable at '+width);
      assert.ok(geometry.documentWidth<=width+1,'No horizontal overflow at '+width+': '+JSON.stringify(geometry));
      assert.equal(geometry.columns,width>1020?2:1,'Responsive layout breakpoint at '+width);
    }
    await layoutPage.close();


    const pageErrors=[],consoleErrors=[],criticalRequestFailures=[],commandRequests=[];
    const unexpectedHttpResponses=[],expectedInjectedFailures=[];
    page.on('pageerror',error=>pageErrors.push(error.message));
    // This smoke test intentionally injects two HTTP 503 responses to verify
    // failed serial sends and workspace-save retry. Those Chromium console
    // notices are expected; every unexpected HTTP error still fails below.
    page.on('response',response=>{
      if(response.status()<400)return;
      let pathname='';
      try{pathname=new URL(response.url()).pathname;}catch(_){}
      if(pathname==='/favicon.ico')return;
      const method=response.request().method();
      if(response.status()===503&&method==='POST'&&
          (pathname==='/api/arduino-command'||pathname==='/api/workspace')){
        expectedInjectedFailures.push(pathname);
      }else{
        unexpectedHttpResponses.push(response.status()+' '+method+' '+pathname);
      }
    });
    page.on('console',message=>{
      if(message.type()!=='error'||message.text().includes('favicon.ico'))return;
      if(message.text().includes('Failed to load resource: the server responded with a status of 503 (Service Unavailable)'))return;
      consoleErrors.push(message.text());
    });
    page.on('requestfailed',request=>{
      let pathname='';
      try{pathname=new URL(request.url()).pathname;}catch(_){}
      if(pathname.endsWith('.js')||['/api/workspace','/api/arduino-command','/api/diagnostics/bundle'].includes(pathname)){
        criticalRequestFailures.push(pathname+': '+(request.failure()?.errorText||'request failed'));
      }
    });
    page.on('request',request=>{
      if(new URL(request.url()).pathname==='/api/arduino-command'&&request.method()==='POST'){
        commandRequests.push(request.postData()||'');
      }
    });
    let diagnosticPayload=null;
    page.on('request',request=>{
      if(new URL(request.url()).pathname==='/api/diagnostics/bundle'&&request.method()==='POST'){
        try{diagnosticPayload=JSON.parse(request.postData()||'{}');}catch(_){diagnosticPayload=null;}
      }
    });
    // Simulate connection telemetry in the browser only; the Flask fixture stays --without-arduino.
    await page.route('**/api/arduino-output',route=>route.fulfill({
      status:200,contentType:'application/json',body:JSON.stringify({
        enabled:true,connected:true,state:'CONNECTED',lines:[],
        automatic_commands_enabled:false,without_arduino:false,hardware_available:true,
        message:'Browser-test simulated Arduino connection; no serial device is open.'
      })
    }));
    await page.addInitScript(()=>{
      localStorage.setItem('self-driving-robot:arduino-command-history:city',JSON.stringify(['servo 90','servo 95']));
    });
    const workspaceLoaded=page.waitForResponse(response=>response.url().includes('/api/workspace')&&response.request().method()==='GET'&&response.ok(),{timeout:15000});
    const response=await page.goto(baseURL,{waitUntil:'domcontentloaded',timeout:20000});
    await workspaceLoaded;
    assert.equal(response.status(),200,'Stream dashboard should render');
    await page.waitForFunction(()=>window.StreamUI&&document.querySelector('#menu_live_status'));
    assert.equal(await page.locator('#menu_live_status').getAttribute('data-mode'),'city',
      'City dashboard should expose its explicit mode identity');
    assert.equal(await page.locator('#menu_live_status use').getAttribute('href'),'#stream-icon-city',
      'City dashboard should use the City SVG icon');
    assert.ok(await page.locator('.stream-icon-defs symbol').count()>=20,
      'The shared SVG sprite should expose the reusable dashboard icon set');

    const raceResponse=await fetch(baseURL+'/__test/stream?mode=race');
    assert.equal(raceResponse.status,200,'Race dashboard should render');
    const raceHtml=await raceResponse.text();
    assert.match(raceHtml,/id="menu_live_status" data-mode="race"/,
      'Race dashboard should expose its explicit mode identity');
    assert.match(raceHtml,/href="#stream-icon-flag"/,
      'Race dashboard should use its racing flag SVG icon');
    assert.ok(raceHtml.includes('id="stream_confirm_dialog"'),
      'Both modes should receive the shared custom confirmation dialog');

    await page.evaluate(()=>{
      window.__streamConfirmResult='pending';
      window.StreamUI.confirm({
        title:'UI confirmation smoke test',
        message:'This dialog should be accessible and dismissible.',
        confirmLabel:'Continue'
      }).then(result=>{window.__streamConfirmResult=result;});
    });
    await page.waitForFunction(()=>document.querySelector('#stream_confirm_dialog').classList.contains('is-open'));
    await page.locator('#stream_confirm_cancel').click();
    await page.waitForFunction(()=>window.__streamConfirmResult===false,null,{timeout:3000});

    // History entries fill the input only; selecting one does not submit a command.
    await page.locator('#console_toggle_btn').click();
    await page.locator('[data-console-tab="arduino-commands"]').click();
    await page.locator('#arduino_command_history_panel > summary').click();
    const historyButtons=page.locator('#arduino_command_history_list .arduino-history-entry');
    assert.equal(await historyButtons.count(),2,'Saved commands should appear in the visible history');
    const commandInput=page.locator('#arduino_custom_command');
    await page.waitForFunction(()=>!document.querySelector('#arduino_custom_command').disabled,null,{timeout:5000});
    await commandInput.fill('draft command');
    await commandInput.press('ArrowUp');
    assert.equal(await commandInput.inputValue(),'servo 95','ArrowUp should recall the newest command');
    await commandInput.press('ArrowUp');
    assert.equal(await commandInput.inputValue(),'servo 90','A second ArrowUp should recall the prior command');
    await commandInput.press('ArrowDown');
    assert.equal(await commandInput.inputValue(),'servo 95','ArrowDown should move forward in history');
    await commandInput.press('ArrowDown');
    assert.equal(await commandInput.inputValue(),'draft command','ArrowDown should restore the current draft');
    assert.equal(commandRequests.length,0,'Browsing the command history must never submit a serial command');
    await historyButtons.first().click();
    assert.equal(await page.locator('#arduino_custom_command').inputValue(),'servo 95','Newest command should fill the input');
    assert.equal(await page.locator('#arduino_command_feedback').textContent(),'Loaded from history; press Enter or Send to transmit.');
    await page.locator('#arduino_command_history_clear').click();
    assert.equal(await page.locator('#arduino_command_history_count').textContent(),'0');
    assert.equal(await page.evaluate(()=>localStorage.getItem('self-driving-robot:arduino-command-history:city')),'[]');
    const dialogPromise=page.waitForEvent('dialog');
    const favoriteClick=page.locator('#arduino_command_favorite_add').click();
    const favoriteDialog=await dialogPromise;
    await favoriteDialog.accept('Parking position');
    await favoriteClick;
    await page.waitForFunction(()=>document.querySelector('#arduino_command_favorite_count').textContent==='1',null,{timeout:3000});
    await page.locator('#arduino_command_favorites_panel > summary').click();
    await page.locator('#arduino_command_favorites_list .arduino-favorite-load').click();
    assert.equal(await page.locator('#arduino_custom_command').inputValue(),'servo 95','Loading a favorite should only fill the input');
    assert.match(await page.locator('#arduino_command_feedback').textContent(),/Loaded favorite "Parking position"/);
    assert.equal(await page.evaluate(()=>localStorage.getItem('self-driving-robot:arduino-command-history:city')),'[]');

    await page.route('**/api/arduino-command',route=>{
      const body=route.request().postDataJSON()||{};
      if(body.command==='motor 100'){
        return route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({message:'simulated serial transport failure'})});
      }
      return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({
        success:true,command:String(body.command||''),delivery_status:'transmitted_unconfirmed',
        device_acknowledged:false,execution_confirmed:false
      })});
    });
    await commandInput.fill('motor 100');
    await page.locator('#arduino_command_send_btn').click();
    await page.waitForFunction(()=>document.querySelector('#arduino_command_feedback').textContent.includes('Command failed: simulated serial transport failure'),null,{timeout:5000});
    assert.equal(commandRequests.length,1,'Only an explicit Send click may submit a command');
    assert.equal(await page.evaluate(()=>localStorage.getItem('self-driving-robot:arduino-command-history:city')),'[]','Failed sends must not become successful history entries');
    await page.waitForFunction(()=>!document.querySelector('#arduino_command_send_btn').disabled,null,{timeout:5000});
    await commandInput.fill('status');
    await page.locator('#arduino_command_send_btn').click();
    await page.waitForFunction(()=>document.querySelector('#arduino_command_feedback').textContent.includes('Transmitted: status'),null,{timeout:5000});
    assert.deepEqual(await page.evaluate(()=>JSON.parse(localStorage.getItem('self-driving-robot:arduino-command-history:city'))),['status']);
    assert.equal(commandRequests.length,2,'Only the two explicit Send clicks may submit commands');
    await page.unroute('**/api/arduino-command');

    await page.locator('#console_toggle_btn').click();
    await page.waitForFunction(()=>window.StreamState&&document.querySelector('#video_canvas'),null,{timeout:10000});
    const checkbox=page.locator('#ext_crosshair');
    await page.evaluate(()=>{
      document.querySelectorAll('.right-panel details.dock-panel').forEach(panel=>{panel.open=true;});
    });
    await checkbox.check({timeout:5000});
    assert.equal(await checkbox.isChecked(),true);
    assert.equal(await page.locator('#video_canvas').evaluate(canvas=>canvas.classList.contains('crosshair-active')),true);

    await page.keyboard.press('Escape');
    await page.waitForFunction(()=>{
      const checkbox=document.querySelector('#ext_crosshair');
      const canvas=document.querySelector('#video_canvas');
      return checkbox&&!checkbox.checked&&canvas&&!canvas.classList.contains('crosshair-active');
    },null,{timeout:5000});
    await page.waitForFunction(()=>{
      const status=document.querySelector('#ext_workspace_save_status');
      return status&&status.dataset.state==='saved';
    },null,{timeout:8000});

    // Exercise actual zoom, grid and pan interaction handlers in the live dashboard.
    const zoom=page.locator('#workspace_zoom_percent');
    await zoom.fill('150%');
    await zoom.press('Enter');
    assert.equal(await zoom.inputValue(),'150%','Zoom percentage entry should apply');
    assert.ok(Math.abs((await page.evaluate(()=>window.collectStreamWorkspace().view.zoom))-1.5)<0.001);
    assert.equal(await page.locator('#ext_workspace_save_status').getAttribute('data-state'),'unsaved','A local edit must be visibly unsaved before debounce completes');
    await page.waitForFunction(()=>document.querySelector('#ext_workspace_save_status').dataset.state==='saved',null,{timeout:8000});

    await page.locator('#ext_grid').check();
    await page.waitForFunction(()=>window.collectStreamWorkspace().view.grid===true,null,{timeout:5000});
    await page.waitForFunction(()=>document.querySelector('#ext_precision_overlay').childElementCount>0,null,{timeout:5000});

    const beforePan=await page.evaluate(()=>window.collectStreamWorkspace().view);
    await page.locator('[data-tool="pan"]').click();
    const canvasBox=await page.locator('#video_canvas').boundingBox();
    assert.ok(canvasBox&&canvasBox.width>100&&canvasBox.height>100,'Camera canvas should have a measurable viewport');
    await page.mouse.move(canvasBox.x+canvasBox.width*0.30,canvasBox.y+canvasBox.height*0.35);
    await page.mouse.down();
    await page.mouse.move(canvasBox.x+canvasBox.width*0.38,canvasBox.y+canvasBox.height*0.42,{steps:5});
    await page.mouse.up();
    await page.waitForFunction(prior=>{
      const view=window.collectStreamWorkspace().view;
      return Math.abs(view.panX-prior.panX)>1||Math.abs(view.panY-prior.panY)>1;
    },beforePan,{timeout:5000});

    await page.locator('[data-tool="select"]').click();
    await page.locator('#ext_ruler').check();
    const rulerBox=await page.locator('#video_canvas').boundingBox();
    await page.mouse.click(rulerBox.x+rulerBox.width*0.30,rulerBox.y+rulerBox.height*0.55);
    const readRulerAnchor=()=>page.evaluate(()=>{
      const lines=Array.from(document.querySelectorAll('#ext_precision_overlay line'));
      const line=lines.find(node=>node.getAttribute('stroke')==='#22d3ee');
      const frame=Array.from(document.querySelectorAll('#ext_precision_overlay rect')).find(node=>
        node.getAttribute('fill')==='none'&&Number(node.getAttribute('width'))>0&&Number(node.getAttribute('height'))>0);
      if(!line||!frame)return null;
      const x=Number(line.getAttribute('x1')),y=Number(line.getAttribute('y1'));
      const left=Number(frame.getAttribute('x')),top=Number(frame.getAttribute('y'));
      const width=Number(frame.getAttribute('width')),height=Number(frame.getAttribute('height'));
      return {u:(x-left)/width,v:(y-top)/height,x1:x,y1:y,x2:Number(line.getAttribute('x2')),y2:Number(line.getAttribute('y2'))};
    });
    await page.waitForFunction(()=>!!Array.from(document.querySelectorAll('#ext_precision_overlay line')).find(node=>node.getAttribute('stroke')==='#22d3ee'),null,{timeout:5000});
    const anchorBeforeMove=await readRulerAnchor();
    assert.ok(anchorBeforeMove,'Ruler preview should draw its first point and line');
    await page.mouse.move(rulerBox.x+rulerBox.width*0.50,rulerBox.y+rulerBox.height*0.65,{steps:3});
    const anchorAfterMove=await readRulerAnchor();
    assert.ok(Math.abs(anchorAfterMove.u-anchorBeforeMove.u)<0.001&&Math.abs(anchorAfterMove.v-anchorBeforeMove.v)<0.001,'Moving the cursor must not move the first ruler point');
    assert.ok(Math.abs(anchorAfterMove.x2-anchorBeforeMove.x2)>1||Math.abs(anchorAfterMove.y2-anchorBeforeMove.y2)>1,'Ruler preview endpoint should follow the cursor');
    await zoom.fill('125%');await zoom.press('Enter');
    await page.waitForFunction(()=>Math.abs(window.collectStreamWorkspace().view.zoom-1.25)<0.001,null,{timeout:5000});
    const anchorAfterZoom=await readRulerAnchor();
    assert.ok(anchorAfterZoom&&Math.abs(anchorAfterZoom.u-anchorBeforeMove.u)<0.01&&Math.abs(anchorAfterZoom.v-anchorBeforeMove.v)<0.01,'Zoom must preserve the ruler start in image coordinates');
    await zoom.fill('150%');await zoom.press('Enter');
    await page.waitForFunction(()=>Math.abs(window.collectStreamWorkspace().view.zoom-1.5)<0.001,null,{timeout:5000});
    await page.mouse.click(rulerBox.x+rulerBox.width*0.50,rulerBox.y+rulerBox.height*0.65);
    await page.waitForFunction(()=>window.collectStreamWorkspace().annotations.some(item=>item.kind==='ruler'),null,{timeout:5000});
    await page.keyboard.press('Escape');
    await page.waitForFunction(()=>!document.querySelector('#ext_ruler').checked,null,{timeout:5000});

    // Inject one save failure, then verify Retry reaches a successful save.
    await delay(600);
    await page.waitForFunction(()=>{
      const status=document.querySelector('#ext_workspace_save_status');
      return status&&status.dataset.state==='saved';
    },null,{timeout:5000});
    let failNextWorkspacePost=true;
    await page.route('**/api/workspace',async route=>{
      if(route.request().method()==='POST'&&failNextWorkspacePost){
        failNextWorkspacePost=false;
        await route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({message:'Injected workspace failure for retry test'})});
      }else await route.continue();
    });
    await page.locator('#ext_save_workspace').click();
    await page.waitForFunction(()=>{
      const status=document.querySelector('#ext_workspace_save_status');
      return status&&status.dataset.state==='error';
    },null,{timeout:5000});
    assert.equal(await page.locator('#ext_workspace_save_retry').isVisible(),true,'Failed save should expose Retry');
    await page.locator('#ext_workspace_save_retry').click();
    await page.waitForFunction(()=>{
      const status=document.querySelector('#ext_workspace_save_status');
      return status&&status.dataset.state==='saved';
    },null,{timeout:8000});
    await page.unroute('**/api/workspace');

    const persisted=await page.evaluate(async()=>{
      const response=await fetch('/api/workspace',{cache:'no-store'});
      return {ok:response.ok,data:await response.json()};
    });
    assert.equal(persisted.ok,true,'Workspace API should remain available');
    assert.equal(persisted.data.workspace.view.crosshair,false,'Esc should persist Crosshair disabled');
    assert.equal(persisted.data.workspace.view.crosshairPoint,null,'Esc should clear its pinned point');
    assert.ok(Math.abs(Number(persisted.data.workspace.view.zoom)-1.5)<0.001,'Zoom should persist');
    assert.equal(persisted.data.workspace.view.grid,true,'Grid visibility should persist');
    assert.ok(Math.abs(Number(persisted.data.workspace.view.panX)-Number(beforePan.panX))>1||
      Math.abs(Number(persisted.data.workspace.view.panY)-Number(beforePan.panY))>1,'Pan should persist');
    assert.ok(persisted.data.workspace.annotations.some(item=>item.kind==='ruler'),'Ruler measurement should persist');

    const workspaceLoadedAfterReload=page.waitForResponse(response=>response.url().includes('/api/workspace')&&response.request().method()==='GET'&&response.ok(),{timeout:15000});
    await page.reload({waitUntil:'domcontentloaded',timeout:20000});
    await workspaceLoadedAfterReload;
    await page.waitForFunction(()=>window.StreamState&&typeof window.collectStreamWorkspace==='function',null,{timeout:10000});
    await page.waitForFunction(()=>{
      const workspace=window.collectStreamWorkspace();
      return workspace&&workspace.view&&Math.abs(Number(workspace.view.zoom)-1.5)<0.001&&
        workspace.view.grid===true&&workspace.annotations.some(item=>item.kind==='ruler');
    },null,{timeout:10000});
    assert.equal(await page.locator('#ext_crosshair').isChecked(),false,'Crosshair must stay off after reload');
    assert.equal(await page.locator('#ext_grid').isChecked(),true,'Grid should restore after reload');
    assert.equal(await page.locator('#workspace_zoom_percent').inputValue(),'150%','Zoom should restore after reload');
    assert.equal(await page.locator('#video_canvas').evaluate(canvas=>canvas.classList.contains('crosshair-active')),false);

    const diagnosticsPanel=page.locator('#ext_profiles_bundle_panel');
    if(!(await diagnosticsPanel.evaluate(node=>node.open)))await diagnosticsPanel.locator('summary').click();
    assert.equal(await page.locator('#wb_diagnostics_include_frame').isChecked(),false,'Camera images should be opt-in');
    assert.equal(await page.locator('#wb_diagnostics_include_stages').isChecked(),false,'Vision stage images should be opt-in');
    const diagnosticDialogPromise=page.waitForEvent('dialog');
    const diagnosticDownloadPromise=page.waitForEvent('download');
    const diagnosticClickPromise=page.locator('#wb_diagnostics_btn').click();
    const diagnosticDialog=await diagnosticDialogPromise;
    assert.match(diagnosticDialog.message(),/best-effort, not anonymization/i);
    await diagnosticDialog.accept();
    const [diagnosticDownload]=await Promise.all([diagnosticDownloadPromise,diagnosticClickPromise]);
    assert.equal(diagnosticDownload.suggestedFilename(),'stream-diagnostics.zip');
    await page.waitForFunction(()=>document.querySelector('#wb_diagnostics_status').textContent.includes('Text-only diagnostics ZIP exported'),null,{timeout:8000});
    assert.equal(diagnosticPayload.include_frame,false);
    assert.equal(diagnosticPayload.include_stages,false);
    assert.equal(diagnosticPayload.frame,null);
    assert.deepEqual(diagnosticPayload.stages,{});
    assert.deepEqual(pageErrors,[],'Stream UI must not throw uncaught browser exceptions');
    assert.deepEqual(criticalRequestFailures,[],'Critical scripts and API requests must not fail at the network layer');
    assert.deepEqual(unexpectedHttpResponses,[],'Only the two explicitly injected HTTP 503 responses are allowed');
    assert.deepEqual(expectedInjectedFailures.sort(),['/api/arduino-command','/api/workspace'],'Failure-path tests should each observe their intended 503 response');
    assert.deepEqual(consoleErrors,[],'Browser console should not contain unexpected errors during the smoke test');
    console.log('Stream browser smoke test passed: startup, real ArrowUp/Down history, send failures, tools, ruler anchor through zoom, save retry/reload, text-only diagnostics, and browser error monitoring.');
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
