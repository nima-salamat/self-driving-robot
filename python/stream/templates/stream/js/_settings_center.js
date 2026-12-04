(function(){
'use strict';
const CATEGORIES=[
 {id:'lane',label:'Lane & Crosswalk Detection',description:'Choose and tune the lane and crosswalk detection systems.'},
 {id:'tracking',label:'Line Tracking',description:'Configure temporal line identity and reacquisition between processed frames.'},
 {id:'signs',label:'Signs & Tags',description:'Configure traffic-sign and AprilTag filtering and recognition thresholds.'},
 {id:'motion',label:'Motion & Steering',description:'Configure motor speed and steering calibration. Use the header shortcuts for PID tuning and maneuver routes.'}
];
const TERMS={
 wb_detector:'algorithm model pipeline classical hough blsf beta machine learning ml lane detection type',
 wb_lane_method:'sobel legacy canny edge gradient hough method',
 wb_lane_threshold:'lane threshold pixel gradient sobel legacy hough',
 wb_hough_threshold:'hough vote threshold lines accumulator',
 wb_hough_min_len:'hough min minimum line length segment',
 wb_hough_gap:'hough max maximum line gap segment',
 wb_hough_blur:'blur gaussian kernel preprocessing smoothing',
 wb_hough_morph:'morphological close mask morphology',
 wb_hall_tracking_enabled:'hall matching temporal line tracking identity',
 wb_hall_tracking_max_missed:'hall lost missed frames timeout',
 wb_hall_tracking_reacquire_frames:'hall reacquire recovery valid frames',
 wb_sign_area_enabled:'sign filter box area minimum size stop recognition',
 wb_sign_targets:'sign labels target classes stop traffic',
 wb_sign_min_area:'minimum detector box area pixel threshold',
 cross_thresh:'crosswalk threshold pixel sensitivity detection',
 crosswalk_sleep:'crosswalk wait delay sleep seconds',
 crosswalk_thresh_spend:'crosswalk cooldown rediscovery interval',
 ext_motion_speed:'speed motor pwm throttle driving',
 ext_motion_hardcode_speed:'hardcode speed maneuver sequence default pwm step vehicle',
 ext_servo_center:'servo center steering calibration straight',
 ext_pid_settings_open:'pid controller proportional integral derivative kp ki kd output limits',
 ext_crosswalk_hardcode_open:'maneuver crosswalk obstacle route sequence arduino'
};
const $=function(id){return document.getElementById(id);};
let isOpen=false,opener=null,searchIndex=[];
const dirtyGroups=new Set();
const TRACKED_CONTROL_SELECTOR='input:not([type="hidden"]),select,textarea';
function trackedSettingsControls(){
 const selectors=['#stream_settings_center','#ext_pid_settings_dialog','#ext_maneuver_settings_dialog','#ext_motion_config_panel'];
 const found=new Set();
 selectors.forEach(function(selector){
  const root=$(selector);
  if(root)root.querySelectorAll(TRACKED_CONTROL_SELECTOR).forEach(function(control){found.add(control);});
 });
 return Array.from(found);
}
function settingsDirtyGroup(control){
 if(!control)return null;
 // HARDCODE_SPEED is one persisted setting displayed in three different panels.
 if(control.id==='maneuver_hardcode_speed'||control.id==='ext_motion_hardcode_speed'||control.id==='ext_motion_hardcode_speed_legacy')return 'motion-hardcode';
 const page=control.closest&&control.closest('[data-settings-page]');
 if(page){
  if(page.dataset.settingsPage==='motion'){
   if(control.id==='ext_motion_speed')return 'motion-speed';
   if(control.id==='ext_servo_center')return 'motion-servo';
   return null;
  }
  if(page.dataset.settingsPage==='lane'&&control.closest('[data-settings-group="crosswalk"]'))return 'crosswalk';
  if(page.dataset.settingsPage==='tracking')return 'tracking';
  if(page.dataset.settingsPage==='signs')return control.id&&control.id.indexOf('wb_sign_')===0?'sign-vision':'signs';
  return 'perception';
 }
 if(control.closest&&control.closest('#ext_pid_settings_dialog'))return 'pid';
 if(control.closest&&control.closest('#ext_maneuver_settings_dialog'))return 'maneuver';
 if(control.closest&&control.closest('#ext_motion_config_panel'))return 'motion-hardcode';
 return null;
}
function controlSnapshot(control){
 if(control.type==='checkbox'||control.type==='radio')return !!control.checked;
 if(control.tagName==='SELECT'&&control.multiple)return Array.from(control.selectedOptions).map(function(option){return option.value;});
 if(control.type==='number'||control.type==='range'){
  if(control.value==='')return '';
  const number=Number(control.value);return Number.isFinite(number)?number:control.value;
 }
 return String(control.value==null?'':control.value);
}
function snapshotEqual(a,b){
 if(Array.isArray(a)||Array.isArray(b))return Array.isArray(a)&&Array.isArray(b)&&a.length===b.length&&a.every(function(value,index){return value===b[index];});
 return Object.is(a,b);
}
function controlLabelElement(control){
 if(control.labels&&control.labels.length)return control.labels[0];
 return control.closest?control.closest('label'):null;
}
function paintControlChange(control){
 const label=controlLabelElement(control);
 if(label)label.classList.add('settings-field-trackable');
 const hasBaseline=!!control.__robotSettingsBaselineReady;
 const modified=!!control.__robotSettingsForceModified
  ||(hasBaseline&&!snapshotEqual(controlSnapshot(control),control.__robotSettingsSavedValue));
 if(label)label.classList.toggle('settings-field-modified',modified);
 control.classList.toggle('settings-field-modified-control',modified);
 control.setAttribute('data-settings-modified',modified?'true':'false');
 return modified;
}
function updateSaveState(){
 const badge=$('stream_settings_save_state');if(!badge)return;
 const dirty=dirtyGroups.size>0;
 badge.textContent=dirty?'Unsaved':'Saved';
 badge.dataset.state=dirty?'unsaved':'saved';
 badge.classList.toggle('is-unsaved',dirty);
 badge.title=dirty?'One or more settings differ from their last saved values.':'All tracked settings match their last saved values.';
}
function refreshSettingsDirtyState(){
 dirtyGroups.clear();
 trackedSettingsControls().forEach(function(control){
  const group=settingsDirtyGroup(control);if(!group)return;
  if(paintControlChange(control))dirtyGroups.add(group);
 });
 updateSaveState();
}
function captureRobotSettingsSavedValues(group,force){
 const groups=Array.isArray(group)?group:(group?[group]:null);
 trackedSettingsControls().forEach(function(control){
  const currentGroup=settingsDirtyGroup(control);
  if(groups&&groups.indexOf(currentGroup)<0)return;
  if(force||(!control.__robotSettingsBaselineReady&&!control.__robotSettingsForceModified)){
   control.__robotSettingsSavedValue=controlSnapshot(control);
   control.__robotSettingsBaselineReady=true;
   control.__robotSettingsForceModified=false;
  }
 });
 refreshSettingsDirtyState();
}
function markSettingsDirty(){refreshSettingsDirtyState();}
function markSettingsSaved(group){
 if(!group)return;
 trackedSettingsControls().forEach(function(control){
  if(settingsDirtyGroup(control)!==group)return;
  control.__robotSettingsSavedValue=controlSnapshot(control);
  control.__robotSettingsBaselineReady=true;
  control.__robotSettingsForceModified=false;
 });
 refreshSettingsDirtyState();
}
function getRobotSettingsDrafts(skipGroups){
 const skipped=Array.isArray(skipGroups)?skipGroups:[];
 return trackedSettingsControls().reduce(function(drafts,control){
  const group=settingsDirtyGroup(control);
  if(!group||skipped.indexOf(group)>=0)return drafts;
  const modified=!!control.__robotSettingsForceModified
   ||(control.__robotSettingsBaselineReady&&!snapshotEqual(controlSnapshot(control),control.__robotSettingsSavedValue));
  if(modified)drafts.push({control:control,value:controlSnapshot(control)});
  return drafts;
 },[]);
}
function restoreRobotSettingsDrafts(drafts){
 (drafts||[]).forEach(function(entry){
  const control=entry&&entry.control;if(!control||!control.isConnected)return;
  const value=entry.value;
  if(control.type==='checkbox'||control.type==='radio')control.checked=!!value;
  else if(control.tagName==='SELECT'&&control.multiple){
   Array.from(control.options).forEach(function(option){option.selected=Array.isArray(value)&&value.indexOf(option.value)>=0;});
  }else control.value=value==null?'':String(value);
 });
}
function trackSettingsEdit(event){
 const control=event.target;
 if(!control||!control.matches||!control.matches(TRACKED_CONTROL_SELECTOR))return;
 if(!settingsDirtyGroup(control))return;
 refreshSettingsDirtyState();
}
function installSettingsDirtyTracking(root){
 // Capture phase + document delegation also sees newly-created inputs in the Maneuver editor.
 document.addEventListener('input',trackSettingsEdit,true);
 document.addEventListener('change',trackSettingsEdit,true);
 captureRobotSettingsSavedValues(null,false);
}
function normalize(value){const raw=String(value==null?'':value);return (typeof raw.normalize==='function'?raw.normalize('NFKC'):raw).toLocaleLowerCase().replace(/[_-]+/g,' ').replace(/\s+/g,' ').trim();}
function categorySpec(id){return CATEGORIES.find(function(category){return category.id===id;})||CATEGORIES[0];}
function categoryFor(node){const page=node&&node.closest?node.closest('[data-settings-page]'):null;return page?page.dataset.settingsPage:'lane';}
function controlLabel(control){
 if(control.matches('button'))return control.textContent.replace(/\s+/g,' ').trim()||control.title||control.id;
 const labels=control.labels?Array.from(control.labels):[];
 if(labels.length)return labels.map(function(label){return label.textContent.replace(/\s+/g,' ').trim();}).join(' ').trim();
 const wrapper=control.closest('label');if(wrapper)return wrapper.textContent.replace(/\s+/g,' ').trim();
 return control.getAttribute('aria-label')||control.title||control.placeholder||control.name||control.id;
}
function controlIsHidden(control){return !!control.closest('[hidden]');}
function buildSearchIndex(){
 const root=$('stream_settings_center');if(!root)return [];
 const controls=Array.from(root.querySelectorAll('input:not([type="hidden"]),select,textarea,button[data-settings-searchable]'));
 const entries=[];
 controls.forEach(function(control){
  if(controlIsHidden(control)||control.disabled)return;
  const label=controlLabel(control);if(!label||label.length<2)return;
  const category=categoryFor(control),card=control.closest('.robot-settings-card');
  const cardTitle=card&&card.querySelector('h3')?card.querySelector('h3').textContent:'';
  const extra=[TERMS[control.id],control.dataset.settingsSearchTerms,control.id,control.name,control.placeholder,control.title,cardTitle].filter(Boolean).join(' ');
  const value=control.matches('input[type="checkbox"]')?(control.checked?'Enabled':'Disabled'):control.matches('select')?(control.selectedOptions[0]?control.selectedOptions[0].textContent:''):control.matches('button')?'':control.value;
  entries.push({label,category,categoryLabel:categorySpec(category).label,cardTitle,control,optionValue:null,value,searchable:normalize(label+' '+extra+' '+value+' '+categorySpec(category).label)});
  if(control.matches('select'))Array.from(control.options).forEach(function(option){
   if(option.disabled||!option.value)return;
   entries.push({label:label+' · '+option.textContent.trim(),category,categoryLabel:categorySpec(category).label,cardTitle,control,optionValue:option.value,value:'',searchable:normalize(label+' '+option.textContent+' '+extra+' '+categorySpec(category).label)});
  });
 });
 return entries;
}
function updateCategoryCounts(){
 const root=$('stream_settings_center');if(!root)return;
 const counts={lane:0,tracking:0,signs:0,motion:0};
 root.querySelectorAll('input:not([type="hidden"]),select,textarea,button[data-settings-searchable]').forEach(function(control){
  if(controlIsHidden(control)||control.disabled)return;
  const id=categoryFor(control);if(Object.prototype.hasOwnProperty.call(counts,id))counts[id]+=1;
 });
 Object.keys(counts).forEach(function(id){const node=root.querySelector('[data-settings-count="'+id+'"]');if(node)node.textContent=String(counts[id]);});
}
function activateCategory(id){
 const category=categorySpec(id);
 document.querySelectorAll('.settings-center-nav-item').forEach(function(button){button.setAttribute('aria-current',button.dataset.settingsCategory===category.id?'page':'false');});
 document.querySelectorAll('.robot-settings-page').forEach(function(page){page.classList.toggle('is-active',page.dataset.settingsPage===category.id);});
 const title=$('stream_settings_category_title'),description=$('stream_settings_category_description');
 if(title)title.textContent=category.label;if(description)description.textContent=category.description;
 const main=document.querySelector('.settings-center-main');if(main)main.scrollTop=0;
 updateCategoryCounts();searchIndex=buildSearchIndex();
}
function renderSearchResults(){
 const input=$('stream_settings_search'),host=$('stream_settings_search_results');if(!input||!host)return;
 const query=normalize(input.value);host.replaceChildren();
 if(!query){host.hidden=true;input.setAttribute('aria-expanded','false');return;}
 searchIndex=buildSearchIndex();
 const matches=searchIndex.filter(function(entry){return entry.searchable.includes(query);}).slice(0,40);
 if(!matches.length){const empty=document.createElement('div');empty.className='settings-search-empty';empty.textContent='No robot settings match “'+input.value.trim()+'”.';host.appendChild(empty);}
 else matches.forEach(function(entry){
  const button=document.createElement('button');button.type='button';button.className='settings-search-result';button.setAttribute('role','option');
  const glyph=document.createElement('span');glyph.className='settings-search-result-glyph';glyph.textContent=entry.category==='lane'?'LN':entry.category==='tracking'?'TR':entry.category==='signs'?'SG':'MT';
  const copy=document.createElement('span');copy.className='settings-search-result-copy';const title=document.createElement('strong');title.textContent=entry.label;const crumb=document.createElement('small');crumb.textContent=entry.categoryLabel+(entry.cardTitle?' · '+entry.cardTitle:'');copy.append(title,crumb);
  const value=document.createElement('span');value.className='settings-search-result-value';value.textContent=entry.value||(entry.optionValue!==null?'Select':'Open');button.append(glyph,copy,value);
  button.addEventListener('click',function(){
   activateCategory(entry.category);
   if(entry.optionValue!==null){entry.control.value=entry.optionValue;entry.control.dispatchEvent(new Event('change',{bubbles:true}));}
   input.value='';renderSearchResults();
   requestAnimationFrame(function(){
    const control=entry.control;if(!control||!control.isConnected)return;
    if(control.dataset.settingsSearchAction==='activate'){control.click();return;}
    control.scrollIntoView({behavior:'smooth',block:'center',inline:'nearest'});
    if(!control.disabled&&typeof control.focus==='function'){try{control.focus({preventScroll:true});}catch(_error){control.focus();}}
    control.classList.remove('settings-search-highlight');void control.offsetWidth;control.classList.add('settings-search-highlight');
    window.setTimeout(function(){control.classList.remove('settings-search-highlight');},1400);
   });
  });host.appendChild(button);
 });
 host.hidden=false;input.setAttribute('aria-expanded','true');
}
function openSettingsCenter(){
 const overlay=$('stream_settings_center');if(!overlay||isOpen)return;
 opener=document.activeElement instanceof HTMLElement?document.activeElement:null;
 const mode=String((window.STREAM_BOOTSTRAP&&window.STREAM_BOOTSTRAP.mode)||'city').toUpperCase();
 const modeLabel=$('stream_settings_mode');if(modeLabel)modeLabel.textContent=mode+' MODE';
 overlay.hidden=false;overlay.classList.add('is-open');overlay.setAttribute('aria-hidden','false');isOpen=true;
 captureRobotSettingsSavedValues(null,false);
 if(typeof window.pauseStreamDashboardForSettings==='function')window.pauseStreamDashboardForSettings();
 if(typeof window.setRobotSettingsPanelVisible==='function')window.setRobotSettingsPanelVisible(true);
 const search=$('stream_settings_search');if(search){search.value='';renderSearchResults();}
 activateCategory('lane');updateCategoryCounts();
}
function closeSettingsCenter(){
 const overlay=$('stream_settings_center');if(!overlay||!isOpen)return;
 overlay.classList.remove('is-open');overlay.hidden=true;overlay.setAttribute('aria-hidden','true');isOpen=false;
 if(typeof window.resumeStreamDashboardForSettings==='function')window.resumeStreamDashboardForSettings();
 if(typeof window.setRobotSettingsPanelVisible==='function')window.setRobotSettingsPanelVisible(false);
 const host=$('stream_settings_search_results');if(host){host.hidden=true;host.replaceChildren();}
 const input=$('stream_settings_search');if(input){input.value='';input.setAttribute('aria-expanded','false');}
 const target=opener;opener=null;
 if(target&&target.isConnected&&typeof target.focus==='function'){try{target.focus({preventScroll:true});}catch(_error){target.focus();}}
}
function focusSettingsSearch(){if(!isOpen)return false;const input=$('stream_settings_search');if(!input)return false;input.focus();input.select();return true;}
function handleSettingsEscape(){
 if(!isOpen)return false;
 const childModalOpen=Array.from(document.querySelectorAll('.settings-modal.is-open,.shortcut-modal.is-open')).length>0;
 if(childModalOpen)return false;
 const commandPalette=$('ext_command_palette');
 if(commandPalette&&commandPalette.style.display==='flex')return false;
 const input=$('stream_settings_search');
 if(input&&input.value.trim()){input.value='';renderSearchResults();input.focus();return true;}
 closeSettingsCenter();return true;
}
function initialize(){
 const root=$('stream_settings_center'),openButton=$('open-settings-center'),closeButton=$('stream_settings_close'),doneButton=$('stream_settings_done'),search=$('stream_settings_search');
 if(!root||!openButton||!closeButton||!doneButton||!search)return;
 installSettingsDirtyTracking(root);updateSaveState();
 window.markRobotSettingsDirty=markSettingsDirty;
 window.markRobotSettingsSaved=markSettingsSaved;
 window.captureRobotSettingsSavedValues=captureRobotSettingsSavedValues;
 window.refreshRobotSettingsDirtyState=refreshSettingsDirtyState;
 window.getRobotSettingsDrafts=getRobotSettingsDrafts;
 window.restoreRobotSettingsDrafts=restoreRobotSettingsDrafts;
 openButton.addEventListener('click',openSettingsCenter);closeButton.addEventListener('click',closeSettingsCenter);doneButton.addEventListener('click',closeSettingsCenter);
 root.querySelectorAll('.settings-center-nav-item').forEach(function(button){button.addEventListener('click',function(){activateCategory(button.dataset.settingsCategory);});});
 search.addEventListener('input',renderSearchResults);
 search.addEventListener('keydown',function(event){if(event.key==='ArrowDown'){const first=$('stream_settings_search_results')&&$('stream_settings_search_results').querySelector('.settings-search-result');if(first){event.preventDefault();first.focus();}}});
 const pipeline=$('wb_detector');if(pipeline)pipeline.addEventListener('change',function(){window.setTimeout(function(){updateCategoryCounts();searchIndex=buildSearchIndex();renderSearchResults();},0);});
 window.isStreamSettingsCenterOpen=function(){return isOpen;};window.focusStreamSettingsSearch=focusSettingsSearch;window.handleStreamSettingsEscape=handleSettingsEscape;window.openRobotSettingsCenter=openSettingsCenter;
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',initialize,{once:true});else initialize();
})();
