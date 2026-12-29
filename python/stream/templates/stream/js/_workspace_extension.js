function installExtension(){
  const stage=$('canvas_stage');if(stage&&canvas){
    let svg=$('ext_precision_overlay');if(!svg){svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.id='ext_precision_overlay';svg.setAttribute('aria-hidden','true');stage.appendChild(svg);}
    canvas.addEventListener('pointerdown',onCustomPointerDown,true);
    installCoordinatePairPaste();
    canvas.addEventListener('pointermove',function(e){const point=pointFromEvent(e);if(extCrosshair&&!crosshairPinned)extCrosshairPoint=point;rulerHoverPoint=(editorTool==='ruler'&&rulerStart&&point)?snapshotRulerPoint(point):null;if(extCrosshair||crosshairPinned||(editorTool==='ruler'&&rulerStart))drawPrecisionOverlay();});
  }
  if($('ext_export_annotations'))$('ext_export_annotations').onclick=function(){downloadText(JSON.stringify(extAnnotations,null,2),'roboy-annotations.json','application/json');};
  $('ext_grid').addEventListener('change',function(){if(this.checked){if(gridMode==='off')gridMode=lastVisibleGridMode;extGrid=gridMode!=='off';}else{if(gridMode==='grid'||gridMode==='dots')lastVisibleGridMode=gridMode;gridMode='off';extGrid=false;}renderWorkspaceCanvas();scheduleWorkspaceSave();});
  $('roi_settings_open').addEventListener('click',openEditorSettings);$('roi_settings_close').addEventListener('click',()=>closeEditorSettings(true));$('roi_settings_cancel').addEventListener('click',()=>closeEditorSettings(true));
  const settingsApplyButton=$('roi_settings_apply');
  settingsApplyButton.addEventListener('click',async function(){
    if(settingsApplyButton.disabled)return;
    const before=settingsBeforeOpen||currentEditorSettings();
    const previousQuality=streamJpegQuality;
    const qualityInput=$('roi_setting_jpeg_quality');
    const requestedQuality=qualityInput?Number(qualityInput.value):previousQuality;
    const requestedFps=Number($('roi_setting_stream_fps').value);
    const saveStatus=$('roi_settings_save_status');
    if(!Number.isFinite(requestedFps)||requestedFps<1||requestedFps>8.3){
      if(saveStatus)saveStatus.textContent='Display FPS must be between 1.0 and 8.3.';
      showToast('Display FPS must be between 1.0 and 8.3.');
      return;
    }
    if(!Number.isInteger(requestedQuality)||requestedQuality<30||requestedQuality>100){
      if(saveStatus)saveStatus.textContent='JPEG quality must be an integer from 30 to 100.';
      showToast('JPEG quality must be an integer from 30 to 100.');
      return;
    }
    const originalLabel=settingsApplyButton.textContent;
    let qualityPersisted=false;
    settingsApplyButton.disabled=true;
    settingsApplyButton.textContent='Saving…';
    if(saveStatus)saveStatus.textContent='Applying display settings and saving this workspace…';
    try{
      previewEditorSettings();
      if(requestedQuality!==previousQuality||streamQualityDraftDirty){
        const response=await nativeFetch('/api/stream/quality',{
          method:'POST',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({quality:requestedQuality})
        });
        const data=await response.json().catch(()=>({}));
        if(!response.ok||data.success!==true)throw new Error(data.message||('HTTP '+response.status));
        streamJpegQuality=Number(data.quality);
        qualityPersisted=true;
      }
      await persistWorkspaceImmediately();
      closeEditorSettings(false);
      showToast('Editor settings saved · '+streamFps.toFixed(1)+' FPS · JPEG '+streamJpegQuality);
    }catch(error){
      if(qualityPersisted){
        try{
          const rollback=await nativeFetch('/api/stream/quality',{
            method:'POST',
            headers:{'Content-Type':'application/json'},
            body:JSON.stringify({quality:previousQuality})
          });
          const rollbackData=await rollback.json().catch(()=>({}));
          if(rollback.ok&&rollbackData.success===true)streamJpegQuality=Number(rollbackData.quality);
          else if(typeof recordApiEvent==='function')recordApiEvent('error','Could not roll back JPEG quality after workspace save failed.');
        }catch(rollbackError){
          if(typeof recordApiEvent==='function')recordApiEvent('error','Could not roll back JPEG quality: '+rollbackError.message);
        }
      }
      applyEditorSettings(before);
      syncSettingsFormControls(before);
      if(qualityInput)qualityInput.value=String(streamJpegQuality);
      const qualityValue=$('roi_setting_jpeg_quality_value');
      if(qualityValue)qualityValue.textContent=streamJpegQuality+' / 100';
      streamQualityDraftDirty=false;
      if(qualityPersisted){
        try{await persistWorkspaceImmediately();}
        catch(rollbackError){if(typeof recordApiEvent==='function')recordApiEvent('error','Could not restore prior workspace settings: '+rollbackError.message);}
      }
      if(saveStatus)saveStatus.textContent='Save failed: '+(error&&error.message?error.message:'request failed');
      showToast('Could not save editor settings: '+(error&&error.message?error.message:'request failed'));
    }finally{
      settingsApplyButton.disabled=false;
      settingsApplyButton.textContent=originalLabel;
    }
  });
  $('roi_settings_reset').addEventListener('click',resetEditorSettingsDraft);
  const settingsModalElement=$('roi_settings_dialog');settingsModalElement.addEventListener('click',e=>{if(e.target===settingsModalElement)closeEditorSettings(true);});settingsModalElement.querySelectorAll('input,select').forEach(el=>['input','change'].forEach(evt=>el.addEventListener(evt,previewEditorSettings)));
  const jpegQualityInput=$('roi_setting_jpeg_quality');
  if(jpegQualityInput)jpegQualityInput.addEventListener('input',function(){streamQualityDraftDirty=true;const label=$('roi_setting_jpeg_quality_value');if(label)label.textContent=this.value+' / 100';});
  $('ext_snap').addEventListener('change',function(){extSnap=this.checked;scheduleWorkspaceSave();});
  $('ext_crosshair').addEventListener('change',function(){extCrosshair=this.checked;crosshairPinned=false;extCrosshairPoint=null;if(canvas)canvas.classList.toggle('crosshair-active',extCrosshair);updateActiveToolBanner();drawPrecisionOverlay();updateEditorStatus(extCrosshair?'Crosshair active: move to inspect coordinates, click to pin/copy, or press Esc to exit.':'Crosshair disabled; the pinned point was cleared.');persistCrosshairWorkspaceNow();});
  $('ext_measure_scale_apply').addEventListener('click',function(){const value=Number($('ext_measure_mm_per_px').value);if(!Number.isFinite(value)||value<0||value>10000){showToast('Scale must be 0 to 10000 mm per image pixel.');return;}mmPerSourcePixel=value;drawPrecisionOverlay();scheduleWorkspaceSave();updateEditorStatus(value>0?'Metric ruler enabled on a calibrated plane; perspective/depth affects accuracy.':'Metric scale disabled; ruler shows pixels.');showToast(value>0?'Planar scale applied.':'Pixel measurements enabled.');});
  $('ext_overlays').addEventListener('change',function(){showRectsCheckbox.checked=this.checked;if(typeof window.syncStreamOverlayControlUI==='function')window.syncStreamOverlayControlUI();renderWorkspaceCanvas();scheduleWorkspaceSave();});
  showRectsCheckbox.addEventListener('change',function(){if($('ext_overlays'))$('ext_overlays').checked=this.checked;if(typeof window.syncStreamOverlayControlUI==='function')window.syncStreamOverlayControlUI();});
  $('ext_annotate_btn').onclick=function(){setEditorTool(editorTool==='annotate'?'select':'annotate');};
  $('ext_ruler').addEventListener('change',function(){setEditorTool(this.checked?'ruler':'select');});
  $('ext_clear_annotations').onclick=function(){if(!extAnnotations.length)return;if(confirm('Clear all notes and ruler measurements from the workspace?')){extAnnotations=[];refreshAnnotationList();syncLayerControls();drawPrecisionOverlay();scheduleWorkspaceSave();}};
  $('ext_save_workspace').onclick=function(){saveWorkspace().then(function(){showToast('Workspace layout saved');}).catch(function(err){showToast(err.message);});};
  if($('ext_workspace_save_retry'))$('ext_workspace_save_retry').onclick=function(){saveWorkspace().catch(function(err){showToast('Workspace save failed: '+err.message);});};
  $('ext_capture_frame').onclick=addFrameSnapshot;$('ext_clear_gallery').onclick=function(){extFrameGallery=[];renderFrameGallery();};
  $('ext_profile_save').onclick=function(){profileAction('save').catch(function(e){showToast(e.message);});};$('ext_profile_load').onclick=function(){profileAction('load').catch(function(e){showToast(e.message);});};$('ext_profile_delete').onclick=function(){profileAction('delete').catch(function(e){showToast(e.message);});};
  const configFileInput=$('ext_config_file');
  if(configFileInput)configFileInput.addEventListener('change',function(){if(this.files&&this.files[0])importFullConfigFile(this.files[0]);this.value='';});
  $('ext_preset_save').onclick=function(){presetAction('save').then(refreshHistory).catch(function(e){showToast(e.message);});};
  $('ext_preset_apply').onclick=function(){presetAction('apply').catch(function(e){showToast(e.message);});};
  $('ext_preset_delete').onclick=function(){presetAction('delete').catch(function(e){showToast(e.message);});};
  $('ext_compare_preset').onclick=function(){comparePreset().catch(function(e){showToast(e.message);});};$('ext_history_refresh').onclick=function(){refreshHistory().catch(function(e){showToast(e.message);});};$('ext_history_restore').onclick=function(){restoreHistory().catch(function(e){showToast(e.message);});};
  $('ext_apply_fps').onclick=function(){applyProcessingRate().catch(function(e){showToast(e.message);});};$('ext_apply_camera').onclick=function(){applyCameraControls().catch(function(e){showToast(e.message);});};
  $('ext_calibration_apply').onclick=function(){applyCameraCalibrationSelection().catch(function(error){showToast('Could not apply calibration: '+error.message);const status=$('ext_calibration_status');if(status)status.textContent=error.message;});};
  $('ext_calibration_refresh').onclick=function(){refreshCameraCalibrations();};
  $('ext_calibration_upload').onclick=function(){uploadCameraCalibration().catch(function(error){showToast('Could not upload calibration: '+error.message);const status=$('ext_calibration_status');if(status)status.textContent=error.message;});};
  $('ext_overlay_apply').onclick=function(){saveFrameOverlaySettings().catch(function(error){showToast('Could not save frame overlay: '+error.message);const status=$('ext_overlay_status');if(status)status.textContent=error.message;});};
  refreshCameraCalibrations();
  $('ext_sign_requests_pause').onclick=function(){signRequestsAction('pause').catch(function(e){showToast(e.message);});};$('ext_sign_requests_resume').onclick=function(){signRequestsAction('resume').catch(function(e){showToast(e.message);});};
  $('ext_software_stop').onclick=function(){safetyAction('stop').catch(function(e){showToast(e.message);});};$('ext_software_resume').onclick=function(){safetyAction('resume').catch(function(e){showToast(e.message);});};
  $('ext_exposure').addEventListener('input',function(){markCameraDraftDirty('ext_exposure');});
  $('ext_gain').addEventListener('input',function(){markCameraDraftDirty('ext_gain');});
  $('ext_auto_exposure').addEventListener('change',function(){markCameraDraftDirty('ext_auto_exposure');updateCameraControlsEnabled();});
  $('ext_auto_wb').addEventListener('change',function(){markCameraDraftDirty('ext_auto_wb');});
  $('ext_target_fps').addEventListener('input',function(){processingRateDraftDirty=true;processingRateDraftVersion+=1;});
  $('ext_log_refresh').onclick=function(){refreshServerLogs();};$('ext_log_level').addEventListener('change',refreshServerLogs);$('ext_log_search').addEventListener('input',function(){clearTimeout(window.extLogDebounce);window.extLogDebounce=setTimeout(refreshServerLogs,250);});
  $('console_filter').addEventListener('input',function(){workspaceConsoleQuery=this.value;['events','api','python'].forEach(renderWorkspaceEventLog);});
  $('console_level').addEventListener('change',function(){workspaceConsoleLevel=this.value;['events','api','python'].forEach(renderWorkspaceEventLog);});
  $('console_pause').addEventListener('change',function(){workspaceConsolePaused=this.checked;if(!workspaceConsolePaused){['events','api','python'].forEach(renderWorkspaceEventLog);}});
  $('console_autoscroll').addEventListener('change',function(){workspaceConsoleAutoScroll=this.checked;if(workspaceConsoleAutoScroll){['events','api','python'].forEach(renderWorkspaceEventLog);}});
  $('console_export_btn').onclick=function(){downloadText(JSON.stringify({exported_at:new Date().toISOString(),events:workspaceEvents.map(function(e){return {time:e.time instanceof Date?e.time.toISOString():e.time,level:e.level,message:e.message};}),requests:workspaceApiEvents.map(function(e){return {time:e.time instanceof Date?e.time.toISOString():e.time,level:e.level,message:e.message};}),python_logs:workspacePythonLogs.map(function(e){return {time:e.time instanceof Date?e.time.toISOString():e.time,level:e.level,message:e.message};})},null,2),'roboy-workspace-console.json','application/json');};
  $('ext_log_export').onclick=function(){downloadText(JSON.stringify(serverLogsVisible,null,2),'roboy-runtime-logs.json','application/json');};
  $('ext_export_annotations').onclick=function(){downloadText(JSON.stringify(extAnnotations,null,2),'roboy-'+String(window.STREAM_BOOTSTRAP.mode || 'mode').toLowerCase()+'-annotations.json','application/json');};
  const paletteOpener=$('ext_open_palette');if(paletteOpener)paletteOpener.onclick=openCommandPalette;
  const terminalOpener=$('ext_open_terminal');if(terminalOpener)terminalOpener.onclick=function(){
    if(typeof window.openStreamCommandTerminal==='function')window.openStreamCommandTerminal();
    else showToast('Command terminal is unavailable.');
  };
  const maneuverOpener=$('ext_crosswalk_hardcode_open');if(maneuverOpener)maneuverOpener.onclick=function(){openManeuverConfigDialog();};
  const legacyHardcodeApply=$('ext_apply_hardcode_speed_legacy');if(legacyHardcodeApply)legacyHardcodeApply.onclick=function(){applyMotionHardcodeSpeedSettings('ext_motion_hardcode_speed_legacy','ext_motion_hardcode_speed_legacy_status').catch(function(error){showToast('Could not apply HARDCODE_SPEED: '+error.message);const status=$('ext_motion_hardcode_speed_legacy_status');if(status)status.textContent=error.message;});};
  const hardcodeSpeedInput=$('maneuver_hardcode_speed');
  if(hardcodeSpeedInput)hardcodeSpeedInput.addEventListener('input',function(){
    const value=Number(this.value);
    if(Number.isInteger(value)&&value>=0&&value<=255)maneuverHardcodeSpeed=value;
  });
  const crosswalkBuilder=$('crosswalk_chain_builder');
  if(crosswalkBuilder){
    crosswalkBuilder.addEventListener('click',function(event){
      const routeButton=event.target.closest('[data-chain-route]');
      if(routeButton){
        maneuverActiveChainRoute=routeButton.dataset.chainRoute;
        renderCrosswalkChainEditor();
        return;
      }
      if(event.target.closest('#crosswalk_chain_add')){
        const chain=maneuverCrosswalkChains[maneuverActiveChainRoute]||[];
        if(chain.length>=CROSSWALK_CHAIN_LIMIT){showToast('Arduino queue capacity is '+CROSSWALK_CHAIN_LIMIT+' steps per route.');return;}
        chain.push(crosswalkChainDefaultStep(true));
        renderCrosswalkChainEditor();
      }
    });
  }
  $('ext_maneuver_settings_close').onclick=function(){setConfigDialogOpen('ext_maneuver_settings_dialog',false);};
  $('ext_maneuver_settings_cancel').onclick=function(){setConfigDialogOpen('ext_maneuver_settings_dialog',false);};
  $('ext_maneuver_settings_apply').onclick=function(){saveManeuverConfigDialog().catch(function(error){showToast('Could not save maneuver settings: '+error.message);});};
  $('ext_maneuver_settings_dialog').addEventListener('click',function(event){if(event.target===this)setConfigDialogOpen('ext_maneuver_settings_dialog',false);});
  // A Maneuvers Escape closes only its own dialog; do not let the same key
  // reach the Settings center handler underneath it.
  document.addEventListener('keydown',function(event){
    if(event.key!=='Escape')return;
    const modal=$('ext_maneuver_settings_dialog');
    if(!modal||!modal.classList.contains('is-open'))return;
    event.preventDefault();
    event.stopImmediatePropagation();
    setConfigDialogOpen('ext_maneuver_settings_dialog',false);
  });
  $('ext_stream_exit_close').onclick=closeStreamExitDialog;
  $('ext_stream_exit_cancel').onclick=closeStreamExitDialog;
  $('ext_stream_exit_confirm').onclick=function(){requestStreamShutdown().catch(function(){});};
  $('ext_stream_exit_dialog').addEventListener('click',function(e){if(e.target===this)closeStreamExitDialog();});
  document.addEventListener('keydown',function(e){if(e.key==='Escape'&&$('ext_stream_exit_dialog').classList.contains('is-open')){e.preventDefault();e.stopImmediatePropagation();closeStreamExitDialog();}});
  $('active_tool_cancel').onclick=exitActiveTools;
  $('ext_encoder_reset').onclick=async function(){if(!await window.StreamUI.confirm({title:'Reset odometry display origin?',message:'Only the displayed origin will be reset. The Arduino hardware counters and physical odometry are not changed.',confirmLabel:'Reset origin',tone:'warning'}))return;const r=await nativeFetch('/api/encoder-map/reset-origin',{method:'POST'});const j=await r.json();if(!r.ok)throw new Error(j.error||('HTTP '+r.status));showToast('Displayed odometry origin reset');};
  $('ext_frame_compare_close').onclick=function(){$('ext_frame_compare').style.display='none';};
  $('ext_frame_compare').addEventListener('click',function(e){if(e.target===this)this.style.display='none';});
  $('ext_command_palette').addEventListener('click',function(e){if(e.target===this)closeCommandPalette();});buildCommandPalette();installCommandTerminal();initializeResize();initializeConsoleResize();installWorkspaceKeyboardShortcuts();enableReadOnlyState();
  document.addEventListener('keydown',function(e){
    // Toggle robot motion with Ctrl+Shift+Space: stop while moving; resume while stopped.
    // Resume still requires confirmation. This is separate from /api/sign-requests.
    if(e.ctrlKey&&e.shiftKey&&(e.code==='Space'||e.key===' ')){
      if(e.repeat)return;
      e.preventDefault();
      toggleMotionSafetyFromKeyboard().catch(function(err){showToast('Motion toggle failed: '+err.message);});
      return;
    }
    if((e.ctrlKey||e.metaKey)&&e.code==='KeyK'){
      e.preventDefault();if(e.repeat)return;
      const terminalOpen=!!(window.isStreamCommandTerminalOpen&&window.isStreamCommandTerminalOpen());
      if(terminalOpen){closeCommandTerminal();return;}
      const quickFind=$('ext_command_palette'),quickFindOpen=!!(quickFind&&quickFind.style.display==='flex');
      if(quickFindOpen){closeCommandPalette();openCommandTerminal();return;}
      if(window.isStreamSettingsCenterOpen&&window.isStreamSettingsCenterOpen()){
        const settingsSearch=$('stream_settings_search');
        if(settingsSearch&&document.activeElement===settingsSearch){openCommandTerminal();return;}
        if(window.focusStreamSettingsSearch)window.focusStreamSettingsSearch();
        return;
      }
      openCommandPalette();return;
    }
    if((e.ctrlKey||e.metaKey)&&e.shiftKey&&e.code==='KeyE'){e.preventDefault();exportFullConfig().catch(function(err){showToast('Export failed: '+err.message);});return;}
    if((e.ctrlKey||e.metaKey)&&e.code==='KeyS'){e.preventDefault();saveWorkspace().then(function(){showToast('Workspace saved');}).catch(function(err){showToast('Save failed: '+err.message);});return;}
    if($('ext_command_palette').style.display==='flex'&&e.code==='Escape'){e.preventDefault();closeCommandPalette();return;}
    if(e.code==='Escape'&&window.isStreamSettingsCenterOpen&&window.isStreamSettingsCenterOpen()){e.preventDefault();if(window.handleStreamSettingsEscape)window.handleStreamSettingsEscape();return;}
    if(e.code==='Escape'&&!$('roi_settings_dialog').classList.contains('is-open')&&!$('ext_stream_exit_dialog').classList.contains('is-open')&&(editorTool!=='select'||extCrosshair||crosshairPinned||extCrosshairPoint)){e.preventDefault();e.stopPropagation();exitActiveTools();return;}
    if(e.target&&(['INPUT','SELECT','TEXTAREA'].includes(e.target.tagName)||e.target.isContentEditable))return;
    if((e.ctrlKey||e.metaKey)&&e.code==='KeyZ'){e.preventDefault();if(e.shiftKey)doRedo();else doUndo();return;}
    if((e.ctrlKey||e.metaKey)&&e.code==='KeyY'){e.preventDefault();doRedo();return;}
    if(!e.ctrlKey&&!e.metaKey&&!e.altKey){
      if(e.code==='KeyG')$('ext_grid').click();
      else if(e.code==='KeyX')$('ext_crosshair').click();
      else if(e.code==='KeyN')setEditorTool('annotate');
      else if(e.code==='KeyR'){$('ext_ruler').checked=!$('ext_ruler').checked;$('ext_ruler').dispatchEvent(new Event('change'));}
    }
  });
  document.querySelectorAll('.right-panel details.dock-panel').forEach(function(panel){panel.addEventListener('toggle',scheduleWorkspaceSave);});
  window.addEventListener('resize',drawPrecisionOverlay);
}
async function initializeExtension(){
  /* The toolbar is part of the core workspace chrome; it must not wait for
     the optional extended-config API to resolve before becoming responsive. */
  initializeEditorToolbarResponsive();
  try{currentConfig=await readConfig();if(currentConfig.ui&&currentConfig.ui.opacity)ui.opacity=currentConfig.ui.opacity;}catch(err){if(typeof recordApiEvent==='function')recordApiEvent('warn','Extended config API unavailable: '+err.message);}
  syncLayerControls();syncLegacyLayerControls();installExtension();refreshAnnotationList();drawPrecisionOverlay();
  if(extensionPollingEnabled){
    refreshWorkspaceProfiles().catch(function(err){if(typeof recordApiEvent==='function')recordApiEvent('warn','Workspace load failed: '+err.message);});
    refreshPresets().catch(function(err){if(typeof recordApiEvent==='function')recordApiEvent('warn','Preset list failed: '+err.message);});
    refreshHistory().catch(function(err){if(typeof recordApiEvent==='function')recordApiEvent('warn','History read failed: '+err.message);});
    refreshRuntime();refreshFeatureStatus();refreshTrafficAndRace();refreshCameraSettings();refreshProcessingRate();refreshSafety();refreshSignRequests();refreshServerLogs();
    startExtensionPolling();
  }
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',initializeExtension,{once:true});else initializeExtension();
})();

