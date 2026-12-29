(function(){
'use strict';
const CATEGORIES=[
 {id:'lane',label:'Lane & Crosswalk Detection',description:'Choose and tune the lane and crosswalk detection systems.'},
 {id:'tracking',label:'Line Tracking',description:'Configure temporal line identity and reacquisition between processed frames.'},
 {id:'signs',label:'Signs & Tags',description:'Configure traffic-sign and AprilTag filtering and recognition thresholds.'},
 {id:'motion',label:'Motion & Steering',description:'Normal motor speed and servo calibration require STOP; hardcode speed only sets the default for new route steps. PID and maneuver routes have separate editors.'},
 {id:'safety',label:'Safety Systems',description:'Enable or disable optional lane, perception, obstacle and hardware safety policies for this mode.'},
 {id:'runtime',label:'Runtime & Execution',description:'Select worker execution backends and inspect active runtime health. Saved backend changes require a restart.'}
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
 wb_sign_detector_method:'traffic sign detector recognition model SVM YOLO',
 wb_svm_temporal_tracking_enabled:'SVM temporal multi frame object tracking confirmation persistence debounce',
 yolo_confidence_threshold:'YOLO confidence score threshold minimum detection probability 0 to 1',
 svm_rejection_threshold:'SVM open set rejection distance envelope multiplier sensitivity strict permissive',
 cross_thresh:'crosswalk threshold pixel sensitivity detection',
 crosswalk_sleep:'crosswalk wait delay sleep seconds',
 crosswalk_thresh_spend:'crosswalk cooldown rediscovery interval',
 crosswalk_vertical_min_lines:'crosswalk vertical minimum line segments count',
 crosswalk_horizontal_min_lines:'crosswalk horizontal minimum line segments count',
 crosswalk_horizontal_angle:'crosswalk horizontal angle tolerance',
 crosswalk_vertical_angle:'crosswalk vertical angle tolerance',
 crosswalk_min_line_ratio:'crosswalk minimum line length ratio',
 crosswalk_min_line_px:'crosswalk minimum line length pixels',
 crosswalk_bottom_ratio:'crosswalk lowest stripe bottom position distance',
 crosswalk_canny_low:'crosswalk canny low threshold',
 crosswalk_canny_high:'crosswalk canny high threshold',
 crosswalk_hough_threshold:'crosswalk hough vote threshold',
 crosswalk_hough_min_line:'crosswalk hough minimum segment length',
 crosswalk_hough_max_gap:'crosswalk hough maximum segment gap',
 crosswalk_old_method:'crosswalk legacy lsd or hough detector method',
 ext_motion_speed:'speed motor pwm throttle driving',
 ext_lane_loss_recovery_enabled:'lane lost loss missing lines encoder pulse recovery enable disable hardcode distinction',
 ext_lane_loss_recovery_pulses:'lane loss recovery distance encoder pulse count target x pulses',
 ext_lane_loss_recovery_speed:'lane loss recovery speed motor pwm throttle',
 ext_lane_loss_recovery_no_progress:'encoder no progress stalled timeout watchdog recovery',
 ext_lane_loss_recovery_max_duration:'lane recovery maximum duration emergency timeout watchdog',
 ext_city_lane_safety_stop_enabled:'city lane loss strict safe stop auto resume guard',
 ext_race_lane_safety_stop_enabled:'race lane loss strict safe stop auto resume guard',
 ext_confidence_aware_enabled:'confidence aware perception quality speed limiter stop threshold',
 ext_confidence_slow_threshold:'confidence slow threshold reduce speed confidence score',
 ext_confidence_stop_threshold:'confidence stop threshold perception score safe stop',
 ext_adaptive_obstacle_avoidance_enabled:'adaptive obstacle avoidance planner odometry encoder lane change race',
 ext_adaptive_trigger_distance:'adaptive obstacle trigger assessment distance range centimeters',
 ext_adaptive_stop_distance:'adaptive obstacle emergency stop firmware distance cm',
 ext_adaptive_lane_width:'adaptive obstacle measured lane width corridor cm geometry',
 ext_adaptive_robot_width:'adaptive obstacle measured robot width cm vehicle size',
 ext_adaptive_clearance:'adaptive obstacle required side clearance margin cm',
 ext_adaptive_pulse_distance:'adaptive odometry measured encoder pulse travel distance calibration cm',
 ext_adaptive_wheelbase:'adaptive odometry measured wheelbase axle distance calibration cm',
 ext_adaptive_road_angle_min:'adaptive steering calibration road wheel angle negative servo minimum',
 ext_adaptive_road_angle_max:'adaptive steering calibration road wheel angle positive servo maximum',
 ext_city_front_sensor_guard_enabled:'front ultrasonic sensor safety obstacle range echo interlock enabled disabled city',
 ext_race_front_sensor_guard_enabled:'front ultrasonic sensor safety obstacle range echo interlock enabled disabled race',
 ext_reverse_braking_enabled:'reverse braking brake counter torque opposite direction negative pwm stop motor forward backward reverse rpm experimental',
 ext_motion_hardcode_speed:'hardcode speed maneuver sequence default pwm step vehicle',
 ext_servo_center:'servo center steering calibration straight',
 ext_servo_direction:'servo direction steering invert reverse left to right right to left LTR RTL',
 ext_lane_tune_frame_age:'lane camera frame age stale freshness timeout',
 ext_lane_tune_loss_grace:'lane dropout loss grace timeout temporary missing line',
 ext_lane_tune_single_factor:'one boundary single lane reduced speed pwm factor',
 ext_lane_tune_loss_factor:'lane loss temporary dropout reduced speed pwm factor',
 ext_lane_tune_recovery_step:'lane recovery pwm ramp increment gradual speed per fresh frame',
 ext_lane_tune_resume_full:'lane reacquire resume full pair confirmation frame count',
 ext_lane_tune_resume_single:'lane reacquire resume one boundary confirmation frame count',
 ext_lane_tune_startup_floor:'lane reacquire startup speed floor initial pwm',
 ext_pid_settings_open:'pid controller proportional integral derivative kp ki kd output limits',
 ext_crosswalk_hardcode_open:'maneuver crosswalk obstacle route sequence arduino',
 runtime_camera_backend:'camera capture backend in process process isolation shared memory',
 runtime_sign_backend:'traffic sign detector thread process inference backend',
 runtime_sign_threads:'onnx intra op cpu thread budget',
 runtime_refresh_status:'refresh active worker health process thread status'
};
const $=function(id){return document.getElementById(id);};
let isOpen=false,opener=null,searchIndex=[];
let settingsHistoryEntryPushed=false;
const dirtyGroups=new Set();
const CATEGORY_ROUTE_SLUGS={
 lane:'lane-crosswalk',tracking:'line-tracking',signs:'signs-tags',
 motion:'motion-steering',safety:'safety-systems',runtime:'runtime-execution'
};
const CATEGORY_GROUPS={
 lane:['perception','crosswalk'],
 tracking:['tracking'],
 signs:['signs','sign-vision'],
 motion:['motion-speed','motion-hardcode','motion-servo','pid','maneuver'],
 safety:['safety-lane-tuning','safety-lane-policy','safety-confidence','safety-adaptive','safety-front-sensor','safety-reverse-braking','safety-lane-loss'],
 runtime:['runtime']
};
let settingsBaselineReady=false;
const TRACKED_CONTROL_SELECTOR='input:not([type="hidden"]),select,textarea';
const SETTINGS_GROUP_BY_ID={
 wb_detector:'perception',wb_lane_method:'perception',wb_lane_threshold:'perception',
 wb_hough_threshold:'perception',wb_hough_min_len:'perception',wb_hough_gap:'perception',
 wb_hough_blur:'perception',wb_hough_morph:'perception',
 wb_hall_tracking_enabled:'tracking',wb_hall_tracking_max_missed:'tracking',wb_hall_tracking_reacquire_frames:'tracking',
 wb_sign_area_enabled:'sign-vision',wb_sign_targets:'sign-vision',wb_sign_min_area:'sign-vision',
 wb_sign_detector_method:'sign-vision',wb_svm_temporal_tracking_enabled:'sign-vision',
 yolo_confidence_threshold:'signs',svm_rejection_threshold:'signs',
 ext_motion_speed:'motion-speed',ext_motion_hardcode_speed:'motion-hardcode',
 ext_servo_center:'motion-servo',ext_servo_direction:'motion-servo',
 pid_kp:'pid',pid_ki:'pid',pid_kd:'pid',pid_kt:'pid',
 pid_min_dt:'pid',pid_max_dt:'pid',pid_derivative_filter:'pid',
 pid_output_min:'pid',pid_output_max:'pid',pid_use_enabled:'pid',pid_auto_update_kp:'pid',
 maneuver_obstacle_left:'maneuver',maneuver_city_left:'maneuver',
 maneuver_city_straight:'maneuver',maneuver_city_right:'maneuver',
 maneuver_crosswalk_horizontal_min:'maneuver',maneuver_hardcode_speed:'maneuver',
 ext_lane_tune_frame_age:'safety-lane-tuning',ext_lane_tune_loss_grace:'safety-lane-tuning',
 ext_lane_tune_single_factor:'safety-lane-tuning',ext_lane_tune_loss_factor:'safety-lane-tuning',
 ext_lane_tune_recovery_step:'safety-lane-tuning',ext_lane_tune_resume_full:'safety-lane-tuning',
 ext_lane_tune_resume_single:'safety-lane-tuning',ext_lane_tune_startup_floor:'safety-lane-tuning',
 ext_city_lane_safety_stop_enabled:'safety-lane-policy',ext_race_lane_safety_stop_enabled:'safety-lane-policy',
 ext_confidence_aware_enabled:'safety-confidence',ext_confidence_slow_threshold:'safety-confidence',ext_confidence_stop_threshold:'safety-confidence',
 ext_adaptive_obstacle_avoidance_enabled:'safety-adaptive',ext_adaptive_trigger_distance:'safety-adaptive',ext_adaptive_stop_distance:'safety-adaptive',
 ext_adaptive_lane_width:'safety-adaptive',ext_adaptive_robot_width:'safety-adaptive',ext_adaptive_clearance:'safety-adaptive',
 ext_adaptive_pulse_distance:'safety-adaptive',ext_adaptive_wheelbase:'safety-adaptive',
 ext_adaptive_road_angle_min:'safety-adaptive',ext_adaptive_road_angle_max:'safety-adaptive',
 ext_city_front_sensor_guard_enabled:'safety-front-sensor',ext_race_front_sensor_guard_enabled:'safety-front-sensor',
 ext_reverse_braking_enabled:'safety-reverse-braking',
 ext_lane_loss_recovery_enabled:'safety-lane-loss',ext_lane_loss_recovery_pulses:'safety-lane-loss',
 ext_lane_loss_recovery_speed:'safety-lane-loss',ext_lane_loss_recovery_no_progress:'safety-lane-loss',
 ext_lane_loss_recovery_max_duration:'safety-lane-loss',
 cross_thresh:'crosswalk',crosswalk_sleep:'crosswalk',crosswalk_thresh_spend:'crosswalk',
 crosswalk_vertical_min_lines:'crosswalk',crosswalk_horizontal_min_lines:'crosswalk',
 crosswalk_horizontal_angle:'crosswalk',crosswalk_vertical_angle:'crosswalk',
 crosswalk_min_line_ratio:'crosswalk',crosswalk_min_line_px:'crosswalk',
 crosswalk_bottom_ratio:'crosswalk',crosswalk_canny_low:'crosswalk',
 crosswalk_canny_high:'crosswalk',crosswalk_hough_threshold:'crosswalk',
 crosswalk_hough_min_line:'crosswalk',crosswalk_hough_max_gap:'crosswalk',
 crosswalk_old_method:'crosswalk',
 read_sign_threshold:'signs',turn_right:'signs',turn_left:'signs',straight:'signs',stop_lvl:'signs',
 with_sign:'signs',with_apriltag:'signs',
 runtime_camera_backend:'runtime',runtime_sign_backend:'runtime',runtime_sign_threads:'runtime',
};
function trackedSettingsControls(){
 const selectors=TRACKED_CONTROL_SELECTOR;
 const roots=[$('stream_settings_center'),$('ext_pid_settings_dialog'),$('ext_maneuver_settings_dialog')].filter(Boolean);
 const controls=[];
 const seen=new Set();
 roots.forEach(function(root){
  root.querySelectorAll(selectors).forEach(function(control){
   if(!seen.has(control)){seen.add(control);controls.push(control);}
  });
 });
 return controls;
}
function settingsDirtyGroup(control){
 if(!control)return null;
 if(SETTINGS_GROUP_BY_ID[control.id])return SETTINGS_GROUP_BY_ID[control.id];
 if(control.closest&&control.closest('#ext_pid_settings_dialog'))return 'pid';
 if(control.closest&&control.closest('#ext_maneuver_settings_dialog'))return 'maneuver';
 const page=control.closest&&control.closest('[data-settings-page]');
 if(!page)return null;
 if(page.dataset.settingsPage==='lane')return 'perception';
 if(page.dataset.settingsPage==='tracking')return 'tracking';
 if(page.dataset.settingsPage==='signs')return 'signs';
 if(page.dataset.settingsPage==='safety')return 'safety';
 if(page.dataset.settingsPage==='runtime')return 'runtime';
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
function ensureSettingsFieldLabelText(label){
 if(!label||label.dataset.settingsLabelTextReady==='true')return;
 Array.from(label.childNodes).forEach(function(node){
  if(node.nodeType!==Node.TEXT_NODE||!String(node.textContent||'').trim())return;
  const copy=document.createElement('span');
  copy.className='settings-field-label-text';
  label.insertBefore(copy,node);
  copy.appendChild(node);
 });
 label.dataset.settingsLabelTextReady='true';
}
function restoreSavedSettingsControl(control){
 if(!control||!control.isConnected||!control.__robotSettingsBaselineReady)return;
 const value=control.__robotSettingsSavedValue;
 control.__robotSettingsForceModified=false;
 if(control.type==='checkbox'||control.type==='radio')control.checked=!!value;
 else if(control.tagName==='SELECT'&&control.multiple){
  Array.from(control.options).forEach(function(option){option.selected=Array.isArray(value)&&value.indexOf(option.value)>=0;});
 }else control.value=value==null?'':String(value);
 control.dispatchEvent(new Event('input',{bubbles:true}));
 control.dispatchEvent(new Event('change',{bubbles:true}));
}
function ensureSettingsFieldReset(control,label){
 if(!label||!label.parentNode)return null;
 ensureSettingsFieldLabelText(label);
 let shell=label.parentElement&&label.parentElement.classList.contains('settings-field-shell')?label.parentElement:null;
 if(!shell){
  shell=document.createElement('div');
  shell.className='settings-field-shell';
  if(label.classList.contains('robot-settings-check')||label.classList.contains('settings-check'))shell.classList.add('is-check-field');
  label.parentNode.insertBefore(shell,label);
  shell.appendChild(label);
 }else if(label.classList.contains('robot-settings-check')||label.classList.contains('settings-check'))shell.classList.add('is-check-field');
 let button=shell.querySelector('.settings-field-reset');
 if(!button){
  button=document.createElement('button');
  button.type='button';
  button.className='settings-field-reset';
  button.textContent='Reset';
  button.title='Restore the last saved value';
  button.setAttribute('aria-label','Restore this field to its last saved value');
  button.hidden=true;
  button.__robotSettingsResetControls=[];
  button.addEventListener('click',function(event){
   event.preventDefault();
   event.stopPropagation();
   (button.__robotSettingsResetControls||[]).forEach(restoreSavedSettingsControl);
   refreshSettingsDirtyState();
  });
  shell.appendChild(button);
 }
 const targets=button.__robotSettingsResetControls||(button.__robotSettingsResetControls=[]);
 if(!targets.includes(control))targets.push(control);
 return shell;
}
function paintControlChange(control){
 const label=controlLabelElement(control);
 if(label)label.classList.add('settings-field-trackable');
 const shell=label?ensureSettingsFieldReset(control,label):null;
 const modified=!control.disabled&&(control.__robotSettingsForceModified===true
  || (!!control.__robotSettingsBaselineReady&&!snapshotEqual(controlSnapshot(control),control.__robotSettingsSavedValue)));
 if(label)label.classList.toggle('settings-field-modified',modified);
 if(shell){
  shell.classList.toggle('has-unsaved-changes',modified);
  const resetButton=shell.querySelector('.settings-field-reset');
  if(resetButton)resetButton.hidden=!modified;
 }
 control.classList.toggle('settings-field-modified-control',modified);
 control.setAttribute('data-settings-modified',modified?'true':'false');
 return modified;
}
function updateSaveState(){
 const badge=$('stream_settings_save_state');if(!badge)return;
 const dirty=dirtyGroups.size>0;
 badge.textContent=!settingsBaselineReady?'Loading':dirty?'Unsaved':'Saved';
 badge.dataset.state=!settingsBaselineReady?'loading':dirty?'unsaved':'saved';
 badge.classList.toggle('is-unsaved',settingsBaselineReady&&dirty);
 badge.title=!settingsBaselineReady?'Saved values have not been loaded yet.':dirty?'One or more settings differ from their last saved values.':'All Settings center fields match their last saved values.';
 updateCategoryDirtyIndicators();
}
function updateCategoryDirtyIndicators(){
 const root=$('stream_settings_center');if(!root)return;
 Object.keys(CATEGORY_GROUPS).forEach(function(category){
  const modified=CATEGORY_GROUPS[category].some(function(group){return dirtyGroups.has(group);});
  const button=root.querySelector('[data-settings-category="'+category+'"]');
  const indicator=root.querySelector('[data-settings-dirty="'+category+'"]');
  if(button){
   button.classList.toggle('has-unsaved-changes',modified);
   button.setAttribute('data-category-modified',modified?'true':'false');
  }
  if(indicator)indicator.hidden=!modified;
 });
}
function refreshSettingsDirtyState(){
 dirtyGroups.clear();
 trackedSettingsControls().forEach(function(control){
  const group=settingsDirtyGroup(control);
  if(!group||control.disabled)return;
  if(paintControlChange(control))dirtyGroups.add(group);
 });
 updateSaveState();
}
function getRobotSettingsDirtyGroups(){refreshSettingsDirtyState();return Array.from(dirtyGroups);}
function captureRobotSettingsSavedValues(group,force){
 const groups=Array.isArray(group)?group:(group?[group]:null);
 trackedSettingsControls().forEach(function(control){
  const currentGroup=settingsDirtyGroup(control);
  if(!currentGroup||(groups&&groups.indexOf(currentGroup)<0))return;
  if(!control.disabled&&(force||!control.__robotSettingsBaselineReady)){
   control.__robotSettingsSavedValue=controlSnapshot(control);
   control.__robotSettingsBaselineReady=true;
  }
 });
 if(!groups&&force)settingsBaselineReady=true;
 refreshSettingsDirtyState();
}
function markSettingsDirty(){refreshSettingsDirtyState();}
function syncSettingsControlSavedValue(id,value){
 const control=$(id);if(!control)return;
 control.value=String(value);
 control.__robotSettingsSavedValue=controlSnapshot(control);
 control.__robotSettingsBaselineReady=true;
 refreshSettingsDirtyState();
}
function markSettingsSaved(group){
 if(!group)return;
 trackedSettingsControls().forEach(function(control){
  if(settingsDirtyGroup(control)!==group)return;
  control.__robotSettingsSavedValue=controlSnapshot(control);
  control.__robotSettingsBaselineReady=true;
 });
 settingsBaselineReady=trackedSettingsControls().filter(function(control){return !!settingsDirtyGroup(control)&&!control.disabled;}).every(function(control){return control.__robotSettingsBaselineReady;});
 refreshSettingsDirtyState();
}
function getRobotSettingsDrafts(skipGroups){
 const skipped=Array.isArray(skipGroups)?skipGroups:[];
 return trackedSettingsControls().reduce(function(drafts,control){
  const group=settingsDirtyGroup(control);
  if(!group||skipped.indexOf(group)>=0)return drafts;
  const modified=control.__robotSettingsBaselineReady&&!snapshotEqual(controlSnapshot(control),control.__robotSettingsSavedValue);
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
 refreshSettingsDirtyState();
}
function trackSettingsEdit(event){
 const control=event.target;
 if(!control||!control.matches||!control.matches(TRACKED_CONTROL_SELECTOR))return;
 const root=$('stream_settings_center');
 const inSettingsRoot=!!(root&&root.contains(control));
 const inTrackedDialog=!!(control.closest&&control.closest('#ext_pid_settings_dialog,#ext_maneuver_settings_dialog'));
 if((!inSettingsRoot&&!inTrackedDialog)||!settingsDirtyGroup(control))return;
 refreshSettingsDirtyState();
}
function installSettingsDirtyTracking(root){
 ['input','change','keyup'].forEach(function(type){
  root.addEventListener(type,trackSettingsEdit,true);
  document.addEventListener(type,trackSettingsEdit,true);
 });
 refreshSettingsDirtyState();
}
function normalize(value){const raw=String(value==null?'':value);return (typeof raw.normalize==='function'?raw.normalize('NFKC'):raw).toLocaleLowerCase().replace(/[_-]+/g,' ').replace(/\s+/g,' ').trim();}
function categorySpec(id){return CATEGORIES.find(function(category){return category.id===id;})||CATEGORIES[0];}
function categoryFor(node){
 const page=node&&node.closest?node.closest('[data-settings-page]'):null;
 if(page)return page.dataset.settingsPage;
 const target=node&&node.closest?node.closest('[data-settings-category-target]'):null;
 return target&&target.dataset.settingsCategoryTarget?target.dataset.settingsCategoryTarget:'lane';
}
function controlLabel(control){
 const accessibleLabel=control.getAttribute&&control.getAttribute('aria-label');
 if(accessibleLabel)return accessibleLabel;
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
  // The search input's wrapping label contains the visual "Ctrl K" key hint.
  // Indexing it made every query return the shortcut as a fake Lane setting.
  if(control.id==='stream_settings_search'||control.hasAttribute('data-settings-search-ignore'))return;
  if(controlIsHidden(control)||control.disabled)return;
  const label=controlLabel(control);if(!label||label.length<2)return;
  const category=categoryFor(control),card=control.closest('.robot-settings-card');
  const cardTitle=card&&card.querySelector('h3')?card.querySelector('h3').textContent:'';
  const extra=[TERMS[control.id],control.dataset.settingsSearchTerms,control.id,control.name,control.placeholder,control.title,cardTitle].filter(Boolean).join(' ');
  const value=control.matches('input[type="checkbox"]')?(control.checked?'Enabled':'Disabled'):control.matches('select')?(control.selectedOptions[0]?control.selectedOptions[0].textContent:''):control.matches('button')?'':control.value;
  entries.push({label,category,categoryLabel:categorySpec(category).label,cardTitle,control,optionValue:null,value,searchable:normalize(label+' '+extra+' '+value)});
  if(control.matches('select'))Array.from(control.options).forEach(function(option){
   if(option.disabled||!option.value)return;
   entries.push({label:label+' · '+option.textContent.trim(),category,categoryLabel:categorySpec(category).label,cardTitle,control,optionValue:option.value,value:'',searchable:normalize(label+' '+option.textContent+' '+extra+' '+categorySpec(category).label)});
  });
 });
 return entries;
}
function updateCategoryCounts(){
 const root=$('stream_settings_center');if(!root)return;
 const counts={lane:0,tracking:0,signs:0,motion:0,safety:0,runtime:0};
 root.querySelectorAll('input:not([type="hidden"]),select,textarea,button[data-settings-searchable]').forEach(function(control){
  if(controlIsHidden(control)||control.disabled)return;
  const id=categoryFor(control);if(Object.prototype.hasOwnProperty.call(counts,id))counts[id]+=1;
 });
 Object.keys(counts).forEach(function(id){const node=root.querySelector('[data-settings-count="'+id+'"]');if(node)node.textContent=String(counts[id]);});
}
function routeCategoryId(value){
 const slug=String(value||'').trim().toLocaleLowerCase();
 const aliases={
  'lane-crosswalk':'lane','lane':'lane',
  'line-tracking':'tracking','line tracking':'tracking','tracking':'tracking',
  'signs-tags':'signs','signs tags':'signs','signs':'signs',
  'motion-steering':'motion','motion steering':'motion','motion':'motion',
  'safety-systems':'safety','safety systems':'safety','safety':'safety',
  'runtime-execution':'runtime','runtime execution':'runtime','runtime':'runtime'
 };
 return aliases[slug]||aliases[normalize(slug)]||null;
}
function routeStateFromUrl(){
 const params=new URLSearchParams(window.location.search);
 const requestedDialogs=String(params.get('open-dialogs')||'').split(/[\s,]+/).map(function(item){
  const name=String(item||'').trim().toLocaleLowerCase();
  if(['pid','pid-tuning','pid tuning','kp-tuning','kp tuning'].includes(name))return 'pid';
  if(['maneuver','manuver','manoeuvre','maneuvers','manuever'].includes(name))return 'maneuver';
  return '';
 }).filter(Boolean);
 const category=routeCategoryId(params.get('menu'))||(requestedDialogs.length?'motion':'lane');
 return {open:params.get('page')==='settings',category,dialogs:Array.from(new Set(requestedDialogs))};
}
function writeSettingsRoute(push){
 if(!isOpen)return;
 const url=new URL(window.location.href);
 ['scroll','scroll-x','dialog-scroll'].forEach(function(key){url.searchParams.delete(key);});
 url.searchParams.set('page','settings');
 const selected=document.querySelector('.settings-center-nav-item[aria-current="page"]');
 const category=selected?selected.dataset.settingsCategory:'lane';
 url.searchParams.set('menu',CATEGORY_ROUTE_SLUGS[category]||'lane-crosswalk');
 const dialogs=[];
 if($('ext_pid_settings_dialog')&&$('ext_pid_settings_dialog').classList.contains('is-open'))dialogs.push('pid');
 if($('ext_maneuver_settings_dialog')&&$('ext_maneuver_settings_dialog').classList.contains('is-open'))dialogs.push('maneuver');
 if(dialogs.length)url.searchParams.set('open-dialogs',dialogs.join(','));
 else url.searchParams.delete('open-dialogs');
 const state=Object.assign({},history.state&&typeof history.state==='object'?history.state:{},{streamSettingsOpen:true});
 if(push){
  history.pushState(state,'',url.pathname+url.search+url.hash);
  settingsHistoryEntryPushed=true;
 }else{
  history.replaceState(state,'',url.pathname+url.search+url.hash);
 }
}
function clearSettingsRoute(){
 const url=new URL(window.location.href);
 ['page','menu','open-dialogs','scroll','scroll-x','dialog-scroll'].forEach(function(key){url.searchParams.delete(key);});
 const state=Object.assign({},history.state&&typeof history.state==='object'?history.state:{},{streamSettingsOpen:false});
 history.replaceState(state,'',url.pathname+url.search+url.hash);
}
function setMobileSettingsNavigation(open){
 const root=$('stream_settings_center'),button=$('stream_settings_menu_toggle'),backdrop=$('stream_settings_sidebar_backdrop');
 if(!root)return;
 const visible=!!open&&window.matchMedia('(max-width: 680px)').matches;
 root.classList.toggle('is-mobile-nav-open',visible);
 if(button){
  button.setAttribute('aria-expanded',visible?'true':'false');
  button.setAttribute('aria-label',visible?'Close settings navigation':'Open settings navigation');
 }
 if(backdrop)backdrop.hidden=!visible;
}
function activateCategory(id,options){
 options=options||{};
 const category=categorySpec(id);
 document.querySelectorAll('.settings-center-nav-item').forEach(function(button){button.setAttribute('aria-current',button.dataset.settingsCategory===category.id?'page':'false');});
 document.querySelectorAll('.robot-settings-page').forEach(function(page){page.classList.toggle('is-active',page.dataset.settingsPage===category.id);});
 const title=$('stream_settings_category_title'),description=$('stream_settings_category_description');
 if(title)title.textContent=category.label;if(description)description.textContent=category.description;
 const main=document.querySelector('.settings-center-main');
 if(main&&options.resetScroll!==false){main.scrollTop=0;main.scrollLeft=0;}
 updateCategoryCounts();searchIndex=buildSearchIndex();
 if(isOpen&&options.syncUrl!==false)writeSettingsRoute(false);
 if(options.closeMobileMenu!==false)setMobileSettingsNavigation(false);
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
  const glyph=document.createElement('span');glyph.className='settings-search-result-glyph';glyph.textContent=entry.category==='lane'?'LN':entry.category==='tracking'?'TR':entry.category==='signs'?'SG':entry.category==='safety'?'SF':entry.category==='runtime'?'RT':'MT';
  const copy=document.createElement('span');copy.className='settings-search-result-copy';const title=document.createElement('strong');title.textContent=entry.label;const crumb=document.createElement('small');crumb.textContent=entry.categoryLabel+(entry.cardTitle?' · '+entry.cardTitle:'');copy.append(title,crumb);
  const value=document.createElement('span');value.className='settings-search-result-value';value.textContent=entry.value||(entry.optionValue!==null?'Select':'Open');button.append(glyph,copy,value);
  button.addEventListener('click',function(){
   activateCategory(entry.category);
   if(entry.optionValue!==null){entry.control.value=entry.optionValue;entry.control.dispatchEvent(new Event('change',{bubbles:true}));}
   input.value='';renderSearchResults();
   setSettingsSearchPopover(false,false);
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
async function openSettingsCenter(options){
 options=options||{};
 const overlay=$('stream_settings_center');if(!overlay||isOpen)return;
 const route=options.routeState||routeStateFromUrl();
 const requestedCategory=options.category||route.category||'lane';
 opener=document.activeElement instanceof HTMLElement?document.activeElement:null;
 const mode=String((window.STREAM_BOOTSTRAP&&window.STREAM_BOOTSTRAP.mode)||'city').toUpperCase();
 const modeLabel=$('stream_settings_mode');if(modeLabel)modeLabel.textContent=mode+' MODE';
 overlay.hidden=false;overlay.classList.add('is-open');overlay.setAttribute('aria-hidden','false');isOpen=true;
 if(typeof window.pauseStreamDashboardForSettings==='function')window.pauseStreamDashboardForSettings();
 if(typeof window.setRobotSettingsPanelVisible==='function')window.setRobotSettingsPanelVisible(true);
 const search=$('stream_settings_search');
 if(search){search.value='';renderSearchResults();}
 setSettingsSearchPopover(false,false);
 activateCategory(requestedCategory,{syncUrl:false,resetScroll:false,closeMobileMenu:false});updateCategoryCounts();
 if(!options.fromUrl)writeSettingsRoute(true);
 else settingsHistoryEntryPushed=false;
 const hasDrafts=getRobotSettingsDirtyGroups().length>0;
 if(!hasDrafts&&typeof window.loadSettingsCenterValues==='function'){
  overlay.classList.add('is-loading');
  const pages=$('stream_settings_pages');if(pages){pages.style.pointerEvents='none';pages.style.opacity='.58';}
  const saveButton=$('stream_settings_apply_all');if(saveButton)saveButton.disabled=true;
  const status=$('wb_vision_status');if(status)status.textContent='Loading current settings from the active mode configuration…';
  try{await window.loadSettingsCenterValues();}
  catch(error){
   settingsBaselineReady=false;updateSaveState();
   if(status)status.textContent='Could not load settings: '+error.message;
   if(saveButton)saveButton.disabled=true;
  }finally{
   if(pages){pages.style.pointerEvents='';pages.style.opacity='';}
   if(saveButton&&window.STREAM_BOOTSTRAP&&window.STREAM_BOOTSTRAP.streamControl&&settingsBaselineReady)saveButton.disabled=false;
  }
 }else{
  captureRobotSettingsSavedValues(null,false);
  refreshSettingsDirtyState();
 }
 const main=document.querySelector('.settings-center-main');
 if(main){main.scrollLeft=0;main.scrollTop=0;}
 writeSettingsRoute(false);
 if(options.fromUrl&&route.dialogs&&route.dialogs.length){
  for(const name of route.dialogs){
   try{
    if(name==='pid'&&typeof window.openPidConfigDialog==='function')await window.openPidConfigDialog();
    if(name==='maneuver'&&typeof window.openManeuverConfigDialog==='function')await window.openManeuverConfigDialog();
   }catch(error){if(typeof window.showToast==='function')window.showToast('Could not restore '+name+' dialog: '+error.message);}
  }
 }
}
function closeSettingsCenter(options){
 options=options||{};
 const overlay=$('stream_settings_center');if(!overlay||!isOpen)return;
 if(!options.fromPopstate&&!options.skipHistory&&settingsHistoryEntryPushed){
  settingsHistoryEntryPushed=false;
  history.back();
  return;
 }
 overlay.classList.remove('is-open','is-mobile-nav-open');overlay.hidden=true;overlay.setAttribute('aria-hidden','true');isOpen=false;
 setMobileSettingsNavigation(false);
 if(!options.fromPopstate)clearSettingsRoute();
 if(typeof window.resumeStreamDashboardForSettings==='function')window.resumeStreamDashboardForSettings();
 if(typeof window.setRobotSettingsPanelVisible==='function')window.setRobotSettingsPanelVisible(false);
 const host=$('stream_settings_search_results');if(host){host.hidden=true;host.replaceChildren();}
 const input=$('stream_settings_search');if(input){input.value='';input.setAttribute('aria-expanded','false');}
 setSettingsSearchPopover(false,false);
 const target=opener;opener=null;
 if(target&&target.isConnected&&typeof target.focus==='function'){try{target.focus({preventScroll:true});}catch(_error){target.focus();}}
}
function setSettingsSearchPopover(open,focus){
 const panel=$('stream_settings_search_panel');
 const button=$('stream_settings_search_toggle');
 const input=$('stream_settings_search');
 if(!panel||!button||!input)return false;
 const visible=!!open&&isOpen;
 panel.hidden=!visible;
 button.setAttribute('aria-expanded',visible?'true':'false');
 if(visible){
  renderSearchResults();
  if(focus){input.focus();input.select();}
 }else{
  const results=$('stream_settings_search_results');
  if(results)results.hidden=true;
  input.setAttribute('aria-expanded','false');
 }
 return visible;
}
function focusSettingsSearch(){
 if(!isOpen)return false;
 return setSettingsSearchPopover(true,true);
}
function handleSettingsEscape(){
 if(!isOpen)return false;
 const root=$('stream_settings_center');
 if(root&&root.classList.contains('is-mobile-nav-open')){setMobileSettingsNavigation(false);return true;}
 const childModalOpen=Array.from(document.querySelectorAll('.settings-modal.is-open,.shortcut-modal.is-open')).length>0;
 if(childModalOpen)return false;
 const commandPalette=$('ext_command_palette');
 if(commandPalette&&commandPalette.style.display==='flex')return false;
 const searchPanel=$('stream_settings_search_panel');
 if(searchPanel&&!searchPanel.hidden){setSettingsSearchPopover(false,false);return true;}
 closeSettingsCenter();return true;
}
function initialize(){
 const root=$('stream_settings_center'),openButton=$('open-settings-center'),homeButton=$('stream_settings_home'),search=$('stream_settings_search');
 const mobileMenuButton=$('stream_settings_menu_toggle'),sidebarBackdrop=$('stream_settings_sidebar_backdrop');
 const searchToggle=$('stream_settings_search_toggle'),searchPanel=$('stream_settings_search_panel');
 if(!root||!openButton||!homeButton||!search||!searchToggle||!searchPanel)return;
 const isCityMode=String(window.STREAM_BOOTSTRAP&&window.STREAM_BOOTSTRAP.mode||'city').toLowerCase()==='city';
 root.querySelectorAll('[data-city-only-setting]').forEach(function(section){
  section.hidden=!isCityMode;
  section.querySelectorAll('input,select,textarea').forEach(function(control){control.disabled=!isCityMode;});
 });
 // Ctrl+Backquote toggles the Settings center. Keep normal text editing
 // intact, but allow the shortcut to close Settings from its own search field.
 document.addEventListener('keydown',function(event){
  if(!(event.ctrlKey&&!event.metaKey&&!event.altKey&&!event.shiftKey&&event.code==='Backquote'))return;
  const target=event.target;
  const isSettingsSearch=target&&target.id==='stream_settings_search';
  if(!isSettingsSearch&&target&&(
   target.isContentEditable||['INPUT','TEXTAREA','SELECT'].includes(target.tagName)||
   (target.closest&&target.closest('[contenteditable="true"]'))
  ))return;
  if(document.querySelector('.shortcut-modal.is-open'))return;
  event.preventDefault();event.stopImmediatePropagation();
  if(isOpen)closeSettingsCenter();else openSettingsCenter();
 },true);
 installSettingsDirtyTracking(root);updateSaveState();
 // Sign vision and AprilTag detection share one marker pipeline. Keep the
 // two controls mutually exclusive before the Apply request reaches the API.
 const signToggle=$('with_sign'),tagToggle=$('with_apriltag');
 if(signToggle&&tagToggle){
  signToggle.addEventListener('change',function(){
   if(this.checked&&tagToggle.checked){
    tagToggle.checked=false;
    tagToggle.dispatchEvent(new Event('change',{bubbles:true}));
   }
  });
  tagToggle.addEventListener('change',function(){
   if(this.checked&&signToggle.checked){
    signToggle.checked=false;
    signToggle.dispatchEvent(new Event('change',{bubbles:true}));
   }
  });
 }
 window.markRobotSettingsDirty=markSettingsDirty;
 window.syncRobotSettingsSavedControl=syncSettingsControlSavedValue;
 window.markRobotSettingsSaved=markSettingsSaved;
 window.captureRobotSettingsSavedValues=captureRobotSettingsSavedValues;
 window.refreshRobotSettingsDirtyState=refreshSettingsDirtyState;
 window.getRobotSettingsDirtyGroups=getRobotSettingsDirtyGroups;
 window.getRobotSettingsDrafts=getRobotSettingsDrafts;
 window.restoreRobotSettingsDrafts=restoreRobotSettingsDrafts;
 openButton.addEventListener('click',function(){openSettingsCenter();});
 homeButton.addEventListener('click',function(){closeSettingsCenter();});
 searchToggle.addEventListener('click',function(){
  setSettingsSearchPopover(searchPanel.hidden,true);
 });
 search.addEventListener('input',renderSearchResults);
 document.addEventListener('pointerdown',function(event){
  if(searchPanel.hidden)return;
  if(searchPanel.contains(event.target)||searchToggle.contains(event.target))return;
  setSettingsSearchPopover(false,false);
 });
 if(mobileMenuButton)mobileMenuButton.addEventListener('click',function(){
  setMobileSettingsNavigation(!root.classList.contains('is-mobile-nav-open'));
 });
 if(sidebarBackdrop)sidebarBackdrop.addEventListener('click',function(){setMobileSettingsNavigation(false);});
 window.addEventListener('resize',function(){
  // Resizing never opens navigation; it always leaves the drawer in its closed state.
  setMobileSettingsNavigation(false);
 });
 const settingsMediaQuery=window.matchMedia('(max-width: 680px)');
 if(settingsMediaQuery&&typeof settingsMediaQuery.addEventListener==='function'){
  settingsMediaQuery.addEventListener('change',function(){setMobileSettingsNavigation(false);});
 }
 root.querySelectorAll('.settings-center-nav-item').forEach(function(button){button.addEventListener('click',function(){activateCategory(button.dataset.settingsCategory);});});
 root.querySelectorAll('.settings-center-sidebar-action[data-settings-category-target]').forEach(function(button){
  button.addEventListener('click',function(){
   activateCategory(button.dataset.settingsCategoryTarget,{resetScroll:false});
  });
 });
 window.addEventListener('popstate',function(){
  const route=routeStateFromUrl();
  if(route.open){
   if(isOpen){
    activateCategory(route.category,{syncUrl:false,resetScroll:false});
   }else{
    openSettingsCenter({fromUrl:true,routeState:route});
   }
  }else if(isOpen){
   settingsHistoryEntryPushed=false;
   closeSettingsCenter({fromPopstate:true});
  }
 });
 window.syncStreamSettingsDialogUrl=function(dialogId,open){
  const supported=['ext_pid_settings_dialog','ext_maneuver_settings_dialog'].includes(dialogId);
  if(!supported)return;
  if(open&&!isOpen){
   openSettingsCenter({category:'motion',fromDialog:true});
  }else if(isOpen){
   writeSettingsRoute(false);
  }
 };
 search.addEventListener('keydown',function(event){
  if(event.key==='Escape'){
   event.preventDefault();event.stopPropagation();
   setSettingsSearchPopover(false,false);
   return;
  }
  if(event.key!=='ArrowDown'&&event.key!=='ArrowUp')return;
  const results=$('stream_settings_search_results'),items=results?Array.from(results.querySelectorAll('.settings-search-result')):[];
  if(!items.length)return;
  event.preventDefault();items[event.key==='ArrowDown'?0:items.length-1].focus();
 });
 const searchResults=$('stream_settings_search_results');
 if(searchResults)searchResults.addEventListener('keydown',function(event){
  if(event.key!=='ArrowDown'&&event.key!=='ArrowUp')return;
  const items=Array.from(searchResults.querySelectorAll('.settings-search-result'));
  if(!items.length)return;
  const current=items.indexOf(document.activeElement);
  const direction=event.key==='ArrowDown'?1:-1;
  const next=current<0?(direction>0?0:items.length-1):(current+direction+items.length)%items.length;
  event.preventDefault();items[next].focus();
 });
 const pipeline=$('wb_detector');if(pipeline)pipeline.addEventListener('change',function(){window.setTimeout(function(){updateCategoryCounts();searchIndex=buildSearchIndex();renderSearchResults();},0);});
 window.isStreamSettingsCenterOpen=function(){return isOpen;};
 window.focusStreamSettingsSearch=focusSettingsSearch;
 window.handleStreamSettingsEscape=handleSettingsEscape;
 window.openRobotSettingsCenter=openSettingsCenter;
 window.getStreamSettingsRouteState=routeStateFromUrl;
 const initialRoute=routeStateFromUrl();
 if(initialRoute.open)openSettingsCenter({fromUrl:true,routeState:initialRoute});
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',initialize,{once:true});else initialize();
})();
