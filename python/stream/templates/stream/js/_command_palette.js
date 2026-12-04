function buildCommandPalette(){
  const commands=[
    ['Toggle settings panels','toggle-panels','Ctrl+Alt+P','show hide sidebar panel'],
    ['Focus settings panel navigation','focus-panels','Ctrl+Alt+Shift+P','navigate panel menus with arrows space enter'],
    ['Toggle Event Console','toggle-console','Ctrl+Alt+C / Ctrl+Backtick','open close events log console'],
    ['Increase Event Console height','console-grow','Ctrl+Alt+W','grow taller resize up'],
    ['Decrease Event Console height / close at minimum','console-shrink','Ctrl+Alt+S','shrink shorter resize down'],
    ['Widen settings panel','panel-widen','Ctrl+Alt+A','move divider left wider'],
    ['Narrow settings panel','panel-narrow','Ctrl+Alt+D','move divider right narrower'],
    ['Refresh configuration values and advanced settings','refresh-config','Ctrl+Alt+R','refresh config values feed advanced settings'],
    ['Open File menu','menu-file','Ctrl+Alt+F','file menu export import refresh capture exit'],
    ['Open Maneuver Sequence Editor','maneuvers','','maneuver maneuvers manuver hardcode obstacle avoidance route crosswalk arduino sequence'],
    ['Open Edit menu','menu-edit','Ctrl+Alt+E','edit menu properties selection'],
    ['Open View menu','menu-view','Ctrl+Alt+V','view menu zoom full screen overlay console panels'],
    ['Open Tools menu','menu-tools','Ctrl+Alt+T','tools select pan freeze live frame'],
    ['Open Help menu','menu-help','Ctrl+Alt+H','help shortcuts guide'],
    ['Select / Edit operational ROI','select','V'],['Pan camera view','pan','H'],['Toggle view lock','view-lock',''],
    ['Keyboard shortcuts','shortcuts','F1'],['Export full configuration','export','Ctrl+Shift+E','download configuration JSON'],
    ['Import full configuration','import','','load configuration JSON'],['Save workspace layout','workspace','Ctrl+S'],
    ['Undo','undo','Ctrl+Z'],['Redo','redo','Ctrl+Y / Ctrl+Shift+Z'],
    ['Fit camera frame','fit','0'],['Zoom in','zoom-in','+'],['Zoom out','zoom-out','−'],
    ['Toggle camera fullscreen','fullscreen','F'],['Toggle ROI overlays','overlays','O'],['Toggle grid','grid','G'],
    ['Toggle crosshair','crosshair','X'],['Use annotation tool','annotate','N'],['Use pixel ruler','ruler','R'],
    ['Show or hide Properties section','properties','','properties inspector'],
    ['Clear selection','clear-selection','','deselect clear current roi'],
    ['Take camera picture','take-picture','','capture still image photograph'],
    ['Exit Stream server','exit-stream','','stop server exit dashboard'],
    ['Freeze camera frame','freeze','','pause live frame'],['Return to live camera','unfreeze','','resume live frame'],
    ['Save workspace profile','profile',''],['Save configuration preset','preset',''],
    ['Capture frame snapshot','snapshot',''],['Refresh runtime diagnostics','health',''],['Refresh server logs','logs',''],
    ['Open encoder map','encoder',''],['Open camera controls','camera',''],
    ['Toggle Robot Motion (RUN_LVL)','toggle-motion','Ctrl+Shift+Space'],
    ['Force Stop (RUN_LVL → STOP)','stop',''],['Resume motion (confirmation)','resume','']
  ];
  const commandList=$('ext_command_list'),settingsList=$('ext_settings_results'),search=$('ext_command_search');
  function paletteResultButtons(){
    return Array.from(document.querySelectorAll('#ext_command_list .palette-command-result,#ext_settings_results .palette-setting-result'));
  }
  function movePaletteResultFocus(event,direction){
    const items=paletteResultButtons();
    if(!items.length)return false;
    const current=items.indexOf(document.activeElement);
    const next=current<0?(direction>0?0:items.length-1):(current+direction+items.length)%items.length;
    event.preventDefault();items[next].focus();return true;
  }
  search.addEventListener('keydown',function(event){
    if(event.key==='ArrowDown'){movePaletteResultFocus(event,1);return;}
    if(event.key==='ArrowUp'){movePaletteResultFocus(event,-1);return;}
    if(event.key==='Enter'&&search.value.trim()){
      const first=paletteResultButtons()[0];
      if(first){event.preventDefault();first.click();}
    }
  });
  const paletteModal=$('ext_command_palette');
  if(paletteModal)paletteModal.addEventListener('keydown',function(event){
    if(event.target===search)return;
    if(event.key==='ArrowDown')movePaletteResultFocus(event,1);
    else if(event.key==='ArrowUp')movePaletteResultFocus(event,-1);
  });
  function renderResults(){
    const query=paletteNormalize(search.value.trim());
    commandList.replaceChildren();settingsList.replaceChildren();
    const matchedCommands=commands.filter(function(entry){return !query||paletteNormalize(entry[0]+' '+entry[2]+' '+(entry[3]||'')).includes(query);});
    matchedCommands.forEach(function(entry){
      const button=document.createElement('button');button.type='button';button.className='palette-command-result';
      const badge=document.createElement('span');badge.className='palette-kind-badge command-kind';badge.textContent='COMMAND';
      const label=document.createElement('span');label.className='palette-result-label';label.textContent=entry[0];
      const shortcut=document.createElement('span');shortcut.className='palette-result-shortcut';shortcut.textContent=entry[2]||'Run';
      const active=document.createElement('span');active.className='palette-active-indicator';active.textContent=isPaletteCommandActive(entry[1])?'✓':'';active.hidden=!isPaletteCommandActive(entry[1]);active.setAttribute('aria-label',active.hidden?'':'Currently active');
      button.append(badge,label,shortcut,active);button.onclick=function(){closeCommandPalette();executeCommand(entry[1]);};commandList.appendChild(button);
    });
    $('ext_command_count').textContent=String(matchedCommands.length);
    if(!query){
      const empty=document.createElement('div');empty.className='palette-empty';empty.textContent='Type a keyword to search setting names, values, and panel options.';settingsList.appendChild(empty);
      $('ext_settings_count').textContent='Search';return;
    }
    const matchedSettings=settingSearchEntries().filter(function(entry){return entry.searchable.includes(query);});
    matchedSettings.sort(function(a,b){
      function exactToken(entry){
        const label=paletteNormalize(entry.label);
        return label===query||label.split(/[^a-z0-9_]+/).includes(query);
      }
      return Number(!exactToken(a))-Number(!exactToken(b))||a.label.localeCompare(b.label);
    });
    matchedSettings.slice(0,60).forEach(function(entry){
      const button=document.createElement('button');button.type='button';button.className='palette-setting-result';
      const badge=document.createElement('span');badge.className='palette-kind-badge '+(entry.kind==='PANEL'?'panel-kind':entry.kind==='OPTION'?'option-kind':'setting-kind');badge.textContent=entry.kind;
      const textBox=document.createElement('span');textBox.className='palette-setting-copy';
      const label=document.createElement('span');label.className='palette-result-label';label.textContent=entry.label;
      const crumb=document.createElement('span');crumb.className='palette-setting-crumb';crumb.textContent=entry.panelTitle;
      textBox.append(label,crumb);button.append(badge,textBox);
      button.onclick=function(){navigateToPaletteSetting(entry);};settingsList.appendChild(button);
    });
    if(!matchedSettings.length){
      const empty=document.createElement('div');empty.className='palette-empty';empty.textContent='No matching settings or panel options.';settingsList.appendChild(empty);
    }
    $('ext_settings_count').textContent=String(matchedSettings.length);
  }
  search.oninput=renderResults;window.refreshStreamCommandPalette=renderResults;renderResults();
}
function openCommandPalette(){
  const modal=$('ext_command_palette');modal.style.display='flex';modal.setAttribute('aria-hidden','false');
  $('ext_command_search').value='';$('ext_command_search').focus();$('ext_command_search').dispatchEvent(new Event('input'));
}
function closeCommandPalette(){
  const modal=$('ext_command_palette');modal.style.display='none';modal.setAttribute('aria-hidden','true');
}
function executeCommand(name){
  const actions={
    'toggle-panels':toggleSettingsPanels,'focus-panels':focusPanelNavigation,
    'toggle-console':function(){if($('console_toggle_btn'))$('console_toggle_btn').click();},
    'console-grow':function(){changeConsoleHeight(1);},'console-shrink':function(){changeConsoleHeight(-1);},
    'panel-widen':function(){adjustSettingsPanelWidth(1);},'panel-narrow':function(){adjustSettingsPanelWidth(-1);},
    'refresh-config':function(){if($('refresh_vals'))$('refresh_vals').click();},
    'menu-file':function(){openTopMenu('file');},'maneuvers':function(){openManeuverConfigDialog();},'menu-edit':function(){openTopMenu('edit');},'menu-view':function(){openTopMenu('view');},'menu-tools':function(){openTopMenu('tools');},'menu-help':function(){openTopMenu('help');},
    'zoom-in':function(){const b=document.querySelector('[data-action="zoom-in"]');if(b)b.click();},
    'zoom-out':function(){const b=document.querySelector('[data-action="zoom-out"]');if(b)b.click();},
    fullscreen:function(){const b=document.querySelector('[data-action="toggle-fullscreen"]');if(b)b.click();},
    properties:function(){const b=document.querySelector('[data-action="properties"]');if(b)b.click();},
    'clear-selection':function(){if($('clear_selection'))$('clear_selection').click();},
    'take-picture':function(){if($('take_picture_btn'))$('take_picture_btn').click();},
    'exit-stream':function(){if(window.openStreamExitDialog)window.openStreamExitDialog();else showToast('Stream exit dialog is unavailable.');},
    freeze:function(){const b=$('freeze_btn');if(b)b.click();},unfreeze:function(){const b=$('unfreeze_btn');if(b)b.click();},
    shortcuts:function(){if(window.openStreamShortcuts)window.openStreamShortcuts();},
    export:exportFullConfig,import:function(){const input=$('ext_config_file');if(input)input.click();else showToast('Full configuration import is unavailable.');},undo:doUndo,redo:doRedo,
    fit:function(){fitWorkspaceView();},overlays:function(){$('ext_overlays').click();},grid:function(){$('ext_grid').click();},crosshair:function(){$('ext_crosshair').click();},
    'view-lock':function(){if(typeof window.setWorkspaceViewLocked==='function')window.setWorkspaceViewLocked(!window.isWorkspaceViewLocked());},
    select:function(){setEditorTool('select');},pan:function(){setEditorTool(editorTool==='pan'?'select':'pan');},
    annotate:function(){setEditorTool(editorTool==='annotate'?'select':'annotate');},ruler:function(){setEditorTool(editorTool==='ruler'?'select':'ruler');},
    snapshot:addFrameSnapshot,workspace:function(){saveWorkspace().then(function(){showToast('Workspace saved');}).catch(function(e){showToast(e.message);});},
    profile:function(){$('ext_editor_panel').open=true;$('ext_profile_name').focus();},
    preset:function(){$('ext_config_panel').open=true;$('ext_preset_name').focus();},
    health:function(){refreshRuntime().then(function(){showToast('Runtime diagnostics refreshed');});},
    logs:refreshServerLogs,
    camera:function(){$('ext_camera_panel').open=true;$('ext_camera_panel').scrollIntoView({behavior:'smooth',block:'nearest'});},
    encoder:function(){if($('ext_encoder_embed').hidden)showToast('Encoder map requires --encoder-map and compatible firmware restart.');else $('ext_encoder_frame').scrollIntoView({behavior:'smooth'});},
    'toggle-motion':toggleMotionSafetyFromKeyboard,
    stop:function(){safetyAction('stop',{skipConfirm:true,source:'command-palette'}).catch(function(e){showToast(e.message);});},
    resume:function(){safetyAction('resume').catch(function(e){showToast(e.message);});}
  };
  if(actions[name])Promise.resolve(actions[name]()).catch(function(err){showToast(err.message||String(err));});
}
function enableReadOnlyState(){
  if(STREAM_CONTROL_ALLOWED)return;
  ['ext_apply_servo_center','ext_apply_hardcode_speed','ext_apply_hardcode_speed_legacy','ext_export_config','ext_import_config','ext_undo','ext_redo','ext_preset_save','ext_preset_apply','ext_preset_delete','ext_history_restore','ext_profile_save','ext_profile_delete','ext_apply_fps','ext_apply_camera','ext_sign_requests_pause','ext_sign_requests_resume','ext_software_stop','ext_software_resume','ext_save_workspace'].forEach(function(id){if($(id))$(id).disabled=true;});
}
