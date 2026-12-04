(function(){
'use strict';

const SETTINGS_CATEGORIES=[
  {id:'workspace',label:'Workspace',short:'WS',description:'Object properties, layer visibility, precision editing, profiles and frame history.',markers:['ext_layers_panel','ext_editor_panel','ext_profiles_bundle_panel','ext_frame_gallery_panel']},
  {id:'camera',label:'Camera',short:'CAM',description:'Camera runtime controls, processing rate, calibration and frame overlays.',markers:['ext_camera_panel']},
  {id:'vision',label:'Vision',short:'VIS',description:'Bird’s-eye view, regions of interest, detector thresholds, preprocessing and vision features.',markers:['use_bev_toggle','lane_roi_mode','inputs_container','lane_threshold','ext_vision_lab_panel','ext_live_features_panel','ext_sign_requests_panel']},
  {id:'appearance',label:'Appearance',short:'UI',description:'Visibility and colors for camera overlays and workspace layers.',markers:['vis_rl']},
  {id:'robot',label:'Robot & Motion',short:'BOT',description:'Arduino command policy, movement speed, maneuver sequences, PID and steering calibration.',markers:['control_notice','ext_motion_config_panel']},
  {id:'runtime',label:'Runtime & Logs',short:'LOG',description:'Runtime health, performance telemetry and Python server logs.',markers:['health_state','ext_runtime_panel','ext_server_logs_panel']},
  {id:'stream',label:'Stream',short:'STR',description:'Camera capture, recording, freeze controls and stream workspace actions.',markers:['take_picture_btn']},
  {id:'console',label:'Console',short:'CON',description:'Centralized Event Console filtering, log behavior and log-management actions.',markers:[]}
];

const CONSOLE_CONTROLS=[
  {id:'console_filter',label:'Filter console messages',description:'Show only matching event, request and Python log entries.',kind:'input'},
  {id:'console_level',label:'Minimum log level',description:'Limit visible console entries by severity.',kind:'select'},
  {id:'console_pause',label:'Pause console updates',description:'Temporarily stop new entries from being rendered.',kind:'checkbox'},
  {id:'console_autoscroll',label:'Automatically scroll to newest entries',description:'Keep the latest log entry in view.',kind:'checkbox'},
  {id:'console_export_btn',label:'Export console logs',description:'Download the current workspace event, request and Python log history.',kind:'action'},
  {id:'console_clear_btn',label:'Clear console history',description:'Clear the currently retained workspace console history.',kind:'action'}
];

const $=function(id){return document.getElementById(id);};
const movedNodes=[];
let settingsIsOpen=false;
let openerToRestore=null;

function panelHasMarker(panel,id){
  return panel.id===id || !!panel.querySelector('#'+id);
}

function categoryForPanel(panel){
  if(panel.classList.contains('properties-panel'))return 'workspace';
  // Stream Controls is the parent of several independent setting panels.
  // Classify that wrapper by its own actions before inspecting descendants.
  if(panelHasMarker(panel,'take_picture_btn'))return 'stream';
  for(const category of SETTINGS_CATEGORIES){
    if(category.id==='console')continue;
    if(category.markers.some(function(id){return panelHasMarker(panel,id);}))return category.id;
  }
  return 'stream';
}

function rememberAndMove(node,target){
  if(!node||!node.parentNode||!target)return false;
  const marker=document.createComment('settings-center-position');
  node.parentNode.insertBefore(marker,node);
  movedNodes.push({node:node,marker:marker});
  target.appendChild(node);
  return true;
}

function restoreMovedNodes(){
  for(let index=movedNodes.length-1;index>=0;index-=1){
    const entry=movedNodes[index];
    if(entry.marker.parentNode){
      entry.marker.parentNode.insertBefore(entry.node,entry.marker);
      entry.marker.parentNode.removeChild(entry.marker);
    }
  }
  movedNodes.length=0;
}

function createCategoryShell(category,navigation,pages){
  const button=document.createElement('button');
  button.type='button';
  button.className='settings-center-nav-item';
  button.dataset.settingsCategory=category.id;
  button.setAttribute('aria-controls','stream_settings_page_'+category.id);
  button.setAttribute('aria-current','false');

  const icon=document.createElement('span');
  icon.className='settings-center-nav-icon';
  icon.setAttribute('aria-hidden','true');
  icon.textContent=category.short;
  const label=document.createElement('span');
  label.className='settings-center-nav-label';
  label.textContent=category.label;
  const count=document.createElement('span');
  count.className='settings-center-nav-count';
  count.dataset.settingsCount=category.id;
  count.textContent='0';
  button.append(icon,label,count);
  navigation.appendChild(button);

  const page=document.createElement('section');
  page.className='settings-center-page';
  page.id='stream_settings_page_'+category.id;
  page.dataset.settingsPage=category.id;
  page.setAttribute('aria-label',category.label);
  const stack=document.createElement('div');
  stack.className='settings-center-panel-stack';
  page.appendChild(stack);
  pages.appendChild(page);
  return {button:button,page:page,stack:stack,count:count};
}

function createConsoleControls(host){
  const section=document.createElement('section');
  section.className='settings-center-console-block';
  const heading=document.createElement('h3');
  heading.textContent='Event Console preferences';
  const description=document.createElement('p');
  description.textContent='These controls configure the Events, Requests and Python Log views. The console tabs and Arduino command composer remain in the Event Console.';
  const grid=document.createElement('div');
  grid.className='settings-center-console-controls';
  section.append(heading,description,grid);
  host.appendChild(section);

  let count=0;
  CONSOLE_CONTROLS.forEach(function(spec){
    const control=$(spec.id);
    if(!control)return;
    let node=control;
    if(spec.kind==='checkbox'){
      const wrappingLabel=control.closest('label');
      if(wrappingLabel)node=wrappingLabel;
    }
    const field=document.createElement('div');
    field.className='settings-center-console-field';
    const title=document.createElement('span');
    title.textContent=spec.label;
    const hint=document.createElement('small');
    hint.textContent=spec.description;

    rememberAndMove(node,field);
    if(spec.kind==='checkbox'){
      node.classList.add('settings-center-checkbox-control');
      field.appendChild(node);
      field.insertBefore(hint,field.firstChild);
      field.insertBefore(title,hint);
    }else{
      field.insertBefore(title,node);
      field.insertBefore(hint,node);
    }
    grid.appendChild(field);
    count+=1;
  });

  const actions=document.createElement('div');
  actions.className='settings-center-console-actions';
  const actionFields=Array.from(grid.querySelectorAll('.settings-center-console-field')).filter(function(field){
    return !!field.querySelector('#console_export_btn,#console_clear_btn');
  });
  actionFields.forEach(function(field){actions.appendChild(field);});
  if(actions.children.length)host.appendChild(actions);
  return count;
}

function activateCategory(categoryId){
  const category=SETTINGS_CATEGORIES.find(function(item){return item.id===categoryId;});
  if(!category)return;
  document.querySelectorAll('.settings-center-nav-item').forEach(function(button){
    const active=button.dataset.settingsCategory===categoryId;
    button.setAttribute('aria-current',active?'page':'false');
  });
  document.querySelectorAll('.settings-center-page').forEach(function(page){
    page.classList.toggle('is-active',page.dataset.settingsPage===categoryId);
  });
  const title=$('stream_settings_category_title');
  const description=$('stream_settings_category_description');
  if(title)title.textContent=category.label;
  if(description)description.textContent=category.description;
}

function prepareSettingsPages(){
  const navigation=$('stream_settings_navigation');
  const pages=$('stream_settings_pages');
  const rightPanel=document.querySelector('.right-panel');
  if(!navigation||!pages||!rightPanel)return false;
  navigation.replaceChildren();
  pages.replaceChildren();
  movedNodes.length=0;

  const hosts=new Map();
  SETTINGS_CATEGORIES.forEach(function(category){
    hosts.set(category.id,createCategoryShell(category,navigation,pages));
  });

  const panelNodes=Array.from(rightPanel.querySelectorAll('details.dock-panel'));
  const counts={};
  SETTINGS_CATEGORIES.forEach(function(category){counts[category.id]=0;});
  panelNodes.forEach(function(panel){
    const categoryId=categoryForPanel(panel);
    const host=hosts.get(categoryId)||hosts.get('stream');
    rememberAndMove(panel,host.stack);
    panel.dataset.settingsCenterCategory=host.page.dataset.settingsPage;
    counts[host.page.dataset.settingsPage]+=1;
  });

  const consoleHost=hosts.get('console');
  const consoleCount=createConsoleControls(consoleHost.stack);
  counts.console+=consoleCount;

  SETTINGS_CATEGORIES.forEach(function(category){
    const host=hosts.get(category.id);
    host.count.textContent=String(counts[category.id]);
    host.button.addEventListener('click',function(){activateCategory(category.id);});
    if(!host.stack.children.length){
      const empty=document.createElement('div');
      empty.className='settings-center-empty';
      empty.textContent='No settings are currently available in this category.';
      host.stack.appendChild(empty);
    }
  });

  activateCategory('workspace');
  return true;
}

function openSettingsCenter(){
  const overlay=$('stream_settings_center');
  if(!overlay||settingsIsOpen)return;
  const rightPanel=document.querySelector('.right-panel');
  if(!rightPanel)return;
  openerToRestore=document.activeElement instanceof HTMLElement?document.activeElement:null;
  if(!prepareSettingsPages()){
    openerToRestore=null;
    return;
  }
  const mode=String((window.STREAM_BOOTSTRAP&&window.STREAM_BOOTSTRAP.mode)||'city').toUpperCase();
  const modeLabel=$('stream_settings_mode');
  if(modeLabel)modeLabel.textContent=mode+' MODE';
  overlay.hidden=false;
  overlay.classList.add('is-open');
  overlay.setAttribute('aria-hidden','false');
  settingsIsOpen=true;
  const close=$('stream_settings_close');
  if(close)close.focus();
}

function closeSettingsCenter(){
  const overlay=$('stream_settings_center');
  if(!overlay||!settingsIsOpen)return;
  restoreMovedNodes();
  document.querySelectorAll('[data-settings-center-category]').forEach(function(panel){
    panel.removeAttribute('data-settings-center-category');
  });
  overlay.classList.remove('is-open');
  overlay.hidden=true;
  overlay.setAttribute('aria-hidden','true');
  settingsIsOpen=false;
  const target=openerToRestore;
  openerToRestore=null;
  if(target&&target.isConnected&&typeof target.focus==='function'){
    try{target.focus({preventScroll:true});}catch(_error){target.focus();}
  }
}

function initializeSettingsCenter(){
  const openButton=$('open-settings-center');
  const closeButton=$('stream_settings_close');
  const doneButton=$('stream_settings_done');
  const overlay=$('stream_settings_center');
  if(!openButton||!closeButton||!doneButton||!overlay)return;
  openButton.addEventListener('click',openSettingsCenter);
  closeButton.addEventListener('click',closeSettingsCenter);
  doneButton.addEventListener('click',closeSettingsCenter);
  document.addEventListener('keydown',function(event){
    if(!settingsIsOpen||event.key!=='Escape')return;
    const otherModalOpen=Array.from(document.querySelectorAll('.settings-modal.is-open,.shortcut-modal.is-open')).some(function(modal){
      return modal.id!=='stream_settings_center';
    });
    const palette=$('ext_command_palette');
    if(otherModalOpen||(palette&&getComputedStyle(palette).display!=='none'))return;
    event.preventDefault();
    closeSettingsCenter();
  });
}

if(document.readyState==='loading'){
  document.addEventListener('DOMContentLoaded',initializeSettingsCenter,{once:true});
}else{
  initializeSettingsCenter();
}
})();
