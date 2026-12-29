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
    await page.waitForFunction(()=>document.querySelector('#menu_live_status')?.dataset.connectionState==='online');
    await page.evaluate(()=>window.updateZoomStatus());
    assert.equal(await page.locator('#menu_live_status use').getAttribute('href'),'#stream-icon-city',
      'Updating the connection label must preserve the reusable mode icon');
    assert.equal(await page.locator('#menu_live_status [data-mode-label]').textContent(),'ONLINE · CITY');
    assert.match(await page.locator('#menu_live_status').getAttribute('title'),/dashboard API responded recently/i);

    await page.evaluate(()=>window.setDashboardRequestsActive(false,{silent:true}));
    await page.waitForFunction(()=>document.querySelector('#menu_live_status')?.dataset.connectionState==='paused');
    assert.equal(await page.locator('#menu_live_status [data-mode-label]').textContent(),'PAUSED · CITY');
    assert.match(await page.locator('#menu_live_status').getAttribute('title'),/availability is unknown/i,
      'A deliberate request pause must not be reported as offline or online');
    await page.evaluate(()=>window.setDashboardRequestsActive(true,{silent:true}));
    await page.waitForFunction(()=>document.querySelector('#menu_live_status')?.dataset.connectionState==='online');

    await page.route('**/*',route=>{
      const path=new URL(route.request().url()).pathname;
      return ['/api/health','/get_values','/get_advanced','/api/arduino-output'].includes(path)
        ?route.abort():route.continue();
    });
    await page.evaluate(()=>fetchDashboardJson('/api/health'));
    await page.waitForFunction(()=>document.querySelector('#menu_live_status')?.dataset.connectionState==='offline');
    assert.equal(await page.locator('#menu_live_status [data-mode-label]').textContent(),'OFFLINE · CITY');
    await page.unroute('**/*');
    await page.waitForFunction(()=>document.querySelector('#menu_live_status')?.dataset.connectionState==='online',null,{timeout:10000});
    await page.evaluate(()=>{
      dashboardApiLastSuccessAt=Date.now()-9000;
      updateDashboardConnectionBadge();
    });
    await page.waitForFunction(()=>document.querySelector('#menu_live_status')?.dataset.connectionState==='stale');
    assert.equal(await page.locator('#menu_live_status [data-mode-label]').textContent(),'STALE · CITY',
      'A previously connected dashboard must become stale when responses stop arriving');
    await page.evaluate(()=>fetchDashboardJson('/api/health'));
    await page.waitForFunction(()=>document.querySelector('#menu_live_status')?.dataset.connectionState==='online');
    await page.evaluate(()=>{
      dashboardApiLastSuccessAt=0;
      dashboardApiLastAttemptAt=Date.now()-9000;
      updateDashboardConnectionBadge();
    });
    await page.waitForFunction(()=>document.querySelector('#menu_live_status')?.dataset.connectionState==='stale');
    assert.equal(await page.locator('#menu_live_status [data-mode-label]').textContent(),'STALE · CITY',
      'A pending first connection attempt must not remain CHECKING forever');
    await page.evaluate(()=>fetchDashboardJson('/api/health'));
    await page.waitForFunction(()=>document.querySelector('#menu_live_status')?.dataset.connectionState==='online');

    assert.ok(await page.locator('.stream-icon-defs symbol').count()>=20,
      'The dashboard should render the shared SVG sprite');
    assert.ok(await page.locator('.dock-title').count()>=6,
      'Settings dock panels should use the shared icon-and-label component');

    // Measure File > Settings fields before later toolbar smoke checks so
    // this sizing regression is never hidden by an unrelated toolbar assertion.
    await page.keyboard.press('Control+Backquote');
    await page.waitForFunction(()=>document.querySelector('#stream_settings_center')?.classList.contains('is-open'));
    await page.waitForFunction(()=>document.querySelector('#wb_detector')?.closest('label')?.parentElement?.classList.contains('settings-field-shell'));
    const settingsSizingPreflight=await page.evaluate(()=>{
      const detector=document.querySelector('#wb_detector');
      const detectorLabel=detector.closest('label');
      const detectorFieldShell=detectorLabel.parentElement;
      const detectorSelectShell=detector.closest('.stream-select-shell');
      const detectorTrigger=detectorSelectShell?.querySelector('.stream-select-trigger');
      const laneNumber=document.querySelector('#wb_lane_threshold');
      const numberShell=laneNumber.closest('label').parentElement;
      const check=document.querySelector('#wb_hough_morph');
      const checkLabel=check.closest('label');
      const checkShell=checkLabel.parentElement;
      const rect=node=>node.getBoundingClientRect();
      return {
        enhanced:detector.dataset.streamSelectEnhanced==='true',
        detectorShell:rect(detectorFieldShell).width,
        detectorField:rect(detectorLabel).width,
        dropdownShell:detectorSelectShell?rect(detectorSelectShell).width:0,
        dropdown:detectorTrigger?rect(detectorTrigger).width:0,
        nativeSelect:rect(detector).width,
        dropdownLabel:detectorTrigger?.querySelector('.stream-select-value')?.textContent.trim()||'',
        numberShell:rect(numberShell).width,
        number:rect(laneNumber).width,
        checkboxShell:rect(checkShell).width,
        checkboxRow:rect(checkLabel).width,
        checkbox:rect(check).width,
        grid:rect(detectorFieldShell.parentElement).width
      };
    });
    assert.equal(settingsSizingPreflight.enhanced,true,
      'File > Settings dropdown should use the shared Stream select trigger: '+JSON.stringify(settingsSizingPreflight));
    assert.ok(settingsSizingPreflight.detectorShell>=420&&settingsSizingPreflight.detectorShell<=431
      &&settingsSizingPreflight.detectorField>=420&&settingsSizingPreflight.detectorField<=431
      &&settingsSizingPreflight.dropdownShell>=420&&settingsSizingPreflight.dropdownShell<=431
      &&settingsSizingPreflight.dropdown>=420&&settingsSizingPreflight.dropdown<=431
      &&settingsSizingPreflight.nativeSelect<=2,
      'The visible dropdown shell/trigger must fill the 430px field while the native select stays hidden: '+JSON.stringify(settingsSizingPreflight));
    assert.ok(settingsSizingPreflight.numberShell>=420&&settingsSizingPreflight.numberShell<=431
      &&settingsSizingPreflight.number>=420&&settingsSizingPreflight.number<=431
      &&Math.abs(settingsSizingPreflight.dropdown-settingsSizingPreflight.number)<=1,
      'The numeric input and visible dropdown must have the same 430px width: '+JSON.stringify(settingsSizingPreflight));
    assert.ok(settingsSizingPreflight.checkboxShell>=420&&settingsSizingPreflight.checkboxShell<=431
      &&settingsSizingPreflight.checkboxRow>=420&&settingsSizingPreflight.checkboxRow<=431
      &&Math.abs(settingsSizingPreflight.checkboxRow-settingsSizingPreflight.number)<=1
      &&settingsSizingPreflight.checkbox>=16&&settingsSizingPreflight.checkbox<=18,
      'The checkbox container must match the field width while its square stays compact: '+JSON.stringify(settingsSizingPreflight));
    assert.equal(settingsSizingPreflight.dropdownLabel,'Classical lane detector · Hough',
      'The dropdown should show its complete selected option once the trigger has a usable width');

    await page.setViewportSize({width:390,height:844});
    const mobileSettingsSizing=await page.evaluate(()=>{
      const detector=document.querySelector('#wb_detector');
      const trigger=detector.closest('.stream-select-shell')?.querySelector('.stream-select-trigger');
      const number=document.querySelector('#wb_lane_threshold');
      const check=document.querySelector('#wb_hough_morph').closest('label');
      const rect=node=>node.getBoundingClientRect().width;
      return {
        dropdown:trigger?rect(trigger):0,
        number:rect(number),
        checkbox:rect(check),
        viewport:innerWidth
      };
    });
    assert.ok(mobileSettingsSizing.dropdown>0&&mobileSettingsSizing.dropdown<430
      &&Math.abs(mobileSettingsSizing.dropdown-mobileSettingsSizing.number)<=1
      &&Math.abs(mobileSettingsSizing.checkbox-mobileSettingsSizing.number)<=1
      &&mobileSettingsSizing.dropdown<=mobileSettingsSizing.viewport,
      'On phones, dropdown, numeric and checkbox fields should shrink together without overflow: '+JSON.stringify(mobileSettingsSizing));
    await page.setViewportSize({width:1365,height:900});
    await page.keyboard.press('Escape');
    await page.waitForFunction(()=>!document.querySelector('#stream_settings_center')?.classList.contains('is-open'));

    // Exercise the toolbar against the actual workspace card width.
    // Keep the viewport wide while changing only the card's available track:
    // this catches accidental viewport-based breakpoints.
    const responsiveToolbar=page.locator('.editor-controls');
    const card=page.locator('.container > .card');
    const toolbarMenu=page.locator('#editor_toolbar_overflow');
    const toolbarTrigger=page.locator('#editor_toolbar_trigger');
    await page.setViewportSize({width:1365,height:900});

    await card.evaluate(node=>node.style.setProperty('width','1100px','important'));
    await page.waitForFunction(()=>{
      const toolbar=document.querySelector('.editor-controls');
      return toolbar&&toolbar.dataset.toolbarWidth===String(Math.round(toolbar.getBoundingClientRect().width));
    });
    const roomyTrack=await card.evaluate(node=>{
      const style=getComputedStyle(node);
      const contentWidth=node.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
      const toolbar=document.querySelector('.editor-controls');
      return {
        contentWidth,
        toolbarWidth:toolbar.clientWidth,
        toolbarScrollWidth:toolbar.scrollWidth,
        toolbarHeight:toolbar.getBoundingClientRect().height,
        flexWrap:getComputedStyle(toolbar).flexWrap,
        triggerDisplay:getComputedStyle(document.querySelector('#editor_toolbar_trigger')).display,
        motionTextDisplay:getComputedStyle(document.querySelector('#ext_safety_state')).display,
        motionTooltipDisplay:getComputedStyle(document.querySelector('#ext_safety_tooltip')).display,
        panelButtonWidth:document.querySelector('#toggle_dock_btn').getBoundingClientRect().width,
        toolbarRect:toolbar.getBoundingClientRect().toJSON(),
        safetyRect:document.querySelector('.editor-safety-controls').getBoundingClientRect().toJSON(),
        panelRect:document.querySelector('#toggle_dock_btn').getBoundingClientRect().toJSON(),
        statusRect:document.querySelector('#ext_safety_status_group').getBoundingClientRect().toJSON(),
        statusReadoutRect:document.querySelector('#ext_safety_state').getBoundingClientRect().toJSON()
      };
    });
    assert.ok(roomyTrack.contentWidth>1000,'The roomy test track must have ample space for every primary control: '+JSON.stringify(roomyTrack));
    assert.equal(roomyTrack.triggerDisplay,'none',
      'A wide workspace card must keep the full toolbar even when responsive viewport rules would normally match');
    assert.equal(roomyTrack.flexWrap,'nowrap','The full toolbar should remain a single row');
    assert.ok(roomyTrack.toolbarHeight<=42,'A roomy workspace must not grow vertically: '+JSON.stringify(roomyTrack));
    assert.ok(roomyTrack.toolbarScrollWidth<=roomyTrack.toolbarWidth+1,
      'Controls should fit the available workspace width before More appears: '+JSON.stringify(roomyTrack));
    assert.notEqual(roomyTrack.motionTextDisplay,'none',
      'Robot Motion text must remain visible whenever the workspace has room');
    assert.notEqual(roomyTrack.motionTooltipDisplay,'none',
      'Robot Motion tooltip text must not be hidden by viewport CSS');
    assert.ok(roomyTrack.panelButtonWidth>=76,
      'Hide Panels must retain a real button target when the toolbar has room: '+JSON.stringify(roomyTrack));

    await card.evaluate(node=>node.style.setProperty('width','500px','important'));
    await page.waitForFunction(()=>document.querySelector('.editor-controls')?.dataset.toolbarLayout==='overflow');
    assert.equal(await toolbarMenu.evaluate(node=>node.open),false,
      'Entering overflow after a resize must not automatically open the More menu');
    const compactTrack=await card.evaluate(node=>{
      const style=getComputedStyle(node);
      const contentWidth=node.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
      const toolbar=document.querySelector('.editor-controls');
      return {
        contentWidth,
        toolbarWidth:toolbar.clientWidth,
        toolbarScrollWidth:toolbar.scrollWidth,
        toolbarHeight:toolbar.getBoundingClientRect().height,
        flexWrap:getComputedStyle(toolbar).flexWrap,
        triggerDisplay:getComputedStyle(document.querySelector('#editor_toolbar_trigger')).display,
        statusDisplay:getComputedStyle(document.querySelector('#ext_safety_status_group')).display,
        stopDisplay:getComputedStyle(document.querySelector('#ext_software_stop')).display,
        resumeDisplay:getComputedStyle(document.querySelector('#ext_software_resume')).display,
        motionTextDisplay:getComputedStyle(document.querySelector('#ext_safety_state')).display,
        motionTooltipDisplay:getComputedStyle(document.querySelector('#ext_safety_tooltip')).display,
        panelButtonWidth:document.querySelector('#toggle_dock_btn').getBoundingClientRect().width,
        toolbarRect:toolbar.getBoundingClientRect().toJSON(),
        safetyRect:document.querySelector('.editor-safety-controls').getBoundingClientRect().toJSON(),
        panelRect:document.querySelector('#toggle_dock_btn').getBoundingClientRect().toJSON(),
        statusRect:document.querySelector('#ext_safety_status_group').getBoundingClientRect().toJSON(),
        statusReadoutRect:document.querySelector('#ext_safety_state').getBoundingClientRect().toJSON()
      };
    });
    assert.ok(compactTrack.contentWidth<=520,'The compact test card must cross the measured toolbar-width breakpoint: '+JSON.stringify(compactTrack));
    assert.notEqual(compactTrack.triggerDisplay,'none',
      'More should appear only after the measured toolbar box becomes narrow');
    assert.equal(compactTrack.flexWrap,'nowrap','The compact toolbar must remain a single row');
    assert.ok(compactTrack.toolbarHeight<=44,'Compact toolbar height must remain natural: '+JSON.stringify(compactTrack));
    assert.ok(compactTrack.toolbarScrollWidth<=compactTrack.toolbarWidth+1,
      'The compact toolbar must not overflow horizontally: '+JSON.stringify(compactTrack));
    assert.notEqual(compactTrack.statusDisplay,'none','Robot Motion status must remain visible');
    assert.notEqual(compactTrack.stopDisplay,'none','STOP must remain visible');
    assert.notEqual(compactTrack.resumeDisplay,'none','RESUME must remain visible');
    assert.notEqual(compactTrack.motionTextDisplay,'none','Motion text must remain visible in overflow mode');
    assert.notEqual(compactTrack.motionTooltipDisplay,'none','Motion status tooltip must not be hidden in overflow mode');
    assert.ok(compactTrack.panelButtonWidth>=64,
      'Panel must retain a full labelled target in overflow mode: '+JSON.stringify(compactTrack));
    assert.ok(compactTrack.statusRect.width>=112&&compactTrack.statusReadoutRect.width>=96,
      'Robot Motion must use available toolbar width instead of a fixed narrow tooltip cap: '+JSON.stringify(compactTrack));
    assert.ok(Math.abs((compactTrack.safetyRect.left+compactTrack.safetyRect.width/2)
      -(compactTrack.toolbarRect.left+compactTrack.toolbarRect.width/2))<=2,
      'STOP and RESUME must be centred in the toolbar: '+JSON.stringify(compactTrack));
    assert.ok(compactTrack.panelRect.right<=compactTrack.toolbarRect.right+1
      &&compactTrack.panelRect.left>compactTrack.safetyRect.right,
      'Panel must stay on the right, separate from the centred STOP/RESUME pair: '+JSON.stringify(compactTrack));

    await page.evaluate(()=>{document.querySelector('#editor_toolbar_overflow').open=true;});
    await page.waitForFunction(()=>document.querySelector('#editor_toolbar_overflow')?.open===true);
    const popoverGeometry=await page.locator('#editor_toolbar_popover').evaluate(node=>{
      const rect=node.getBoundingClientRect();
      const trigger=document.querySelector('#editor_toolbar_trigger').getBoundingClientRect();
      const controls=document.querySelector('.editor-controls').getBoundingClientRect();
      const style=getComputedStyle(node);
      return {
        left:rect.left,top:rect.top,right:rect.right,bottom:rect.bottom,
        width:rect.width,height:rect.height,viewportWidth:innerWidth,
        triggerLeft:trigger.left,triggerBottom:trigger.bottom,
        toolbarBottom:controls.bottom,
        position:style.position,
        background:style.backgroundImage,
        radius:style.borderTopLeftRadius,
        display:style.display
      };
    });
    assert.equal(popoverGeometry.position,'fixed','More should escape the clipped camera card');
    assert.ok(popoverGeometry.width<=361&&popoverGeometry.width<popoverGeometry.viewportWidth-24,
      'More should be a compact content-sized popup rather than a full-width sheet: '+JSON.stringify(popoverGeometry));
    assert.ok(popoverGeometry.left>=0&&popoverGeometry.right<=popoverGeometry.viewportWidth,
      'More must stay inside the viewport: '+JSON.stringify(popoverGeometry));
    assert.ok(popoverGeometry.top>=popoverGeometry.toolbarBottom-2,
      'More should open below the toolbar, not over it: '+JSON.stringify(popoverGeometry));
    assert.equal(popoverGeometry.radius,'11px','More should use the compact rounded menu surface');
    assert.equal(popoverGeometry.display,'grid','More should show its grouped tools when opened');
    for(const selector of ['#variable_select','#clear_selection','#center_reset','#refresh_vals','#show_rects','#roi_settings_open']){
      assert.ok(await page.locator(selector).isVisible(),
        'More must retain every editor option, including '+selector);
    }
    const menuGroups=await page.locator('#editor_toolbar_popover .editor-controls-left > .editor-control-group').count();
    assert.equal(menuGroups,3,'More must show Selection, View and Appearance groups');
    const menuStructure=await page.locator('#editor_toolbar_popover .editor-controls-left').evaluate(node=>{
      const style=getComputedStyle(node);
      const view=getComputedStyle(node.querySelector('.editor-view-group'));
      const appearance=getComputedStyle(node.querySelector('.editor-settings-group'));
      return {
        direction:style.flexDirection,
        viewColumns:view.gridTemplateColumns.split(' ').length,
        appearanceColumns:appearance.gridTemplateColumns.split(' ').length,
        groupCount:node.querySelectorAll(':scope > .editor-control-group').length
      };
    });
    assert.equal(menuStructure.direction,'column',
      'Editor Tools groups must stack vertically in one column');
    assert.equal(menuStructure.viewColumns,2,
      'Related View actions must stay together in one horizontal row');
    assert.equal(menuStructure.appearanceColumns,2,
      'ROI Overlays and Settings must stay together in one horizontal row');

    await page.evaluate(()=>{
      document.querySelector('#editor_toolbar_overflow').open=false;
      document.querySelector('.container > .card').style.removeProperty('width');
      document.querySelector('.container').style.setProperty('--right-pane-width','315px');
    });
    await page.setViewportSize({width:1365,height:900});
    await page.waitForFunction(()=>getComputedStyle(document.querySelector('#editor_toolbar_trigger')).display==='none');
    await page.evaluate(()=>{document.querySelector('#editor_toolbar_overflow').open=true;});
    assert.ok(await toolbarMenu.evaluate(node=>node.open),
      'Desktop should keep the full editor toolbar expanded');
    assert.equal(await toolbarTrigger.isVisible(),false,
      'The overflow trigger should stay hidden on wide screens');

    // Real mobile/tablet viewports still use the card's content width as the
    // decision input; the viewport breakpoint itself must not open More.
    for(const viewportWidth of [720,390]){
      await page.setViewportSize({width:viewportWidth,height:844});
      await page.evaluate(()=>document.querySelector('.container').style.setProperty('--right-pane-width','315px'));
      await page.waitForFunction(()=>{
        const toolbar=document.querySelector('.editor-controls');
        return toolbar&&toolbar.dataset.toolbarWidth===String(Math.round(toolbar.getBoundingClientRect().width));
      });
      const mobileTrack=await page.locator('.container > .card').evaluate(card=>{
        const style=getComputedStyle(card);
        const contentWidth=card.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
        const controls=document.querySelector('.editor-controls');
        return {
          contentWidth,
          toolbarWidth:controls.clientWidth,
          layout:controls.dataset.toolbarLayout,
          toolbarScrollWidth:controls.scrollWidth,
          toolbarHeight:controls.getBoundingClientRect().height,
          flexWrap:getComputedStyle(controls).flexWrap,
          more:getComputedStyle(document.querySelector('#editor_toolbar_trigger')).display,
          stop:getComputedStyle(document.querySelector('#ext_software_stop')).display,
          resume:getComputedStyle(document.querySelector('#ext_software_resume')).display,
          status:getComputedStyle(document.querySelector('#ext_safety_status_group')).display
        };
      });
      const shouldShowMore=mobileTrack.layout==='overflow';
      assert.equal(mobileTrack.more!=='none',shouldShowMore,
        'More visibility must follow actual toolbar fit, not a viewport breakpoint at '+viewportWidth+'px: '+JSON.stringify(mobileTrack));
      assert.equal(mobileTrack.flexWrap,'nowrap',
        'Phone/tablet toolbar must remain a single row at '+viewportWidth+'px');
      assert.ok(mobileTrack.toolbarScrollWidth<=mobileTrack.toolbarWidth+1,
        'Phone/tablet toolbar must fit its own available box at '+viewportWidth+'px: '+JSON.stringify(mobileTrack));
      assert.notEqual(mobileTrack.stop,'none','STOP must remain visible at '+viewportWidth+'px');
      assert.notEqual(mobileTrack.resume,'none','RESUME must remain visible at '+viewportWidth+'px');
      assert.notEqual(mobileTrack.status,'none','Robot Motion status must remain visible at '+viewportWidth+'px');
    }
    await page.setViewportSize({width:1365,height:900});
    await page.evaluate(()=>document.querySelector('.container').style.setProperty('--right-pane-width','315px'));
    assert.equal(await toolbarTrigger.locator('use').getAttribute('href'),'#stream-icon-menu',
      'The compact toolbar should use the local three-dot SVG icon');
    await page.waitForFunction(()=>document.querySelector('#stream_global_tooltip'));
    const safetyTooltip=page.locator('#ext_safety_tooltip');
    assert.equal(await safetyTooltip.getAttribute('title'),null,
      'Robot motion status should use the shared custom tooltip instead of the native browser title');
    assert.equal(await safetyTooltip.getAttribute('data-stream-tooltip'),await safetyTooltip.getAttribute('data-full-status'),
      'The shared tooltip should track the complete robot motion status');

    await safetyTooltip.focus();
    await page.waitForFunction(()=>{
      const popup=document.querySelector('#stream_global_tooltip');
      const status=document.querySelector('#ext_safety_tooltip');
      return popup&&!popup.hidden&&popup.classList.contains('is-visible')
        &&popup.querySelector('.stream-tooltip-text')?.textContent===status?.dataset.streamTooltip;
    });
    assert.equal(await page.locator('#ext_safety_status_popup').count(),0,
      'The retired Robot Motion-only popup must not be created');
    assert.equal(await page.locator('.safety-status-portal').count(),0,
      'Only the shared global tooltip may render a Robot Motion status popup');
    assert.equal(await page.locator('.stream-global-tooltip.is-visible').count(),1,
      'Robot Motion Status should show exactly one shared tooltip');
    const tooltipVisual=await page.locator('#stream_global_tooltip').evaluate(node=>{
      const style=getComputedStyle(node);
      return {role:node.getAttribute('role'),radius:style.borderTopLeftRadius,
        background:style.backgroundImage,zIndex:style.zIndex};
    });
    assert.equal(tooltipVisual.role,'tooltip');
    assert.equal(tooltipVisual.radius,'11px');
    assert.ok(tooltipVisual.background.includes('linear-gradient'),
      'The global tooltip should use the shared layered navy surface');
    assert.equal(tooltipVisual.zIndex,'2147483000',
      'The tooltip portal must render above drawers and clipped workspace panels');

    const stopButton=page.locator('#ext_software_stop');
    assert.equal(await stopButton.getAttribute('title'),null,
      'Buttons with native title text should be migrated to the shared tooltip');
    assert.equal(await stopButton.getAttribute('data-stream-tooltip'),
      'Request software STOP through RUN_LVL. Not a hardware emergency stop.');
    await page.evaluate(()=>{
      window.__streamTooltipHoverStartedAt=null;
      document.addEventListener('pointerover',event=>{
        if(event.target.closest&&event.target.closest('#ext_software_stop')){
          window.__streamTooltipHoverStartedAt=performance.now();
        }
      },true);
    });
    await stopButton.hover();
    await delay(450);
    assert.equal(await page.locator('#stream_global_tooltip').evaluate(node=>node.hidden),true,
      'A pointer hover must wait before showing the shared tooltip');
    await page.waitForFunction(()=>document.querySelector('#stream_global_tooltip')
      &&!document.querySelector('#stream_global_tooltip').hidden
      &&document.querySelector('#stream_global_tooltip').classList.contains('is-visible'));
    const measuredTooltipDelay=await page.evaluate(()=>performance.now()-window.__streamTooltipHoverStartedAt);
    assert.ok(measuredTooltipDelay>=1400&&measuredTooltipDelay<3500,
      'Shared pointer tooltips should use a 1.5-second delay: '+measuredTooltipDelay+'ms');
    assert.equal(await page.locator('#stream_global_tooltip .stream-tooltip-text').textContent(),
      'Request software STOP through RUN_LVL. Not a hardware emergency stop.');

    const selectTool=page.locator('.left-toolbar .tool-button[data-tool="select"]');
    await selectTool.hover();
    await page.waitForFunction(()=>document.querySelector('#stream_global_tooltip')
      ?.textContent.includes('Select / Edit ROI'));
    assert.equal(await page.locator('#stream_global_tooltip .stream-tooltip-text').textContent(),
      'Select / Edit ROI · V',
      'Legacy toolbar tool-tip labels should be routed through the same shared popup');

    // Regression: leaving before the delayed hover opens must cancel the show.
    // The test trigger lives in the real settings rail, while a body transform
    // recreates the fixed-position containing-block edge case.
    await page.evaluate(()=>{
      const panel=document.querySelector('.right-panel');
      const trigger=document.createElement('button');
      trigger.id='test_side_panel_tooltip';
      trigger.type='button';
      trigger.textContent='Side panel action';
      trigger.dataset.streamTooltip='Side Settings tooltip alignment and dismissal regression test.';
      trigger.style.cssText='display:block;margin:10px;padding:7px 10px;min-height:32px;';
      panel.prepend(trigger);
      document.body.style.transform='translateZ(0)';
    });
    const sidePanelTrigger=page.locator('#test_side_panel_tooltip');
    await sidePanelTrigger.hover();
    await page.mouse.move(6,6);
    await delay(320);
    assert.equal(await page.locator('#stream_global_tooltip').evaluate(node=>node.hidden),true,
      'A tooltip must not appear after the pointer has already left before the show delay');

    await sidePanelTrigger.hover();
    await page.waitForFunction(()=>{
      const popup=document.querySelector('#stream_global_tooltip');
      return popup&&!popup.hidden&&popup.classList.contains('is-visible')
        &&popup.querySelector('.stream-tooltip-text')?.textContent.includes('Side Settings tooltip');
    });
    await delay(180);
    const sideTooltipGeometry=await page.evaluate(()=>{
      const target=document.getElementById('test_side_panel_tooltip').getBoundingClientRect();
      const popup=document.getElementById('stream_global_tooltip').getBoundingClientRect();
      const node=document.getElementById('stream_global_tooltip');
      return {
        parentIsDocumentElement:node.parentElement===document.documentElement,
        left:popup.left,right:popup.right,top:popup.top,bottom:popup.bottom,
        targetLeft:target.left,targetRight:target.right,targetTop:target.top,targetBottom:target.bottom,
        targetCenterX:target.left+target.width/2,
        width:window.innerWidth,height:window.innerHeight,
        placement:node.dataset.placement
      };
    });
    assert.equal(sideTooltipGeometry.parentIsDocumentElement,true,
      'The global tooltip must be portaled outside body-level transformed/positioned content');
    assert.ok(sideTooltipGeometry.left>=8&&sideTooltipGeometry.right<=sideTooltipGeometry.width-8,
      'A tooltip in Side Settings must stay inside the horizontal viewport: '+JSON.stringify(sideTooltipGeometry));
    assert.ok(sideTooltipGeometry.targetCenterX>=sideTooltipGeometry.left-1
      &&sideTooltipGeometry.targetCenterX<=sideTooltipGeometry.right+1,
      'The tooltip arrow anchor should remain over its side-panel trigger: '+JSON.stringify(sideTooltipGeometry));
    const sideTooltipGap=sideTooltipGeometry.placement==='top'
      ? sideTooltipGeometry.targetTop-sideTooltipGeometry.bottom
      : sideTooltipGeometry.top-sideTooltipGeometry.targetBottom;
    assert.ok(sideTooltipGap>=-3&&sideTooltipGap<=18,
      'The tooltip must stay adjacent to its Side Settings trigger: '+JSON.stringify(sideTooltipGeometry));

    // Clicking may focus a button, but pointer-originated focus must not pin
    // its hover tooltip after the mouse leaves.
    await sidePanelTrigger.click();
    await page.waitForFunction(()=>!document.querySelector('#stream_global_tooltip').hidden);
    await page.mouse.move(6,6);
    await page.waitForFunction(()=>document.querySelector('#stream_global_tooltip').hidden,
      {timeout:1200});
    await page.evaluate(()=>{document.body.style.transform='';});

    // Splitter tooltips must remain attached to their moving handles during pointer capture.
    const sideResizeHandle=page.locator('#panel_resize_handle');
    const sideResizeBox=await sideResizeHandle.boundingBox();
    assert.ok(sideResizeBox,'Desktop Side Settings resize handle should be visible');
    await page.mouse.move(sideResizeBox.x+sideResizeBox.width/2,sideResizeBox.y+sideResizeBox.height/2);
    await page.waitForFunction(()=>{
      const popup=document.querySelector('#stream_global_tooltip');
      return popup&&!popup.hidden&&popup.querySelector('.stream-tooltip-text')?.textContent.toLowerCase().includes('resize the settings panel');
    });
    const sideResizeStart=await page.evaluate(()=>{
      const handle=document.querySelector('#panel_resize_handle');
      const rect=handle.getBoundingClientRect();
      return {x:rect.left+rect.width/2,y:rect.top+rect.height/2};
    });
    await page.mouse.down();
    await page.mouse.move(sideResizeStart.x-72,sideResizeStart.y,{steps:10});
    await page.waitForFunction(()=>{
      const handle=document.querySelector('#panel_resize_handle');
      const popup=document.querySelector('#stream_global_tooltip');
      if(!handle||!popup||popup.hidden||!popup.classList.contains('is-visible'))return false;
      const rect=handle.getBoundingClientRect(),tip=popup.getBoundingClientRect();
      const arrow=parseFloat(popup.style.getPropertyValue('--stream-tooltip-arrow-x'))||0;
      return Math.abs((tip.left+arrow)-(rect.left+rect.width/2))<4;
    });
    const sideResizeFollow=await page.evaluate(()=>{
      const handle=document.querySelector('#panel_resize_handle');
      const popup=document.querySelector('#stream_global_tooltip');
      const rect=handle.getBoundingClientRect(),tip=popup.getBoundingClientRect();
      const arrow=parseFloat(popup.style.getPropertyValue('--stream-tooltip-arrow-x'))||0;
      return {anchorX:rect.left+rect.width/2,tooltipAnchorX:tip.left+arrow,visible:!popup.hidden};
    });
    assert.ok(Math.abs(sideResizeFollow.anchorX-sideResizeStart.x)>20,
      'The Side Settings splitter should actually move during the drag: '+JSON.stringify(sideResizeFollow));
    assert.ok(sideResizeFollow.visible&&Math.abs(sideResizeFollow.anchorX-sideResizeFollow.tooltipAnchorX)<4,
      'Side Settings tooltip must follow the resized vertical splitter: '+JSON.stringify(sideResizeFollow));
    await page.mouse.up();

    const consoleResizeHandle=page.locator('#console_resize_handle');
    const consoleResizeBox=await consoleResizeHandle.boundingBox();
    assert.ok(consoleResizeBox,'Event Console resize handle should be visible');
    await page.mouse.move(consoleResizeBox.x+consoleResizeBox.width/2,consoleResizeBox.y+consoleResizeBox.height/2);
    await page.waitForFunction(()=>{
      const popup=document.querySelector('#stream_global_tooltip');
      return popup&&!popup.hidden&&popup.querySelector('.stream-tooltip-text')?.textContent.includes('Drag upward to open');
    });
    const consoleResizeStart=await page.evaluate(()=>{
      const handle=document.querySelector('#console_resize_handle');
      const rect=handle.getBoundingClientRect();
      return {x:rect.left+rect.width/2,y:rect.top+rect.height/2};
    });
    await page.mouse.down();
    await page.mouse.move(consoleResizeStart.x,consoleResizeStart.y-64,{steps:10});
    await page.waitForFunction(()=>{
      const handle=document.querySelector('#console_resize_handle');
      const popup=document.querySelector('#stream_global_tooltip');
      if(!handle||!popup||popup.hidden||!popup.classList.contains('is-visible'))return false;
      const anchor=handle.getBoundingClientRect(),tip=popup.getBoundingClientRect();
      const gap=popup.dataset.placement==='top'?anchor.top-tip.bottom:tip.top-anchor.bottom;
      return gap>=-3&&gap<=18;
    });
    const consoleResizeFollow=await page.evaluate(()=>{
      const handle=document.querySelector('#console_resize_handle');
      const popup=document.querySelector('#stream_global_tooltip');
      const anchor=handle.getBoundingClientRect(),tip=popup.getBoundingClientRect();
      const gap=popup.dataset.placement==='top'?anchor.top-tip.bottom:tip.top-anchor.bottom;
      return {anchorY:anchor.top+anchor.height/2,tooltipGap:gap,visible:!popup.hidden};
    });
    assert.ok(Math.abs(consoleResizeFollow.anchorY-consoleResizeStart.y)>20,
      'The Event Console splitter should actually move during the drag: '+JSON.stringify(consoleResizeFollow));
    assert.ok(consoleResizeFollow.visible&&consoleResizeFollow.tooltipGap>=-3&&consoleResizeFollow.tooltipGap<=18,
      'Event Console tooltip must stay beside the moving horizontal splitter: '+JSON.stringify(consoleResizeFollow));
    await page.mouse.up();

    await page.evaluate(()=>{
      document.getElementById('ext_software_stop').setAttribute('title','Dynamic tooltip update test');
    });
    await page.waitForFunction(()=>{
      const button=document.getElementById('ext_software_stop');
      return button.getAttribute('title')===null
        &&button.dataset.streamTooltip==='Dynamic tooltip update test';
    });

    // Settings keeps its page/category/dialog route, but never persists scroll position.
    await page.keyboard.press('Control+Backquote');
    await page.waitForFunction(()=>document.querySelector('#stream_settings_center')?.classList.contains('is-open'));
    await page.waitForFunction(()=>new URLSearchParams(location.search).get('page')==='settings');
    const settingsHeader=page.locator('#stream_settings_center .settings-center-header');
    assert.ok(await settingsHeader.evaluate(node=>node.getBoundingClientRect().height<=60),
      'Settings toolbar should remain a compact single row');
    const laneDetectorLayout=await page.evaluate(()=>{
      const nativeSelect=document.querySelector('#wb_detector');
      const field=nativeSelect?.closest('.robot-settings-field');
      const fieldShell=field?.parentElement;
      const selectShell=nativeSelect?.closest('.stream-select-shell');
      const trigger=selectShell?.querySelector('.stream-select-trigger');
      const numericInput=document.querySelector('#wb_lane_threshold');
      const checkInput=document.querySelector('#wb_hough_morph');
      const checkLabel=checkInput?.closest('label');
      const rect=node=>node?node.getBoundingClientRect():{width:0,height:0};
      return {
        enhanced:nativeSelect?.dataset.streamSelectEnhanced==='true',
        gridColumnStart:fieldShell?getComputedStyle(fieldShell).gridColumnStart:'',
        gridColumnEnd:fieldShell?getComputedStyle(fieldShell).gridColumnEnd:'',
        shellWidth:rect(fieldShell).width,
        gridWidth:rect(fieldShell?.parentElement).width,
        fieldWidth:rect(field).width,
        selectShellWidth:rect(selectShell).width,
        triggerWidth:rect(trigger).width,
        triggerHeight:rect(trigger).height,
        nativeSelectWidth:rect(nativeSelect).width,
        numericWidth:rect(numericInput).width,
        numericHeight:rect(numericInput).height,
        checkboxRowWidth:rect(checkLabel).width,
        checkboxWidth:rect(checkInput).width,
        checkboxHeight:rect(checkInput).height
      };
    });
    assert.equal(laneDetectorLayout.enhanced,true,
      'Settings select should be represented by the generated Stream trigger: '+JSON.stringify(laneDetectorLayout));
    assert.ok(laneDetectorLayout.shellWidth>=420&&laneDetectorLayout.shellWidth<=431
      &&laneDetectorLayout.fieldWidth>=laneDetectorLayout.shellWidth-1,
      'The dropdown wrapper itself must be capped to the same 430px field width: '+JSON.stringify(laneDetectorLayout));
    assert.ok(laneDetectorLayout.selectShellWidth>=420&&laneDetectorLayout.selectShellWidth<=431
      &&laneDetectorLayout.triggerWidth>=420&&laneDetectorLayout.triggerWidth<=431
      &&laneDetectorLayout.triggerHeight>=43&&laneDetectorLayout.triggerHeight<=45
      &&laneDetectorLayout.nativeSelectWidth<=2,
      'The visible dropdown trigger must use the shared 430px field width while the source select stays hidden: '+JSON.stringify(laneDetectorLayout));
    assert.ok(laneDetectorLayout.numericWidth>=420&&laneDetectorLayout.numericWidth<=431
      &&laneDetectorLayout.numericHeight>=37&&laneDetectorLayout.numericHeight<=39,
      'Numeric tuning fields should use the shared 430px control width: '+JSON.stringify(laneDetectorLayout));
    assert.ok(laneDetectorLayout.checkboxRowWidth>=420&&laneDetectorLayout.checkboxRowWidth<=431
      &&laneDetectorLayout.checkboxWidth>=16&&laneDetectorLayout.checkboxWidth<=18
      &&laneDetectorLayout.checkboxHeight>=16&&laneDetectorLayout.checkboxHeight<=18,
      'Checkbox rows should share the field width while their actual checkbox remains a compact square: '+JSON.stringify(laneDetectorLayout));
    // Change the card track while keeping the viewport fixed. The measured
    // toolbar should move into More only when its own controls no longer fit.
    await card.evaluate(node=>node.style.setProperty('width','500px','important'));
    await page.waitForFunction(()=>document.querySelector('.editor-controls')?.dataset.toolbarLayout==='overflow');
    const narrowTrack=await page.evaluate(()=>{
      const node=document.querySelector('.container > .card');
      const style=getComputedStyle(node);
      const controls=document.querySelector('.editor-controls');
      return {
        width:node.getBoundingClientRect().width,
        contentWidth:node.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight),
        layout:controls.dataset.toolbarLayout,
        flexWrap:getComputedStyle(controls).flexWrap,
        toolbarHeight:controls.getBoundingClientRect().height,
        statusDisplay:getComputedStyle(document.querySelector('#ext_safety_status_group')).display,
        statusParent:document.querySelector('#ext_safety_status_group').parentElement.id,
        motionText:getComputedStyle(document.querySelector('#ext_safety_state')).display,
        overflowTrigger:getComputedStyle(document.querySelector('#editor_toolbar_trigger')).display,
        stopVisible:getComputedStyle(document.querySelector('#ext_software_stop')).display!=='none',
        resumeVisible:getComputedStyle(document.querySelector('#ext_software_resume')).display!=='none',
        panelButtonWidth:document.querySelector('#toggle_dock_btn').getBoundingClientRect().width
      };
    });
    await card.evaluate(node=>node.style.setProperty('width','1000px','important'));
    await page.waitForFunction(()=>{
      const toolbar=document.querySelector('.editor-controls');
      return toolbar&&toolbar.dataset.toolbarLayout!=='overflow'
        &&toolbar.dataset.toolbarWidth===String(Math.round(toolbar.getBoundingClientRect().width));
    });
    const wideTrack=await page.evaluate(()=>{
      const node=document.querySelector('.container > .card');
      const style=getComputedStyle(node);
      const controls=document.querySelector('.editor-controls');
      return {
        width:node.getBoundingClientRect().width,
        contentWidth:node.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight),
        layout:controls.dataset.toolbarLayout,
        flexWrap:getComputedStyle(controls).flexWrap,
        toolbarHeight:controls.getBoundingClientRect().height,
        overflowTrigger:getComputedStyle(document.querySelector('#editor_toolbar_trigger')).display,
        statusMaxWidth:getComputedStyle(document.querySelector('#ext_safety_tooltip')).maxWidth
      };
    });
    await card.evaluate(node=>node.style.removeProperty('width'));
    await page.evaluate(()=>window.dispatchEvent(new Event('resize')));

    const container=page.locator('.container');
    await container.evaluate(node=>node.style.setProperty('--right-pane-width','560px'));
    const wideGrid=page.locator('#prop_roi_fields');
    const wideColumns=await wideGrid.evaluate(node=>getComputedStyle(node).gridTemplateColumns.split(' ').length);
    await container.evaluate(node=>node.style.setProperty('--right-pane-width','250px'));
    const narrowColumns=await wideGrid.evaluate(node=>getComputedStyle(node).gridTemplateColumns.split(' ').length);
    await container.evaluate(node=>node.style.setProperty('--right-pane-width','315px'));

    assert.ok(narrowTrack.contentWidth<=520,
      'The test must constrain the actual workspace card, not the viewport');
    assert.equal(narrowTrack.layout,'overflow',
      'The real control widths should force More only after full, tight and compact layouts fail');
    assert.equal(narrowTrack.flexWrap,'nowrap',
      'The editor toolbar must stay on exactly one row');
    assert.ok(narrowTrack.toolbarHeight<=44,
      'The editor toolbar must never grow into a second row');
    assert.notEqual(narrowTrack.statusDisplay,'none',
      'Robot Motion must remain visible in the main toolbar');
    assert.notEqual(narrowTrack.motionText,'none',
      'Robot Motion text must stay visible and truncate inside its status slot');
    assert.equal(narrowTrack.statusParent,'',
      'Robot Motion must be outside the secondary-tools overflow menu');
    assert.notEqual(narrowTrack.overflowTrigger,'none',
      'More must remain visible whenever the measured toolbar enters overflow');
    assert.equal(narrowTrack.stopVisible,true,
      'STOP must remain visible in the toolbar');
    assert.equal(narrowTrack.resumeVisible,true,
      'RESUME must remain visible in the toolbar');
    assert.ok(narrowTrack.panelButtonWidth>=44,
      'Hide Panels must retain a real touch target in overflow mode');
    assert.ok(wideTrack.contentWidth>960,
      'The wide test case must restore enough real workspace width');
    assert.notEqual(wideTrack.layout,'overflow',
      'The full toolbar should return when the workspace card has room');
    assert.equal(wideTrack.overflowTrigger,'none',
      'The More button must hide again when the measured toolbar fits');
    assert.ok(wideTrack.width>narrowTrack.width,
      'Restoring the workspace track should return the full toolbar width');
    assert.ok(wideTrack.statusMaxWidth.includes('160px'),
      'A wide workspace should restore a readable Motion status width');
    assert.equal(wideColumns,4,
      'An expanded Side Settings panel should use four coordinate columns');
    assert.equal(narrowColumns,1,
      'A minimum-width Side Settings panel should stack coordinate fields');


    assert.equal(await page.locator('#stream_settings_home').isVisible(),true,
      'Settings should use a Home action instead of Done/Close');
    await page.locator('#stream_settings_search_toggle').click();
    assert.equal(await page.locator('#stream_settings_search_panel').isVisible(),true,
      'The magnifier button should open the search popover');
    await page.locator('#stream_settings_search').fill('ctrl k');
    assert.equal(await page.locator('#stream_settings_search_results .settings-search-result').count(),0,
      'Ctrl K is a key hint, not a searchable robot setting');
    assert.equal(await page.locator('#stream_settings_search_results .settings-search-empty').count(),1,
      'Unmatched shortcut text should produce the normal empty search state');
    await page.locator('#stream_settings_search').press('Escape');
    assert.equal(await page.locator('#stream_settings_search_panel').isVisible(),false,
      'Escape should close the search popover without closing Settings');
    await page.locator('[data-settings-category="tracking"]').click();
    await page.waitForFunction(()=>new URLSearchParams(location.search).get('menu')==='line-tracking');
    await page.waitForFunction(()=>document.querySelector('#stream_settings_save_state')?.dataset.state==='saved');
    const missedFrames=page.locator('#wb_hall_tracking_max_missed');
    const trackingCategory=page.locator('[data-settings-category="tracking"]');
    const categoryCount=trackingCategory.locator('.settings-center-nav-count');
    const categoryCountBefore=await categoryCount.evaluate(node=>{
      const style=getComputedStyle(node);
      const marker=getComputedStyle(node,'::after');
      return {text:node.textContent,color:style.color,background:style.backgroundColor,border:style.borderColor,markerContent:marker.content};
    });
    const savedMissedFrames=await missedFrames.inputValue();
    await missedFrames.fill(String(Number(savedMissedFrames)+1));
    await page.waitForFunction(()=>document.querySelector('[data-settings-category="tracking"]')?.dataset.categoryModified==='true',
      {timeout:3000});
    const categoryCountAfterEdit=await categoryCount.evaluate(node=>{
      const style=getComputedStyle(node);
      const marker=getComputedStyle(node,'::after');
      return {
        text:node.textContent,color:style.color,background:style.backgroundColor,border:style.borderColor,
        markerContent:marker.content,markerDisplay:marker.display,markerBackground:marker.backgroundColor,
        markerShadow:marker.boxShadow
      };
    });
    assert.equal(categoryCountAfterEdit.markerContent,'""',
      'A changed category should show a dot, not a checkmark or text badge');
    assert.equal(categoryCountAfterEdit.markerDisplay,'block',
      'The category dirty dot should render at the count badge corner');
    assert.equal(categoryCountAfterEdit.markerBackground,'rgb(50, 211, 111)',
      'The category dot should use the same green as the modified-field glow');
    assert.ok(categoryCountAfterEdit.markerShadow.includes('rgba(34, 197, 94'),
      'The category dot should reuse the green outer glow used by modified fields');
    assert.equal(categoryCountAfterEdit.text,categoryCountBefore.text,
      'Changing a setting must not change its category count');
    assert.equal(categoryCountAfterEdit.color,categoryCountBefore.color,
      'The category count text must keep its normal color when dirty');
    assert.equal(categoryCountAfterEdit.background,categoryCountBefore.background,
      'The category count background must keep its normal color when dirty');
    assert.equal(categoryCountAfterEdit.border,categoryCountBefore.border,
      'The category count border must keep its normal color when dirty');
    assert.equal(categoryCountBefore.markerContent,'none',
      'An unchanged category must not show a green dot');
    assert.equal(await trackingCategory.locator('.settings-center-nav-dirty').count(),0,
      'The old tick indicator must be removed from category markup');
    const missedReset=page.locator('.settings-field-shell').filter({has:missedFrames}).locator('.settings-field-reset');
    assert.equal(await missedReset.isVisible(),true,
      'A modified setting should expose its own Reset action beside the green status light');
    await missedReset.click();
    assert.equal(await missedFrames.inputValue(),savedMissedFrames,
      'Reset should restore the field value captured from the last successful load/save');
    await page.waitForFunction(()=>document.querySelector('[data-settings-category="tracking"]')?.dataset.categoryModified==='false',
      {timeout:3000});
    assert.equal(await categoryCount.evaluate(node=>getComputedStyle(node,'::after').content),'none',
      'Resetting the last changed setting must remove the category glow dot');
    await page.locator('[data-settings-category="signs"]').click();
    await page.locator('#wb_sign_targets').waitFor({state:'visible'});
    const signsFieldSizing=await page.evaluate(()=>{
      const textInput=document.querySelector('#wb_sign_targets');
      const textField=textInput.closest('.robot-settings-field');
      const textShell=textField.parentElement;
      const checkInput=document.querySelector('#wb_svm_temporal_tracking_enabled');
      const checkLabel=checkInput.closest('label');
      return {
        textWidth:textInput.getBoundingClientRect().width,
        textFieldWidth:textField.getBoundingClientRect().width,
        textShellWidth:textShell.getBoundingClientRect().width,
        checkboxRowWidth:checkLabel.getBoundingClientRect().width,
        checkboxWidth:checkInput.getBoundingClientRect().width,
        checkboxHeight:checkInput.getBoundingClientRect().height
      };
    });
    assert.ok(signsFieldSizing.textWidth>=420&&signsFieldSizing.textWidth<=431,
      'Text inputs must use the same 430px target width as numeric fields: '+JSON.stringify(signsFieldSizing));
    assert.ok(signsFieldSizing.textFieldWidth>=signsFieldSizing.textWidth-1
      &&signsFieldSizing.textShellWidth>=signsFieldSizing.textFieldWidth-1,
      'The text field wrapper must preserve the shared control width: '+JSON.stringify(signsFieldSizing));
    assert.ok(signsFieldSizing.checkboxRowWidth>=420&&signsFieldSizing.checkboxRowWidth<=431
      &&signsFieldSizing.checkboxWidth>=16&&signsFieldSizing.checkboxWidth<=18
      &&signsFieldSizing.checkboxHeight>=16&&signsFieldSizing.checkboxHeight<=18,
      'Checkbox options should be full field-width cards with a compact square control: '+JSON.stringify(signsFieldSizing));
    await page.locator('.settings-center-main').evaluate(node=>{
      node.style.height='380px';
      node.style.flex='0 0 380px';
      node.style.minHeight='0';
      node.style.overflowY='auto';
      const spacer=document.createElement('div');
      spacer.dataset.settingsScrollFixture='true';
      spacer.style.height='720px';
      spacer.style.minHeight='720px';
      spacer.style.flex='0 0 720px';
      node.appendChild(spacer);
      node.scrollTop=110;
      node.dispatchEvent(new Event('scroll'));
      if(node.scrollTop<100)throw new Error('Settings test fixture did not create a scrollable main panel.');
    });
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    const routeAfterScroll=new URLSearchParams(new URL(page.url()).search);
    assert.equal(routeAfterScroll.has('scroll'),false,
      'Scrolling the Settings panel must not add vertical scroll state to the URL');
    assert.equal(routeAfterScroll.has('scroll-x'),false,
      'Scrolling the Settings panel must not add horizontal scroll state to the URL');

    await page.setViewportSize({width:390,height:844});
    assert.equal(await page.locator('#stream_settings_center .settings-center-header').evaluate(node=>node.getBoundingClientRect().height<=54),
      true,'Mobile Settings toolbar should stay one compact row');
    const settingsMenuButton=page.locator('#stream_settings_menu_toggle');
    assert.equal(await settingsMenuButton.isVisible(),true,
      'Mobile Settings should expose a compact hamburger navigation button');
    await settingsMenuButton.click();
    assert.equal(await page.locator('#stream_settings_center').evaluate(node=>node.classList.contains('is-mobile-nav-open')),true,
      'Mobile categories should open in a left-side sliding drawer');
    const mobileNav=page.locator('#stream_settings_navigation');
    assert.equal(await mobileNav.evaluate(node=>getComputedStyle(node).flexDirection),'column',
      'Mobile category items must stack vertically inside the drawer');
    const mobileRows=await mobileNav.locator('.settings-center-nav-item').evaluateAll(nodes=>nodes.map(node=>node.getBoundingClientRect().top));
    assert.ok(mobileRows.length>=2&&mobileRows[1]>mobileRows[0],
      'Each mobile category should occupy its own row');
    await page.setViewportSize({width:760,height:844});
    assert.equal(await page.locator('#stream_settings_center').evaluate(node=>node.classList.contains('is-mobile-nav-open')),false,
      'Crossing the mobile breakpoint must close, never open, the navigation drawer');
    await page.setViewportSize({width:390,height:844});
    assert.equal(await page.locator('#stream_settings_center').evaluate(node=>node.classList.contains('is-mobile-nav-open')),false,
      'Returning to mobile width must keep the drawer closed until the hamburger is clicked');
    await settingsMenuButton.click();
    assert.equal(await page.locator('#stream_settings_center').evaluate(node=>node.classList.contains('is-mobile-nav-open')),true,
      'The hamburger should explicitly open the drawer after resize');
    await page.locator('[data-settings-category="signs"]').click();
    await page.waitForFunction(()=>new URLSearchParams(location.search).get('menu')==='signs-tags');
    assert.equal(await page.locator('#stream_settings_center').evaluate(node=>node.classList.contains('is-mobile-nav-open')),false,
      'Choosing a mobile category should close the drawer');

    await settingsMenuButton.click();
    await page.locator('#ext_pid_settings_open').click();
    await page.waitForFunction(()=>new URLSearchParams(location.search).get('menu')==='motion-steering');

    await page.waitForFunction(()=>document.querySelector('#ext_pid_settings_dialog')?.classList.contains('is-open'));
    await page.waitForFunction(()=>new URLSearchParams(location.search).get('open-dialogs')==='pid');
    const pidKp=page.locator('#pid_kp');
    const savedPidKp=await pidKp.inputValue();
    await pidKp.fill(String(Number(savedPidKp)+0.01));
    await page.waitForFunction(()=>document.querySelector('[data-settings-dirty="motion"]')?.hidden===false,
      {timeout:3000});
    const pidReset=page.locator('.settings-field-shell').filter({has:pidKp}).locator('.settings-field-reset');
    assert.equal(await pidReset.isVisible(),true,
      'PID dialog fields should expose the same per-field reset action');
    await pidReset.click();
    assert.equal(await pidKp.inputValue(),savedPidKp,
      'PID Reset should restore the saved baseline without applying a new value');
    await page.waitForFunction(()=>document.querySelector('[data-settings-dirty="motion"]')?.hidden===true,
      {timeout:3000});
    await page.locator('#ext_pid_settings_cancel').click();
    await page.waitForFunction(()=>!document.querySelector('#ext_pid_settings_dialog')?.classList.contains('is-open'));
    await page.locator('#stream_settings_home').click();
    await page.waitForFunction(()=>!document.querySelector('#stream_settings_center')?.classList.contains('is-open'));
    assert.equal(new URLSearchParams(new URL(page.url()).search).get('page'),null,
      'Closing Settings should remove its page route parameters');

    await page.setViewportSize({width:1365,height:900});
    await page.addInitScript(()=>{
      const ensureScrollableSettingsMain=()=>{
        const main=document.querySelector('.settings-center-main');
        if(!main||main.dataset.settingsScrollFixture==='true')return;
        main.dataset.settingsScrollFixture='true';
        main.style.height='380px';
        main.style.flex='0 0 380px';
        main.style.minHeight='0';
        main.style.overflowY='auto';
        const spacer=document.createElement('div');
        spacer.style.height='720px';
        spacer.style.minHeight='720px';
        spacer.style.flex='0 0 720px';
        spacer.setAttribute('aria-hidden','true');
        main.appendChild(spacer);
      };
      const observer=new MutationObserver(ensureScrollableSettingsMain);
      observer.observe(document.documentElement,{childList:true,subtree:true});
      document.addEventListener('DOMContentLoaded',ensureScrollableSettingsMain,{once:true});
    });
    await page.goto(baseURL+'/?page=settings&menu=line-tracking&scroll=84&scroll-x=24&open-dialogs=pid',{waitUntil:'domcontentloaded'});
    await page.waitForFunction(()=>document.querySelector('#stream_settings_center')?.classList.contains('is-open'));
    await page.waitForFunction(()=>document.querySelector('.robot-settings-page[data-settings-page="tracking"]')?.classList.contains('is-active'));
    await page.waitForFunction(()=>document.querySelector('#ext_pid_settings_dialog')?.classList.contains('is-open'));
    const restoredSettingsParams=new URLSearchParams(new URL(page.url()).search);
    assert.equal(restoredSettingsParams.get('open-dialogs'),'pid',
      'A Settings URL should restore its nested PID dialog after a page reload');
    assert.equal(restoredSettingsParams.has('scroll'),false,
      'Legacy scroll query parameters should be removed from the Settings route');
    assert.equal(restoredSettingsParams.has('scroll-x'),false,
      'Horizontal scroll should never be persisted in the Settings route');
    assert.ok(await page.locator('.settings-center-main').evaluate(node=>Math.abs(node.scrollTop)<=3),
      'A Settings URL should open at the normal top position instead of restoring scroll');
    await page.locator('#ext_pid_settings_cancel').click();
    await page.locator('#stream_settings_home').click();

    await page.setViewportSize({width:1024,height:681});
    const pointerRailStyle=await page.locator('.left-toolbar').evaluate(toolbar=>({
      scrollbarWidth:getComputedStyle(toolbar).scrollbarWidth,
      webkitScrollbarDisplay:getComputedStyle(toolbar,'::-webkit-scrollbar').display
    }));
    assert.equal(pointerRailStyle.scrollbarWidth,'none',
      'The non-touch compact-landscape quick-access rail must also hide its scrollbar');
    assert.equal(pointerRailStyle.webkitScrollbarDisplay,'none',
      'The non-touch quick-access rail must not paint a WebKit scrollbar');
    await page.setViewportSize({width:1024,height:900});
    await page.evaluate(()=>{
      document.querySelector('.container').style.setProperty('--right-pane-width','560px');
    });
    await page.waitForFunction(()=>{
      const toolbar=document.querySelector('.editor-controls');
      return toolbar&&toolbar.dataset.toolbarWidth===String(Math.round(toolbar.getBoundingClientRect().width));
    });
    assert.equal(await page.locator('.editor-controls').getAttribute('data-toolbar-layout'),'overflow',
      'A wide viewport with a wide Side Settings panel should enter More only when the toolbar controls fail to fit');
    assert.equal(await toolbarTrigger.isVisible(),true,
      'The overflow trigger should appear only after the actual toolbar box becomes narrow');
    await toolbarTrigger.click();
    await page.waitForFunction(()=>document.querySelector('#editor_toolbar_overflow')?.open===true);
    assert.ok(await page.locator('#variable_select').isVisible(),
      'Select Object should remain available inside the overflow panel');
    assert.ok(await page.locator('#roi_settings_open').isVisible(),
      'Settings should remain available inside the overflow panel');
    assert.ok(await page.locator('#ext_safety_tooltip').isVisible(),
      'Robot Motion status must remain visible outside the overflow menu');
    assert.equal(await page.locator('#ext_safety_status_group').locator('xpath=..').getAttribute('id'),'',
      'Robot Motion status must not be nested inside the secondary-tools popover');
    const menuStatusLayout=await page.locator('#ext_safety_state').evaluate(node=>({
      whiteSpace:getComputedStyle(node).whiteSpace,
      overflow:getComputedStyle(node).overflow,
      width:node.getBoundingClientRect().width
    }));
    assert.equal(menuStatusLayout.whiteSpace,'nowrap',
      'Robot Motion status stays on one line and truncates gracefully in the toolbar');
    assert.ok(menuStatusLayout.width>0,'Robot Motion status must remain readable in the toolbar');

    const menuOpenSafetyLayout=await page.evaluate(()=>{
      const toolbar=document.querySelector('.editor-controls').getBoundingClientRect();
      const safety=document.querySelector('.editor-safety-controls').getBoundingClientRect();
      return safety.right<=toolbar.right+1 && safety.left>=toolbar.left-1;
    });
    assert.equal(menuOpenSafetyLayout,true,
      'STOP and RESUME must remain inside the single-row toolbar while More is open');
    await page.keyboard.press('Escape');
    await page.waitForFunction(()=>{
      const toolbar=document.querySelector('.editor-controls');
      const menu=document.querySelector('#editor_toolbar_overflow');
      return toolbar&&menu&&!menu.open&&toolbar.dataset.toolbarLayout==='overflow';
    });
    assert.equal(await page.evaluate(()=>document.activeElement.id),'editor_toolbar_trigger',
      'Escape should close the overflow panel and restore focus to its trigger');

    for(const width of [720,390]){
      await page.setViewportSize({width,height:844});
      await page.waitForFunction(()=>{
        const toolbar=document.querySelector('.editor-controls');
        const menu=document.querySelector('#editor_toolbar_overflow');
        return toolbar&&menu
          &&toolbar.dataset.toolbarWidth===String(Math.round(toolbar.getBoundingClientRect().width))
          &&menu.open===(toolbar.dataset.toolbarLayout!=='overflow');
      });
      const compactLayout=await page.evaluate(()=>{
        const toolbar=document.querySelector('.editor-controls');
        const statusbar=document.querySelector('.workspace-statusbar');
        const status=document.querySelector('#ext_safety_state');
        const safety=document.querySelector('.editor-safety-controls').getBoundingClientRect();
        const rect=toolbar.getBoundingClientRect();
        return {
          toolbarWidth:toolbar.clientWidth,
          toolbarScrollWidth:toolbar.scrollWidth,
          toolbarHeight:rect.height,
          toolbarFlexWrap:getComputedStyle(toolbar).flexWrap,
          toolbarLayout:toolbar.dataset.toolbarLayout,
          statusVisible:getComputedStyle(document.querySelector('#ext_safety_status_group')).display!=='none',
          motionTextVisible:getComputedStyle(status).display!=='none',
          motionTooltipVisible:getComputedStyle(document.querySelector('#ext_safety_tooltip')).display!=='none',
          panelButtonWidth:document.querySelector('#toggle_dock_btn').getBoundingClientRect().width,
          statusbarHeight:statusbar.getBoundingClientRect().height,
          statusTextOverflow:getComputedStyle(status).textOverflow,
          statusMaxWidth:getComputedStyle(status).maxWidth,
          safetyInsideToolbar:safety.left>=rect.left-1&&safety.right<=rect.right+1,
          controlsRightBorderLeft:getComputedStyle(document.querySelector('.editor-controls-right')).borderLeftWidth,
          controlsRightBorderRight:getComputedStyle(document.querySelector('.editor-controls-right')).borderRightWidth,
          controlsRightBackground:getComputedStyle(document.querySelector('.editor-controls-right')).backgroundColor,
          safetyBorderLeft:getComputedStyle(document.querySelector('.editor-safety-controls')).borderLeftWidth,
          safetyBorderRight:getComputedStyle(document.querySelector('.editor-safety-controls')).borderRightWidth,
          safetyBackground:getComputedStyle(document.querySelector('.editor-safety-controls')).backgroundColor,
          visibleDividers:document.querySelectorAll('.editor-toolbar-popover .editor-control-divider').length
        };
      });
      assert.ok(compactLayout.toolbarScrollWidth<=compactLayout.toolbarWidth+1,
        'The compact toolbar must not require horizontal scrolling at '+width+'px: '+JSON.stringify(compactLayout));
      assert.equal(compactLayout.toolbarFlexWrap,'nowrap',
        'Phone toolbar controls must remain on one horizontal row at '+width+'px');
      assert.ok(compactLayout.toolbarHeight<=44,
        'Phone toolbar must not grow into a second row at '+width+'px');
      assert.equal(compactLayout.statusVisible,true,
        'Robot Motion status must remain available on the phone toolbar at '+width+'px');
      assert.equal(compactLayout.motionTextVisible,true,
        'Robot Motion text must not disappear on mobile at '+width+'px');
      assert.equal(compactLayout.motionTooltipVisible,true,
        'Robot Motion tooltip text must remain rendered on mobile at '+width+'px');
      assert.ok(compactLayout.panelButtonWidth>=44,
        'Hide Panels must keep a usable touch target at '+width+'px: '+JSON.stringify(compactLayout));
      assert.ok(compactLayout.statusbarHeight<=24.5,
        'The pointer/zoom status strip should remain compact at '+width+'px: '+JSON.stringify(compactLayout));
      assert.equal(compactLayout.safetyInsideToolbar,true,
        'STOP and RESUME must remain inside the toolbar at '+width+'px: '+JSON.stringify(compactLayout));
      assert.equal(compactLayout.controlsRightBorderLeft,'0px',
        'The mobile right control group must not draw a vertical separator on the left');
      assert.equal(compactLayout.controlsRightBorderRight,'0px',
        'The mobile right control group must not draw a vertical separator on the right');
      assert.equal(compactLayout.safetyBorderLeft,'0px',
        'The mobile safety controls must not draw a leading vertical separator');
      assert.equal(compactLayout.safetyBorderRight,'0px',
        'The mobile safety controls must not draw a trailing vertical separator');
      assert.equal(compactLayout.controlsRightBackground,'rgba(0, 0, 0, 0)',
        'The mobile right control group must remain transparent behind the hamburger');
      assert.equal(compactLayout.safetyBackground,'rgba(0, 0, 0, 0)',
        'The mobile safety group must not paint an extra background panel');
      assert.equal(compactLayout.statusTextOverflow,'ellipsis',
        'Robot motion text should truncate rather than push controls off-screen');
      assert.equal(await toolbarTrigger.isVisible(),compactLayout.toolbarLayout==='overflow',
        'More visibility should follow actual control fit at '+width+'px: '+JSON.stringify(compactLayout));
    }
    assert.equal(await page.locator('.container').evaluate(node=>node.classList.contains('show-dock')),false,
      'Resizing from desktop into the narrow drawer breakpoint must not automatically open Settings');
    const savedDockPanels=await page.locator('.right-panel > details.dock-panel').evaluateAll(nodes=>nodes.map(node=>({id:node.id,open:node.open})));
    await page.locator('#toggle_dock_btn').click();
    assert.equal(await page.locator('.container').evaluate(node=>node.classList.contains('show-dock')),true,
      'The Panel button should explicitly open the right-side Settings drawer');
    const drawerGeometry=await page.locator('#workspace_settings_drawer').evaluate(node=>{
      const rect=node.getBoundingClientRect();
      return {left:rect.left,right:rect.right,top:rect.top,bottom:rect.bottom,width:rect.width,viewportWidth:innerWidth,viewportHeight:innerHeight};
    });
    assert.ok(drawerGeometry.left>0&&drawerGeometry.right<=drawerGeometry.viewportWidth+1,
      'The narrow Settings drawer must be fully anchored to the right edge: '+JSON.stringify(drawerGeometry));
    assert.ok(drawerGeometry.viewportWidth-drawerGeometry.right<=12,
      'The Settings drawer should align with the right safe-area edge: '+JSON.stringify(drawerGeometry));
    assert.ok(drawerGeometry.top<=1&&drawerGeometry.bottom>=drawerGeometry.viewportHeight-1,
      'The Settings drawer must cover the full viewport height, including navbar and Event Console: '+JSON.stringify(drawerGeometry));
    const drawerLayering=await page.evaluate(()=>{
      const workspace=document.querySelector('.container');
      const navbar=document.querySelector('.app-menubar');
      const backdrop=document.querySelector('#settings_drawer_backdrop');
      const drawer=document.querySelector('#workspace_settings_drawer');
      const hamburger=document.querySelector('#editor_toolbar_trigger');
      const getLayer=node=>({
        zIndex:getComputedStyle(node).zIndex,
        position:getComputedStyle(node).position,
        rect:(()=>{const r=node.getBoundingClientRect();return {top:r.top,left:r.left,right:r.right,bottom:r.bottom};})()
      });
      const backdropStyle=getComputedStyle(backdrop);
      const hamburgerRect=hamburger.getBoundingClientRect();
      const hamburgerHit=document.elementFromPoint(
        hamburgerRect.left+hamburgerRect.width/2,
        hamburgerRect.top+hamburgerRect.height/2
      );
      const navbarRect=navbar.getBoundingClientRect();
      const navbarHit=document.elementFromPoint(
        navbarRect.left+Math.min(navbarRect.width/2,80),
        navbarRect.top+navbarRect.height/2
      );
      return {
        workspace:getLayer(workspace),
        navbar:getLayer(navbar),
        backdrop:getLayer(backdrop),
        drawer:getLayer(drawer),
        blur:backdropStyle.backdropFilter,
        webkitBlur:backdropStyle.webkitBackdropFilter,
        backdropBackground:backdropStyle.backgroundColor,
        hamburgerHit: hamburgerHit&&hamburgerHit.id,
        navbarHit: navbarHit&&navbarHit.id,
        hamburgerLayer:getLayer(hamburger.parentElement),
        hidden:backdrop.hidden
      };
    });
    assert.ok(Number(drawerLayering.workspace.zIndex)>Number(drawerLayering.navbar.zIndex),
      'The open mobile workspace must escape its own stacking context and paint above the navbar: '+JSON.stringify(drawerLayering));
    assert.ok(Number(drawerLayering.backdrop.zIndex)>Number(drawerLayering.navbar.zIndex),
      'The settings scrim must be painted above the navbar: '+JSON.stringify(drawerLayering));
    assert.ok(Number(drawerLayering.drawer.zIndex)>Number(drawerLayering.backdrop.zIndex),
      'The Settings drawer must be above its backdrop: '+JSON.stringify(drawerLayering));
    assert.ok(Number(drawerLayering.backdrop.zIndex)>Number(drawerLayering.hamburgerLayer.zIndex),
      'The backdrop must cover the editor hamburger instead of leaving it sharp above the scrim: '+JSON.stringify(drawerLayering));
    assert.equal(drawerLayering.hamburgerHit,'settings_drawer_backdrop',
      'The scrim must paint over and intercept the hamburger while Settings is open: '+JSON.stringify(drawerLayering));
    assert.equal(drawerLayering.navbarHit,'settings_drawer_backdrop',
      'The scrim must paint over the navbar so its backdrop blur is visible: '+JSON.stringify(drawerLayering));
    assert.equal(drawerLayering.hidden,false,'The full-screen settings scrim must be visible while the drawer is open');
    assert.match(drawerLayering.blur,/blur\(/,'The scrim must blur the navbar and the editor hamburger behind it');
    assert.ok(drawerLayering.backdrop.rect.top<=1&&drawerLayering.backdrop.rect.left<=1
      &&drawerLayering.backdrop.rect.bottom>=innerHeight-1
      &&drawerLayering.backdrop.rect.right>=innerWidth-1,
      'The scrim must cover the complete viewport, including the navbar and hamburger: '+JSON.stringify(drawerLayering));
    await page.locator('#settings_drawer_close').click();
    assert.equal(await page.locator('.container').evaluate(node=>node.classList.contains('show-dock')),false,
      'Closing the Panel drawer should return to the camera workspace');
    const restoredDockPanels=await page.locator('.right-panel > details.dock-panel').evaluateAll(nodes=>nodes.map(node=>({id:node.id,open:node.open})));
    assert.deepEqual(restoredDockPanels,savedDockPanels,
      'Resizing and opening/closing the drawer must not expand or collapse unrelated Settings sections');

    await page.setViewportSize({width:1365,height:900});

    const touchPage=await browser.newPage({
      viewport:{width:720,height:452},
      isMobile:true,
      hasTouch:true
    });
    const touchPageErrors=[];
    touchPage.on('pageerror',error=>touchPageErrors.push(error.message));
    const touchResponse=await touchPage.goto(baseURL,{waitUntil:'domcontentloaded',timeout:20000});
    assert.equal(touchResponse.status(),200,'Touch landscape Stream dashboard should render');
    await touchPage.waitForFunction(()=>window.StreamUI&&document.querySelector('#bottom_console'));
    await touchPage.locator('#console_toggle_btn').click();
    await touchPage.waitForFunction(()=>document.querySelector('#bottom_console')?.classList.contains('console-open'));
    await touchPage.evaluate(()=>document.querySelector('#bottom_console').style.setProperty('--console-resize-height','220px'));
    await touchPage.waitForFunction(()=>{
      const toolbar=document.querySelector('.left-toolbar');
      return !!toolbar?.style.getPropertyValue('--quick-toolbar-available-height');
    });
    const quickToolbarLayout=await touchPage.evaluate(()=>{
      const toolbar=document.querySelector('.left-toolbar');
      const consolePanel=document.querySelector('#bottom_console');
      return {
        flexDirection:getComputedStyle(toolbar).flexDirection,
        overflowY:getComputedStyle(toolbar).overflowY,
        scrollHeight:toolbar.scrollHeight,
        clientHeight:toolbar.clientHeight,
        scrollbarWidth:getComputedStyle(toolbar).scrollbarWidth,
        webkitScrollbarDisplay:getComputedStyle(toolbar,'::-webkit-scrollbar').display,
        webkitScrollbarWidth:getComputedStyle(toolbar,'::-webkit-scrollbar').width,
        toolbarBottom:toolbar.getBoundingClientRect().bottom,
        consoleTop:consolePanel.getBoundingClientRect().top,
        toolbarRight:toolbar.getBoundingClientRect().right,
        consoleLeft:consolePanel.getBoundingClientRect().left,
        availableHeight:toolbar.style.getPropertyValue('--quick-toolbar-available-height')
      };
    });
    assert.equal(quickToolbarLayout.flexDirection,'column',
      'Touch landscape must use a vertical quick-access rail');
    assert.equal(quickToolbarLayout.overflowY,'auto',
      'The vertical quick-access rail must become a scroll container while Event Console is open');
    assert.ok(quickToolbarLayout.scrollHeight>quickToolbarLayout.clientHeight,
      'Quick-access tools must scroll instead of protruding outside the shortened frame: '+JSON.stringify(quickToolbarLayout));
    assert.equal(quickToolbarLayout.scrollbarWidth,'none',
      'The quick-access rail must hide the scrollbar track while preserving scrolling');
    assert.equal(quickToolbarLayout.webkitScrollbarDisplay,'none',
      'Chromium must not paint a scrollbar for the quick-access rail');
    assert.ok(quickToolbarLayout.webkitScrollbarWidth==='0px'||quickToolbarLayout.webkitScrollbarWidth==='0',
      'The quick-access scrollbar must have zero visual width: '+JSON.stringify(quickToolbarLayout));
    assert.ok(quickToolbarLayout.toolbarBottom<=quickToolbarLayout.consoleTop+1,
      'The quick-access frame must end above the Event Console overlay: '+JSON.stringify(quickToolbarLayout));
    assert.ok(quickToolbarLayout.consoleLeft>=quickToolbarLayout.toolbarRight-1,
      'The Event Console must not cover the quick-access rail: '+JSON.stringify(quickToolbarLayout));
    await touchPage.locator('.left-toolbar').evaluate(element=>{element.scrollTop=element.scrollHeight;});
    const lastQuickTool=await touchPage.locator('.left-toolbar [data-action="toggle-console"]').evaluate(node=>{
      const frame=node.parentElement.getBoundingClientRect();
      const button=node.getBoundingClientRect();
      return {top:button.top,bottom:button.bottom,frameTop:frame.top,frameBottom:frame.bottom,scrollTop:node.parentElement.scrollTop};
    });
    assert.ok(lastQuickTool.scrollTop>0,
      'The user must be able to scroll the quick-access rail to reach the final tool: '+JSON.stringify(lastQuickTool));
    assert.ok(lastQuickTool.top>=lastQuickTool.frameTop-1&&lastQuickTool.bottom<=lastQuickTool.frameBottom+1,
      'The final quick-access tool must stay inside its frame after scrolling: '+JSON.stringify(lastQuickTool));
    const consoleHeightBeforeResize=await touchPage.locator('#bottom_console').evaluate(node=>node.getBoundingClientRect().height);
    await touchPage.setViewportSize({width:720,height:420});
    const consoleHeightAfterResize=await touchPage.locator('#bottom_console').evaluate(node=>node.getBoundingClientRect().height);
    assert.ok(consoleHeightAfterResize>=consoleHeightBeforeResize-12&&consoleHeightAfterResize>=200,
      'A small landscape resize must not suddenly collapse the user-sized Event Console: '
        +JSON.stringify({before:consoleHeightBeforeResize,after:consoleHeightAfterResize}));
    assert.deepEqual(touchPageErrors,[],'Touch landscape Stream UI should not throw browser exceptions');
    await touchPage.close();

    await page.setViewportSize({width:390,height:360});
    await page.evaluate(()=>{
      window.__mobileKeyboardConfirm=window.StreamUI.confirm({
        title:'Mobile confirmation',
        message:'This should stay as the normal mobile confirmation.',
        watchTitle:'Watch confirmation',
        watchMessage:'Watch-only copy'
      });
    });
    await page.waitForFunction(()=>document.querySelector('#stream_confirm_dialog')?.classList.contains('is-open'));
    const keyboardViewportConfirm=await page.evaluate(()=>({
      compact:document.querySelector('#stream_confirm_dialog').dataset.compactWatch,
      title:document.querySelector('#stream_confirm_title').textContent,
      message:document.querySelector('#stream_confirm_message').textContent,
      rightPanelDisplay:getComputedStyle(document.querySelector('.right-panel')).display
    }));
    assert.equal(keyboardViewportConfirm.compact,'false',
      'A phone-sized viewport shortened by the virtual keyboard must not activate smartwatch mode');
    assert.equal(keyboardViewportConfirm.title,'Mobile confirmation',
      'A mobile keyboard must not replace the normal confirmation title with watch copy');
    assert.equal(keyboardViewportConfirm.message,'This should stay as the normal mobile confirmation.',
      'A mobile keyboard must preserve the normal confirmation message');
    assert.notEqual(keyboardViewportConfirm.rightPanelDisplay,'none',
      'A mobile keyboard must not hide the rest of the Stream dashboard');
    await page.locator('#stream_confirm_cancel').click();

    await page.setViewportSize({width:240,height:240});
    const watchButtons=await page.locator('button:visible').evaluateAll(buttons=>buttons.map(button=>({
      id:button.id,
      label:button.textContent.trim(),
      width:button.getBoundingClientRect().width,
      height:button.getBoundingClientRect().height
    })));
    assert.deepEqual(watchButtons.map(button=>button.id).sort(),
      ['ext_software_resume','ext_software_stop'].sort(),
      'Watch layout must expose only the robot STOP and RESUME buttons');
    assert.equal(await page.locator('.right-panel').evaluate(node=>getComputedStyle(node).display),'none',
      'The settings drawer must be fully removed from the watch surface');
    assert.equal(await page.locator('button:visible').count(),2,
      'No settings, menu, or panel action may remain visible on the watch surface');
    assert.ok(watchButtons.every(button=>button.width>=70&&button.height>=56),
      'Watch controls must have comfortable touch targets: '+JSON.stringify(watchButtons));
    const watchCenterOffset=await page.evaluate(()=>{
      const safety=document.querySelector('.editor-safety-controls').getBoundingClientRect();
      return Math.abs((safety.left+safety.width/2)-window.innerWidth/2);
    });
    assert.ok(watchCenterOffset<=1.5,
      'Watch controls should be centered in the available display: '+watchCenterOffset+'px');
    assert.equal(await page.locator('body').getAttribute('data-stream-mode'),'city');

    await page.evaluate(()=>{
      window.__watchConfirmResult='pending';
      window.StreamUI.confirm({
        title:'Resume robot motion?',
        message:'Before continuing, verify the route, camera and nearby people.',
        watchTitle:'Resume motion?',
        watchMessage:'Route clear? Camera live? People clear?',
        confirmLabel:'Resume motion',
        cancelLabel:'Stay stopped'
      }).then(result=>{window.__watchConfirmResult=result;});
    });
    await page.waitForFunction(()=>document.querySelector('#stream_confirm_dialog')?.classList.contains('is-open'));
    const watchConfirmLayout=await page.evaluate(()=>{
      const modal=document.querySelector('#stream_confirm_dialog');
      const accept=document.querySelector('#stream_confirm_accept');
      const cancel=document.querySelector('#stream_confirm_cancel');
      return {
        compact:modal.dataset.compactWatch,
        title:document.querySelector('#stream_confirm_title').textContent,
        message:document.querySelector('#stream_confirm_message').textContent,
        acceptIcon:accept.querySelector('use')?.getAttribute('href'),
        cancelIcon:cancel.querySelector('use')?.getAttribute('href'),
        cardBackground:getComputedStyle(document.querySelector('.stream-confirm-card')).backgroundImage,
        footerBackgroundImage:getComputedStyle(document.querySelector('.stream-confirm-card .settings-footer')).backgroundImage,
        footerBackgroundColor:getComputedStyle(document.querySelector('.stream-confirm-card .settings-footer')).backgroundColor,
        acceptBackground:getComputedStyle(accept).backgroundImage,
        cancelBackground:getComputedStyle(cancel).backgroundImage,
        acceptLabel:accept.getAttribute('aria-label'),
        cancelLabel:cancel.getAttribute('aria-label'),
        acceptTextDisplay:getComputedStyle(accept.querySelector('.stream-confirm-action-label')).display,
        cancelTextDisplay:getComputedStyle(cancel.querySelector('.stream-confirm-action-label')).display,
        controlsRightBorderLeft:getComputedStyle(document.querySelector('.editor-controls-right')).borderLeftWidth,
        controlsRightBackground:getComputedStyle(document.querySelector('.editor-controls-right')).backgroundColor,
        safetyBorderRight:getComputedStyle(document.querySelector('.editor-safety-controls')).borderRightWidth,
        safetyBackground:getComputedStyle(document.querySelector('.editor-safety-controls')).backgroundColor,
        acceptWidth:accept.getBoundingClientRect().width,
        acceptHeight:accept.getBoundingClientRect().height,
        cancelWidth:cancel.getBoundingClientRect().width,
        cancelHeight:cancel.getBoundingClientRect().height,
        messageHeight:document.querySelector('#stream_confirm_message').getBoundingClientRect().height
      };
    });
    assert.equal(watchConfirmLayout.compact,'true',
      'The confirmation must enter compact smartwatch mode');
    assert.equal(watchConfirmLayout.title,'Resume motion?',
      'Smartwatch confirmation should use its short title');
    assert.equal(watchConfirmLayout.message,'Route clear? Camera live? People clear?',
      'Smartwatch confirmation should use concise safety copy');
    assert.equal(watchConfirmLayout.acceptIcon,'#stream-icon-check',
      'The accept action should use a check icon');
    assert.equal(watchConfirmLayout.cancelIcon,'#stream-icon-x',
      'The cancel action should use an X icon');
    assert.equal(watchConfirmLayout.controlsRightBorderLeft,'0px',
      'The smartwatch right control layer must not show a separator behind the hamburger');
    assert.equal(watchConfirmLayout.controlsRightBackground,'rgba(0, 0, 0, 0)',
      'The smartwatch right control layer must stay transparent');
    assert.equal(watchConfirmLayout.safetyBorderRight,'0px',
      'The smartwatch safety controls must not draw a vertical separator');
    assert.equal(watchConfirmLayout.safetyBackground,'rgba(0, 0, 0, 0)',
      'The smartwatch safety control group must stay transparent');
    assert.equal(watchConfirmLayout.footerBackgroundImage,'none',
      'The smartwatch action wrapper must not paint a separate background over the popup card');
    assert.equal(watchConfirmLayout.footerBackgroundColor,'rgba(0, 0, 0, 0)',
      'The smartwatch action wrapper must be transparent so the popup card surface shows through');
    assert.ok(watchConfirmLayout.cancelBackground.includes('84, 35, 45')
      &&watchConfirmLayout.cancelBackground.includes('53, 23, 32'),
      'The X button itself must retain its red fill: '+watchConfirmLayout.cancelBackground);
    assert.ok(watchConfirmLayout.acceptBackground.includes('23, 107, 67')
      &&watchConfirmLayout.acceptBackground.includes('16, 75, 50'),
      'The check button itself must retain its green fill: '+watchConfirmLayout.acceptBackground);
    assert.equal(watchConfirmLayout.acceptLabel,'Resume motion',
      'The icon-only accept button must retain its accessible label');
    assert.equal(watchConfirmLayout.cancelLabel,'Stay stopped',
      'The icon-only cancel button must retain its accessible label');
    assert.equal(watchConfirmLayout.acceptTextDisplay,'none',
      'The accept button text should be hidden on a smartwatch');
    assert.equal(watchConfirmLayout.cancelTextDisplay,'none',
      'The cancel button text should be hidden on a smartwatch');
    assert.ok(watchConfirmLayout.acceptWidth>=50&&watchConfirmLayout.acceptHeight>=50,
      'The accept icon should have a large touch target: '+JSON.stringify(watchConfirmLayout));
    assert.ok(watchConfirmLayout.cancelWidth>=50&&watchConfirmLayout.cancelHeight>=50,
      'The cancel icon should have a large touch target: '+JSON.stringify(watchConfirmLayout));
    assert.ok(watchConfirmLayout.messageHeight<=32,
      'The smartwatch confirmation message should remain short: '+JSON.stringify(watchConfirmLayout));
    assert.ok(await page.locator('#stream_confirm_accept').isVisible(),
      'The safety confirmation must remain usable in watch layout');
    await page.locator('#stream_confirm_cancel').click();
    await page.waitForFunction(()=>window.__watchConfirmResult===false);
    await page.setViewportSize({width:382,height:452});
    await page.waitForFunction(()=>document.querySelector('#ext_software_resume')?.getBoundingClientRect().height>=56);
    const compactWatchButtons=await page.locator('button:visible').evaluateAll(buttons=>buttons.map(button=>button.id).sort());
    assert.deepEqual(compactWatchButtons,['ext_software_resume','ext_software_stop'].sort(),
      'A 382×452 wearable display must show only STOP and RESUME');
    await page.setViewportSize({width:1365,height:900});

    const race=await page.request.get(baseURL+'/__test/stream?mode=race');
    assert.equal(race.status(),200,'Race Stream dashboard should render');
    const raceHtml=await race.text();
    assert.match(raceHtml,/<body data-stream-mode="race">/);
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
    console.log('Stream UI smoke test passed: responsive toolbar disclosure, centered robot controls, touch-landscape scrollable quick-access rail with Event Console, watch-only STOP/RESUME layout at compact and 382×452 sizes, compact pointer/zoom strip, robot-motion tooltip, City/Race identity, SVG sprite, modal accessibility and typed toast.');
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
