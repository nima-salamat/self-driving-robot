(function(){
'use strict';
const $=id=>document.getElementById(id),nativeFetch=window.fetch.bind(window);
const mode=String(window.STREAM_BOOTSTRAP&&window.STREAM_BOOTSTRAP.mode||'city').toLowerCase();
const writable=!!(window.STREAM_BOOTSTRAP&&window.STREAM_BOOTSTRAP.streamControl);
const hough=[['LANE_THRESHOLD','wb_lane_threshold'],['HOUGH_THRESHOLD','wb_hough_threshold'],['HOUGH_MIN_LINE_LENGTH','wb_hough_min_len'],['HOUGH_MAX_LINE_GAP','wb_hough_gap'],['HOUGH_BLUR_KERNEL','wb_hough_blur']];
const blsf=[['BLSF_RANDOM_SEED','wb_blsf_seed'],['BLSF_MIN_SEGMENT_LENGTH','wb_blsf_min_segment'],['BLSF_ANGLE_LIMIT_DEG','wb_blsf_angle'],['BLSF_STRAIGHT_BAND_DEG','wb_blsf_straight'],['BLSF_MIN_ANGLE_VOTE','wb_blsf_vote'],['BLSF_MEDIAN_KERNEL','wb_blsf_median'],['BLSF_LOCAL_THRESHOLD','wb_blsf_local'],['BLSF_NUM_WINDOWS','wb_blsf_windows'],['BLSF_WINDOW_WIDTH_FACTOR','wb_blsf_width'],['BLSF_RANSAC_ITERATIONS','wb_blsf_iterations'],['BLSF_RANSAC_INLIER_THRESHOLD','wb_blsf_ransac'],['BLSF_MIN_FIT_POINTS','wb_blsf_fit_points'],['BLSF_DEFAULT_LANE_WIDTH','wb_blsf_lane_width'],['BLSF_FALLBACK_HALF_LANE_WIDTH','wb_blsf_half_width'],['BLSF_STEERING_KP','wb_blsf_kp'],['BLSF_STEERING_SMOOTHING','wb_blsf_smoothing'],['BLSF_NO_LANE_STEERING','wb_blsf_no_lane']];
let previewImages={},liveTimer=null,liveRequest=false,liveStageImage=null,liveStageName=null;
async function api(url,options){const r=await nativeFetch(url,Object.assign({cache:'no-store'},options||{})),j=await r.json().catch(()=>({}));if(!r.ok)throw new Error(j.message||j.reason||('HTTP '+r.status));return j;}
function msg(id,value,error){const node=$(id);if(node){node.textContent=value;node.dataset.tone=error?'error':'normal';}}
function fill(fields,data){fields.forEach(([key,id])=>{if($(id)&&data[key]!=null)$(id).value=String(data[key]);});}
function hydrateVisionSettings(d,captureBaseline){
 const s=d.settings||{};
 fill(hough,s);if(mode==='city')fill(blsf,s);
 const legacyThreshold=$('lane_threshold');if(legacyThreshold&&s.LANE_THRESHOLD!=null)legacyThreshold.value=String(s.LANE_THRESHOLD);
 $('wb_lane_method').value=s.OLD_METHOD?'legacy':'sobel';
 $('wb_hough_morph').checked=!!s.HOUGH_MORPH_CLOSE;
 $('wb_sign_area_enabled').checked=!!s.SIGN_AREA_FILTER_ENABLED;
 $('wb_svm_temporal_tracking_enabled').checked=!!s.SVM_TEMPORAL_TRACKING_ENABLED;
 const signMethodContainer=$('wb_sign_detector_method_container');if(signMethodContainer)signMethodContainer.hidden=mode!=='city';
 if($('wb_sign_detector_method'))$('wb_sign_detector_method').value=s.SIGN_DETECTOR_METHOD||'yolo';
 $('wb_hall_tracking_enabled').checked=!!s.HALL_LINE_TRACKING_ENABLED;
 $('wb_hall_tracking_max_missed').value=String(s.HALL_LINE_TRACKING_MAX_MISSED==null?4:s.HALL_LINE_TRACKING_MAX_MISSED);
 $('wb_hall_tracking_reacquire_frames').value=String(s.HALL_LINE_TRACKING_REACQUIRE_FRAMES==null?1:s.HALL_LINE_TRACKING_REACQUIRE_FRAMES);
 $('wb_sign_min_area').value=String(s.SIGN_AREA_MIN_PX2==null?0:s.SIGN_AREA_MIN_PX2);
 $('wb_sign_targets').value=(s.SIGN_AREA_FILTER_TARGETS||['STOP']).join(', ');
 $('wb_detector').value=mode==='city'?(s.CITY_LANE_DETECTOR||'default'):(s.USE_ML_LANE_DETECTOR?'ml':'default');
 const blsfOption=$('wb_detector').querySelector('option[value="blsf-beta"]');if(blsfOption)blsfOption.disabled=mode!=='city';
 const mlOption=$('wb_detector').querySelector('option[value="ml"]');if(mlOption)mlOption.disabled=mode==='city';
 updateDetectorControls();
 const laneMethod=s.OLD_METHOD?'Legacy threshold + Canny + Hough':'Sobel gradient + Hough';
 msg('wb_vision_status','Mode '+d.mode+' · '+laneMethod+' · LANE_THRESHOLD='+s.LANE_THRESHOLD+' · RUN_LVL='+d.run_level+(d.controls_enabled?' · controls enabled':' · read-only')+'.');
 if(captureBaseline&&typeof window.captureRobotSettingsSavedValues==='function')window.captureRobotSettingsSavedValues(['perception','tracking','sign-vision'],true);
}
async function refreshVision(){
 try{const d=await api('/api/vision/tuning');hydrateVisionSettings(d,true);}
 catch(error){msg('wb_vision_status','Vision settings failed: '+error.message,true);}
}
function hydrateAdvancedSettings(response){
 const a=response&&response.advanced;
 if(!a||typeof a!=='object')throw new Error('The active mode did not return its advanced settings.');
 const fields=[
  ['cross_thresh','CROSSWALK_THRESHOLD'],['crosswalk_sleep','CROSSWALK_SLEEP'],['crosswalk_thresh_spend','CROSSWALK_THRESH_SPEND'],
  ['crosswalk_vertical_min_lines','CROSSWALK_VERTICAL_MIN_LINES'],['crosswalk_horizontal_min_lines','CROSSWALK_HORIZONTAL_MIN_LINES'],
  ['crosswalk_horizontal_angle','CROSSWALK_HORIZONTAL_ANGLE_TOLERANCE_DEG'],['crosswalk_vertical_angle','CROSSWALK_VERTICAL_ANGLE_TOLERANCE_DEG'],
  ['crosswalk_min_line_ratio','CROSSWALK_MIN_LINE_LENGTH_RATIO'],['crosswalk_min_line_px','CROSSWALK_MIN_LINE_LENGTH_PX'],
  ['crosswalk_bottom_ratio','CROSSWALK_MIN_BOTTOM_DISTANCE_RATIO'],
  ['crosswalk_canny_low','CROSSWALK_CANNY_LOW_THRESHOLD'],['crosswalk_canny_high','CROSSWALK_CANNY_HIGH_THRESHOLD'],
  ['crosswalk_hough_threshold','CROSSWALK_HOUGH_THRESHOLD'],['crosswalk_hough_min_line','CROSSWALK_HOUGH_MIN_LINE_LENGTH'],
  ['crosswalk_hough_max_gap','CROSSWALK_HOUGH_MAX_LINE_GAP'],
  ['read_sign_threshold','READ_SIGN_THRESHOLD'],['yolo_confidence_threshold','YOLO_CONFIDENCE_THRESHOLD'],['svm_rejection_threshold','SVM_REJECTION_THRESHOLD'],
  ['turn_right','TURN_RIGHT'],['turn_left','TURN_LEFT'],['straight','STRAIGHT'],['stop_lvl','STOP'],
  ['ext_motion_speed','SPEED'],['ext_motion_hardcode_speed','HARDCODE_SPEED'],['ext_motion_hardcode_speed_legacy','HARDCODE_SPEED'],
  ['ext_lane_loss_recovery_pulses','LANE_LOSS_RECOVERY_PULSES'],['ext_lane_loss_recovery_speed','LANE_LOSS_RECOVERY_SPEED'],
  ['ext_lane_loss_recovery_no_progress','LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S'],['ext_lane_loss_recovery_max_duration','LANE_LOSS_RECOVERY_MAX_DURATION_S'],
  ['ext_servo_center','SERVO_CENTER'],['ext_servo_direction','SERVO_DIRECTION'],['ext_servo_direction_legacy','SERVO_DIRECTION'],['maneuver_hardcode_speed','HARDCODE_SPEED']
 ];
 fields.forEach(function(pair){const input=$(pair[0]);if(input&&a[pair[1]]!=null)input.value=String(a[pair[1]]);});
 if($('crosswalk_old_method'))$('crosswalk_old_method').checked=!!a.CW_OLD_METHOD;
 if($('ext_lane_loss_recovery_enabled'))$('ext_lane_loss_recovery_enabled').checked=!!a.LANE_LOSS_PULSE_RECOVERY_ENABLED;
 if($('ext_city_lane_safety_stop_enabled'))$('ext_city_lane_safety_stop_enabled').checked=!!a.CITY_LANE_SAFETY_STOP_ENABLED;
 if($('ext_race_lane_safety_stop_enabled'))$('ext_race_lane_safety_stop_enabled').checked=!!a.RACE_LANE_SAFETY_STOP_ENABLED;
 if($('ext_confidence_aware_enabled'))$('ext_confidence_aware_enabled').checked=!!a.CONFIDENCE_AWARE_ENABLED;
 if($('ext_adaptive_obstacle_avoidance_enabled'))$('ext_adaptive_obstacle_avoidance_enabled').checked=!!a.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED;
 if($('ext_city_front_sensor_guard_enabled'))$('ext_city_front_sensor_guard_enabled').checked=!!a.CITY_FRONT_SENSOR_GUARD_ENABLED;
 if($('ext_race_front_sensor_guard_enabled'))$('ext_race_front_sensor_guard_enabled').checked=!!a.RACE_FRONT_SENSOR_GUARD_ENABLED;
 if($('ext_reverse_braking_enabled'))$('ext_reverse_braking_enabled').checked=!!a.REVERSE_BRAKING_ENABLED;
 if($('with_sign'))$('with_sign').checked=!!a.WITH_SIGN;
 if($('with_apriltag'))$('with_apriltag').checked=!!a.WITH_APRILTAG;
}
function renderRuntimeWorkerRegistry(registry,legacyWorkers,saved){
 const root=$('runtime_worker_registry');if(!root)return;
 const labels={running:'Running',paused:'Paused',stopping:'Stopping',stopped:'Stopped',not_started:'Not started',not_attached:'Not attached',not_initialized:'Not initialized',disabled:'Disabled',unavailable:'Unavailable',unknown:'Unknown',error:'Error'};
 let workers=registry&&Array.isArray(registry.workers)?registry.workers:[];
 if(!workers.length){
  const legacy=legacyWorkers||{};
  const fromLegacy=function(name,component,policy,backend){
   const value=legacy[name]||{state:'unavailable',available:false,backend:backend};
   return {
    name:name,component:component,queue_policy:policy,
    state:value.state||'unknown',available:value.available===true,
    backend:value.backend||backend,owner:value.owner,
    details:Object.assign({},value.details||{},{
     worker:value.worker||null,frame_sequence:value.frame_sequence,
     measured_fps:value.measured_fps,reason:value.reason
    })
   };
  };
  workers=[
   fromLegacy('camera_capture','Camera capture','mode-loop',saved&&saved.camera_backend),
   fromLegacy('sign_inference','Traffic-sign inference','latest-only',saved&&saved.sign_backend)
  ];
 }
 root.replaceChildren();
 if(!workers.length){
  const empty=document.createElement('div');empty.className='settings-runtime-status-card';
  const heading=document.createElement('span');heading.textContent='Worker registry';
  const state=document.createElement('strong');state.textContent='No workers reported';
  const detail=document.createElement('small');detail.textContent='The active mode has not attached a worker registry.';
  empty.append(heading,state,detail);root.appendChild(empty);return;
 }
 workers.forEach(function(worker){
  const card=document.createElement('div');card.className='settings-runtime-status-card';
  const heading=document.createElement('span');heading.textContent=String(worker.component||worker.name||'Worker');
  const state=document.createElement('strong');state.textContent=labels[worker.state]||String(worker.state||'Unknown');
  const detail=document.createElement('small');
  const pieces=[];
  if(worker.backend)pieces.push('Backend: '+worker.backend);
  if(worker.owner)pieces.push('Owner: '+worker.owner);
  if(worker.queue_policy)pieces.push('Queue: '+worker.queue_policy);
  const info=worker.details&&typeof worker.details==='object'?worker.details:{};
  const child=info.worker&&typeof info.worker==='object'?info.worker:{};
  if(child.pid!=null)pieces.push('PID '+child.pid);
  else if(child.name)pieces.push(String(child.name));
  if(child.ident!=null)pieces.push('Thread '+child.ident);
  if(info.queue_depth!=null)pieces.push('Queue depth '+info.queue_depth+(info.queue_capacity!=null?'/'+info.queue_capacity:''));
  else if(info.mailbox&&info.mailbox.pending!=null)pieces.push('Pending '+info.mailbox.pending+'/'+(info.mailbox.capacity==null?'?':info.mailbox.capacity));
  if(info.in_flight===true||info.inference_in_flight===true)pieces.push('In flight');
  if(info.frame_sequence!=null)pieces.push('Frame '+info.frame_sequence);
  if(info.measured_fps!=null&&Number.isFinite(Number(info.measured_fps)))pieces.push(Number(info.measured_fps).toFixed(1)+' FPS');
  if(info.dispatch_errors!=null)pieces.push('Dispatch errors '+info.dispatch_errors);
  const error=info.last_error||info.last_shutdown_error||info.snapshot_error||info.status_error||info.reason;
  if(error)pieces.push('Error: '+String(error));
  detail.textContent=pieces.join(' · ')||'No additional diagnostics';
  card.append(heading,state,detail);root.appendChild(card);
 });
}
function updateRuntimeSignThreadControl(){
 const backend=$('runtime_sign_backend'),threads=$('runtime_sign_threads');
 if(threads)threads.disabled=!writable||!backend||backend.value!=='process';
}
function hydrateRuntimeExecution(data,preserveDrafts){
 const saved=data.saved||{},active=data.active||{},capabilities=(data.capabilities&&data.capabilities.components)||{};
 const currentDrafts=preserveDrafts&&typeof window.getRobotSettingsDirtyGroups==='function'&&window.getRobotSettingsDirtyGroups().includes('runtime');
 if(!currentDrafts){
  if($('runtime_camera_backend'))$('runtime_camera_backend').value=saved.camera_backend||'in-process';
  if($('runtime_sign_backend'))$('runtime_sign_backend').value=saved.sign_backend||'thread';
  if($('runtime_sign_threads'))$('runtime_sign_threads').value=String(saved.sign_intra_op_threads==null?2:saved.sign_intra_op_threads);
 }
 const cameraAvailable=(capabilities.camera_capture&&capabilities.camera_capture.available_backends)||['in-process'];
 const signAvailable=(capabilities.sign_inference&&capabilities.sign_inference.available_backends)||['thread'];
 const cameraProcess=$('runtime_camera_backend')&&$('runtime_camera_backend').querySelector('option[value="process"]');
 const signProcess=$('runtime_sign_backend')&&$('runtime_sign_backend').querySelector('option[value="process"]');
 if(cameraProcess)cameraProcess.disabled=!cameraAvailable.includes('process');
 if(signProcess)signProcess.disabled=!signAvailable.includes('process');
 updateRuntimeSignThreadControl();
 renderRuntimeWorkerRegistry(data.worker_registry,data.workers,saved);
 const notice=$('runtime_execution_restart_status');
 if(notice){
  notice.textContent=data.restart_required
   ?'Restart required. Saved topology differs from the workers selected for this run; active processes have not changed.'
   :'Saved topology matches the active run. Backend selections take effect at application startup.';
  notice.dataset.tone=data.restart_required?'warning':'normal';
 }
 const page=$('stream_settings_center');
 if(page)page.dataset.runtimeExecutionRestartRequired=data.restart_required?'true':'false';
}
async function refreshRuntimeExecutionSettings(options){
 const opts=options||{};
 const data=await api('/api/runtime-execution');
 hydrateRuntimeExecution(data,!!opts.preserveDrafts);
 return data;
}
window.refreshRuntimeExecutionSettings=refreshRuntimeExecutionSettings;
async function loadSettingsCenterValues(){
 const responses=await Promise.all([
  api('/api/vision/tuning'),api('/get_advanced'),api('/api/runtime-execution')
 ]);
 hydrateVisionSettings(responses[0],false);
 hydrateAdvancedSettings(responses[1]);
 hydrateRuntimeExecution(responses[2],false);
 if(typeof window.captureRobotSettingsSavedValues==='function')window.captureRobotSettingsSavedValues(null,true);
 if(typeof window.refreshRobotSettingsDirtyState==='function')window.refreshRobotSettingsDirtyState();
 msg('wb_vision_status','Loaded current vision, motion and execution settings. Backend changes require a restart.');
 return true;
}
window.loadSettingsCenterValues=loadSettingsCenterValues;
function updateDetectorControls(){
 const detector=$('wb_detector').value;
 const classical=detector==='default';
 $('wb_blsf_fields').hidden=mode!=='city'||detector!=='blsf-beta';
 $('wb_lane_method_row').hidden=!classical;
 $('wb_lane_method').disabled=!classical;
 $('wb_detector_help').textContent=mode==='city'
  ?'BLSF beta is a separate startup-selected pipeline and requires restart. Classical/Hough uses the Legacy/Sobel selector below.'
  :'Race ML selection requires restart. The Legacy/Sobel selector applies only to the classical Hough pipeline.';
 $('wb_lane_method_help').textContent=classical
  ?'Sobel gradient + Hough is active when Legacy is off. Method and lane threshold changes are saved immediately and consumed by subsequent perception frames; no restart is required.'
  :'This setting is saved but is not used by the currently selected pipeline.';
}
function readVision(){
 const s={};hough.forEach(([k,id])=>s[k]=Number($(id).value));
 s.OLD_METHOD=$('wb_lane_method').value==='legacy';
 s.HOUGH_MORPH_CLOSE=$('wb_hough_morph').checked;s.SIGN_AREA_FILTER_ENABLED=$('wb_sign_area_enabled').checked;
 s.SVM_TEMPORAL_TRACKING_ENABLED=$('wb_svm_temporal_tracking_enabled').checked;
 if(mode==='city'&&$('wb_sign_detector_method'))s.SIGN_DETECTOR_METHOD=$('wb_sign_detector_method').value;
 s.HALL_LINE_TRACKING_ENABLED=$('wb_hall_tracking_enabled').checked;
 s.HALL_LINE_TRACKING_MAX_MISSED=Number($('wb_hall_tracking_max_missed').value);
 s.HALL_LINE_TRACKING_REACQUIRE_FRAMES=Number($('wb_hall_tracking_reacquire_frames').value);
 s.SIGN_AREA_MIN_PX2=Number($('wb_sign_min_area').value);s.SIGN_AREA_FILTER_TARGETS=$('wb_sign_targets').value.split(',').map(v=>v.trim()).filter(Boolean);
 if(mode==='city'){blsf.forEach(([k,id])=>s[k]=Number($(id).value));s.CITY_LANE_DETECTOR=$('wb_detector').value;}
 else s.USE_ML_LANE_DETECTOR=$('wb_detector').value==='ml';
 return s;
}
async function applyVision(){
 if(!writable)throw new Error('Stream is read-only.');
 const settings=readVision();Object.keys(settings).forEach(k=>{if(typeof settings[k]==='number'&&!Number.isFinite(settings[k]))throw new Error(k+' must be finite.');});
 let d;
 try{d=await api('/api/vision/tuning',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({settings})});}
 catch(error){
  await refreshVision();
  throw error;
 }
 if(Number.isFinite(Number(settings.LANE_THRESHOLD))){
  const threshold=String(settings.LANE_THRESHOLD);
  const legacyInput=$('lane_threshold');
  if(legacyInput)legacyInput.value=threshold;
 }
 const restart=d.restart_required||[];
 const laneMethod=settings.OLD_METHOD?'Legacy threshold + Canny + Hough':'Sobel gradient + Hough';
 const messages=[];
 if(restart.length)messages.push('Restart required for: '+restart.join(', ')+'.');
 if(d.live_sign_detector)messages.push('Traffic sign detector switched live to '+String(settings.SIGN_DETECTOR_METHOD||'yolo').toUpperCase()+'.');
 else if(d.sign_detector_pending)messages.push('Sign detector method saved; it will be used when sign vision is enabled.');
 if(!restart.length&&!d.live_hough_settings&&!d.live_line_tracking_settings&&!d.live_sign_detector&&!d.sign_detector_pending){
  messages.push('Saved. The selected pipeline does not use the Legacy/Sobel and Hough settings.');
 }else if(d.live_hough_settings){
  messages.push('Lane detector settings are live in the Classical/Hough pipeline.');
 }else if(d.live_line_tracking_settings){
  messages.push('Hall association settings are read live by the detector.');
 }
 const message=messages.length?'Saved. '+messages.join(' '):'Saved.';
 if(typeof window.markRobotSettingsSaved==='function'){
  ['perception','tracking','sign-vision'].forEach(function(group){window.markRobotSettingsSaved(group);});
 }
 msg('wb_vision_status',message);if(typeof window.showToast==='function')window.showToast(message);
}
async function applyAllRobotSettings(){
 if(!writable)throw new Error('Stream is read-only.');
 const button=$('stream_settings_apply_all'),statusId='wb_vision_status';
 const initialGroups=typeof window.getRobotSettingsDirtyGroups==='function'?window.getRobotSettingsDirtyGroups():[];
 if(!initialGroups.length){
  msg(statusId,'All Settings center values already match the saved configuration.');
  if(typeof window.showToast==='function')window.showToast('No unsaved settings to apply.');
  return;
 }
 if(button){button.disabled=true;button.dataset.originalLabel=button.textContent;button.textContent='Saving…';}
 const saved=[],failed=[];
 function markSaved(groups){
  groups.forEach(function(group){
   if(typeof window.markRobotSettingsSaved==='function')window.markRobotSettingsSaved(group);
   if(saved.indexOf(group)<0)saved.push(group);
  });
 }
 function numberValue(id,label,integer){
  const input=$(id);if(!input)throw new Error(label+' control is unavailable.');
  const raw=String(input.value==null?'':input.value).trim();
  if(!raw)throw new Error(label+' is required.');
  const value=Number(raw);
  if(!Number.isFinite(value)||(integer&&!Number.isInteger(value)))throw new Error(label+' must be a valid '+(integer?'integer':'number')+'.');
  return value;
 }
 function optionalPositiveNumberValue(id,label){
  const input=$(id);if(!input)throw new Error(label+' control is unavailable.');
  const raw=String(input.value==null?'':input.value).trim();
  if(!raw)return null;
  const value=Number(raw);
  if(!Number.isFinite(value)||value<=0)throw new Error(label+' must be a positive finite number or left blank.');
  return value;
 }
 function optionalNumericValue(id,label){
  const input=$(id);if(!input)throw new Error(label+' control is unavailable.');
  const raw=String(input.value==null?'':input.value).trim();
  if(!raw)return null;
  const value=Number(raw);
  if(!Number.isFinite(value))throw new Error(label+' must be a finite number or left blank.');
  return value;
 }
 const visionGroups=initialGroups.filter(function(group){return ['perception','tracking','sign-vision'].indexOf(group)>=0;});
 if(visionGroups.length){
  try{
   const settings=readVision();
   Object.keys(settings).forEach(function(key){if(typeof settings[key]==='number'&&!Number.isFinite(settings[key]))throw new Error(key+' must be finite.');});
   const result=await api('/api/vision/tuning',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({settings})});
   if(result.success!==true)throw new Error(result.message||'Vision settings were not accepted.');
   if(Number.isFinite(Number(settings.LANE_THRESHOLD))&&$('lane_threshold'))$('lane_threshold').value=String(settings.LANE_THRESHOLD);
   markSaved(visionGroups);
   const restart=result.restart_required||[];
   const messages=[];
   if(restart.length)messages.push('Restart required for: '+restart.join(', ')+'.');
   if(result.live_sign_detector)messages.push('Traffic sign detector switched live to '+String(settings.SIGN_DETECTOR_METHOD||'yolo').toUpperCase()+'.');
   else if(result.sign_detector_pending)messages.push('Selected sign detector will be used when sign vision is enabled.');
   if(result.live_hough_settings)messages.push('Classical/Hough lane settings are live.');
   if(result.live_line_tracking_settings)messages.push('Hall association settings are live.');
   if((result.inactive_settings||[]).indexOf('SVM_TEMPORAL_TRACKING_ENABLED')>=0)messages.push('SVM temporal tracking is saved but inactive while the YOLO detector is selected; it is used only when SIGN_DETECTOR_METHOD is svm.');
   if(!messages.length)messages.push('Lane detection, line tracking and sign-filter settings saved.');
   msg(statusId,'Vision settings saved. '+messages.join(' '));
  }catch(error){failed.push('Vision / tracking: '+error.message);}
 }
 const safeGroups=initialGroups.filter(function(group){return ['crosswalk','signs','motion-hardcode'].indexOf(group)>=0;});
 if(safeGroups.length){
  try{
   const payload={};
   if(safeGroups.indexOf('crosswalk')>=0){
    payload.CROSSWALK_THRESHOLD=numberValue('cross_thresh','Crosswalk threshold',true);
    payload.CROSSWALK_SLEEP=numberValue('crosswalk_sleep','Crosswalk wait',false);
    payload.CROSSWALK_THRESH_SPEND=numberValue('crosswalk_thresh_spend','Crosswalk cooldown',false);
    if(mode==='city'){
     payload.CROSSWALK_VERTICAL_MIN_LINES=numberValue('crosswalk_vertical_min_lines','Minimum vertical lines',true);
     payload.CROSSWALK_HORIZONTAL_MIN_LINES=numberValue('crosswalk_horizontal_min_lines','Minimum horizontal lines',true);
     payload.CROSSWALK_HORIZONTAL_ANGLE_TOLERANCE_DEG=numberValue('crosswalk_horizontal_angle','Horizontal angle tolerance',false);
     payload.CROSSWALK_VERTICAL_ANGLE_TOLERANCE_DEG=numberValue('crosswalk_vertical_angle','Vertical angle tolerance',false);
     payload.CROSSWALK_MIN_LINE_LENGTH_RATIO=numberValue('crosswalk_min_line_ratio','Minimum line length ratio',false);
     payload.CROSSWALK_MIN_LINE_LENGTH_PX=numberValue('crosswalk_min_line_px','Minimum line length in pixels',true);
     payload.CROSSWALK_MIN_BOTTOM_DISTANCE_RATIO=numberValue('crosswalk_bottom_ratio','Lowest horizontal stripe ratio',false);
     payload.CROSSWALK_CANNY_LOW_THRESHOLD=numberValue('crosswalk_canny_low','Canny low threshold',true);
     payload.CROSSWALK_CANNY_HIGH_THRESHOLD=numberValue('crosswalk_canny_high','Canny high threshold',true);
     payload.CROSSWALK_HOUGH_THRESHOLD=numberValue('crosswalk_hough_threshold','Hough vote threshold',true);
     payload.CROSSWALK_HOUGH_MIN_LINE_LENGTH=numberValue('crosswalk_hough_min_line','Hough minimum line length',true);
     payload.CROSSWALK_HOUGH_MAX_LINE_GAP=numberValue('crosswalk_hough_max_gap','Hough maximum line gap',true);
     payload.CW_OLD_METHOD=$('crosswalk_old_method').checked;
    }
   }
   if(safeGroups.indexOf('signs')>=0){
    payload.READ_SIGN_THRESHOLD=numberValue('read_sign_threshold','Read sign threshold',true);
    payload.YOLO_CONFIDENCE_THRESHOLD=numberValue('yolo_confidence_threshold','YOLO confidence threshold',false);
    payload.SVM_REJECTION_THRESHOLD=numberValue('svm_rejection_threshold','SVM rejection threshold multiplier',false);
    payload.TURN_RIGHT=numberValue('turn_right','Turn right level',true);
    payload.TURN_LEFT=numberValue('turn_left','Turn left level',true);
    payload.STRAIGHT=numberValue('straight','Straight level',true);
    payload.STOP=numberValue('stop_lvl','Stop level',true);
    payload.WITH_SIGN=$('with_sign').checked;
    payload.WITH_APRILTAG=$('with_apriltag').checked;
   }
   if(safeGroups.indexOf('motion-hardcode')>=0)payload.HARDCODE_SPEED=numberValue('ext_motion_hardcode_speed','HARDCODE_SPEED',true);
   if(typeof window.sendAdvancedSettings!=='function')throw new Error('Advanced settings save service is unavailable.');
   const result=await window.sendAdvancedSettings(payload,{allowWhileSettingsOpen:true,silent:true});
   if(!result)throw new Error('The server rejected the advanced settings. Check the validation message and retry.');
   if(payload.HARDCODE_SPEED!=null){
    ['ext_motion_hardcode_speed_legacy','maneuver_hardcode_speed'].forEach(function(id){if($(id))$(id).value=String(payload.HARDCODE_SPEED);});
   }
   markSaved(safeGroups);
  }catch(error){failed.push('Crosswalk / signs / hardcode default: '+error.message);}
 }
 const runtimeGroups=initialGroups.filter(function(group){return group==='runtime';});
 if(runtimeGroups.length){
  try{
   const cameraBackend=$('runtime_camera_backend').value;
   const signBackend=$('runtime_sign_backend').value;
   const signThreads=numberValue('runtime_sign_threads','Sign inference ONNX intra-op threads',true);
   if(signThreads<1||signThreads>64)throw new Error('Sign inference thread budget must be between 1 and 64.');
   const result=await api('/api/runtime-execution',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    schema_version:1,camera_backend:cameraBackend,sign_backend:signBackend,sign_intra_op_threads:signThreads
   })});
   if(result.success!==true)throw new Error(result.message||'Runtime execution settings were not accepted.');
   hydrateRuntimeExecution(result,false);
   markSaved(runtimeGroups);
   msg(statusId,result.restart_required
    ?'Runtime execution profile saved. Restart the application to use the selected backends; active workers were not changed.'
    :'Runtime execution profile saved. The selection matches the active run.');
  }catch(error){failed.push('Runtime execution: '+error.message);}
 }
 const safetyGroups=initialGroups.filter(function(group){return [
  'safety-lane-policy','safety-confidence','safety-adaptive','safety-front-sensor',
  'safety-reverse-braking','safety-lane-loss','safety-lane-tuning'
 ].indexOf(group)>=0;});
 if(safetyGroups.length){
  try{
   const payload={};
   if(safetyGroups.indexOf('safety-lane-policy')>=0){
    if(mode==='city')payload.CITY_LANE_SAFETY_STOP_ENABLED=$('ext_city_lane_safety_stop_enabled').checked;
    else payload.RACE_LANE_SAFETY_STOP_ENABLED=$('ext_race_lane_safety_stop_enabled').checked;
   }
   if(safetyGroups.indexOf('safety-confidence')>=0){
    payload.CONFIDENCE_AWARE_ENABLED=$('ext_confidence_aware_enabled').checked;
    payload.CONFIDENCE_SLOW_THRESHOLD=numberValue('ext_confidence_slow_threshold','Confidence slow threshold',false);
    payload.CONFIDENCE_STOP_THRESHOLD=numberValue('ext_confidence_stop_threshold','Confidence stop threshold',false);
    if(!(payload.CONFIDENCE_STOP_THRESHOLD>=0&&payload.CONFIDENCE_STOP_THRESHOLD<payload.CONFIDENCE_SLOW_THRESHOLD&&payload.CONFIDENCE_SLOW_THRESHOLD<=1)){
     throw new Error('Confidence thresholds must satisfy 0 ≤ STOP < SLOW ≤ 1.');
    }
   }
   if(safetyGroups.indexOf('safety-adaptive')>=0){
    payload.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED=$('ext_adaptive_obstacle_avoidance_enabled').checked;
    payload.OBSTACLE_TRIGGER_DISTANCE_CM=numberValue('ext_adaptive_trigger_distance','Obstacle assessment distance',false);
    payload.OBSTACLE_STOP_DISTANCE_CM=numberValue('ext_adaptive_stop_distance','Firmware emergency stop threshold',false);
    payload.OBSTACLE_LANE_WIDTH_CM=optionalPositiveNumberValue('ext_adaptive_lane_width','Measured lane width');
    payload.OBSTACLE_ROBOT_WIDTH_CM=optionalPositiveNumberValue('ext_adaptive_robot_width','Measured robot width');
    payload.OBSTACLE_CLEARANCE_CM=optionalPositiveNumberValue('ext_adaptive_clearance','Required side clearance');
    payload.ENCODER_PULSE_DISTANCE_CM=optionalPositiveNumberValue('ext_adaptive_pulse_distance','Measured encoder pulse distance');
    payload.ENCODER_WHEELBASE_CM=optionalPositiveNumberValue('ext_adaptive_wheelbase','Measured wheelbase');
    payload.ENCODER_ROAD_ANGLE_MIN_DEG=optionalNumericValue('ext_adaptive_road_angle_min','Road-wheel angle at servo minimum');
    payload.ENCODER_ROAD_ANGLE_MAX_DEG=optionalNumericValue('ext_adaptive_road_angle_max','Road-wheel angle at servo maximum');
    if(payload.ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED){
     if(payload.OBSTACLE_LANE_WIDTH_CM==null||payload.OBSTACLE_ROBOT_WIDTH_CM==null||payload.OBSTACLE_CLEARANCE_CM==null){
      throw new Error('Measure and enter lane width, robot width and side clearance before enabling Adaptive obstacle avoidance.');
     }
     if(payload.OBSTACLE_LANE_WIDTH_CM<=payload.OBSTACLE_ROBOT_WIDTH_CM+2*payload.OBSTACLE_CLEARANCE_CM){
      throw new Error('Measured lane width must exceed robot width plus twice the required side clearance.');
     }
     if(payload.OBSTACLE_STOP_DISTANCE_CM>=payload.OBSTACLE_TRIGGER_DISTANCE_CM){
      throw new Error('Emergency stop distance must be smaller than obstacle trigger distance.');
     }
     if(payload.ENCODER_PULSE_DISTANCE_CM==null||payload.ENCODER_WHEELBASE_CM==null||
        payload.ENCODER_ROAD_ANGLE_MIN_DEG==null||payload.ENCODER_ROAD_ANGLE_MAX_DEG==null){
      throw new Error('Measure and enter encoder pulse distance, wheelbase and both road-wheel angles before enabling Adaptive obstacle avoidance.');
     }
     if(!(payload.ENCODER_ROAD_ANGLE_MIN_DEG<0&&payload.ENCODER_ROAD_ANGLE_MAX_DEG>0)){
      throw new Error('Measured road-wheel angles must straddle zero degrees.');
     }
    }
   }
   if(safetyGroups.indexOf('safety-front-sensor')>=0){
    if(mode==='city')payload.CITY_FRONT_SENSOR_GUARD_ENABLED=$('ext_city_front_sensor_guard_enabled').checked;
    else payload.RACE_FRONT_SENSOR_GUARD_ENABLED=$('ext_race_front_sensor_guard_enabled').checked;
   }
   if(safetyGroups.indexOf('safety-reverse-braking')>=0)payload.REVERSE_BRAKING_ENABLED=$('ext_reverse_braking_enabled').checked;
   if(safetyGroups.indexOf('safety-lane-loss')>=0){
    payload.LANE_LOSS_PULSE_RECOVERY_ENABLED=$('ext_lane_loss_recovery_enabled').checked;
    payload.LANE_LOSS_RECOVERY_PULSES=numberValue('ext_lane_loss_recovery_pulses','Lane-loss encoder pulse target',true);
    payload.LANE_LOSS_RECOVERY_SPEED=numberValue('ext_lane_loss_recovery_speed','Lane-loss recovery PWM',true);
    payload.LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S=numberValue('ext_lane_loss_recovery_no_progress','Encoder no-progress timeout',false);
    payload.LANE_LOSS_RECOVERY_MAX_DURATION_S=numberValue('ext_lane_loss_recovery_max_duration','Maximum recovery duration',false);
   }
   if(safetyGroups.indexOf('safety-lane-tuning')>=0){
    payload.LANE_FRAME_MAX_AGE=numberValue('ext_lane_tune_frame_age','Maximum accepted camera-frame age',false);
    payload.LANE_LOSS_MAX_SECONDS=numberValue('ext_lane_tune_loss_grace','Lane-dropout grace',false);
    payload.LANE_SINGLE_SPEED_FACTOR=numberValue('ext_lane_tune_single_factor','Single-boundary speed fraction',false);
    payload.LANE_LOSS_SPEED_FACTOR=numberValue('ext_lane_tune_loss_factor','Temporary lane-loss speed fraction',false);
    payload.LANE_RECOVERY_SPEED_STEP=numberValue('ext_lane_tune_recovery_step','Recovery PWM increment',true);
    payload.LANE_RESUME_FULL_FRAMES=numberValue('ext_lane_tune_resume_full','Full-lane resume frames',true);
    payload.LANE_RESUME_SINGLE_FRAMES=numberValue('ext_lane_tune_resume_single','Single-boundary resume frames',true);
    payload.LANE_STARTUP_MIN_SPEED=numberValue('ext_lane_tune_startup_floor','Initial recovery PWM floor',true);
   }
   const result=await window.sendAdvancedSettings(payload,{allowWhileSettingsOpen:true,silent:true});
   if(!result)throw new Error('The server rejected the safety settings. Keep the robot in STOP and check hardware/telemetry requirements.');
   markSaved(safetyGroups);
   if(safetyGroups.indexOf('safety-lane-policy')>=0&&$('ext_lane_safety_policy_status')){
    const enabled=mode==='city'?!!payload.CITY_LANE_SAFETY_STOP_ENABLED:!!payload.RACE_LANE_SAFETY_STOP_ENABLED;
    $('ext_lane_safety_policy_status').textContent='Saved. Lane-loss STOP policy '+(enabled?'enabled':'disabled')+'.';
   }
   if(safetyGroups.indexOf('safety-confidence')>=0&&$('ext_confidence_aware_status'))$('ext_confidence_aware_status').textContent='Saved. Restart '+mode.toUpperCase()+' for the confidence estimator to be rebuilt.';
   if(safetyGroups.indexOf('safety-adaptive')>=0&&$('ext_adaptive_obstacle_status'))$('ext_adaptive_obstacle_status').textContent='Saved. Restart Race to negotiate ODOM2 and adaptive actuator ownership.';
   if(safetyGroups.indexOf('safety-front-sensor')>=0&&$('ext_front_sensor_guard_status'))$('ext_front_sensor_guard_status').textContent='Saved. Arduino acknowledged the active mode front-sensor guard.';
   if(safetyGroups.indexOf('safety-reverse-braking')>=0&&$('ext_reverse_braking_status'))$('ext_reverse_braking_status').textContent='Saved and acknowledged by Arduino. The option will be synchronized again at startup.';
   if(safetyGroups.indexOf('safety-lane-loss')>=0&&$('ext_lane_loss_recovery_status'))$('ext_lane_loss_recovery_status').textContent='Saved. Restart '+mode.toUpperCase()+' to initialize ODOM1.';
   if(safetyGroups.indexOf('safety-lane-tuning')>=0&&$('ext_lane_tuning_status'))$('ext_lane_tuning_status').textContent='Saved. Lane-policy tuning is active immediately in the current '+mode.toUpperCase()+' loop.';
  }catch(error){failed.push('Safety systems: '+error.message);}
 }
 const motionGroups=initialGroups.filter(function(group){return ['motion-speed','motion-servo'].indexOf(group)>=0;});
 if(motionGroups.length){
  try{
   const payload={};
   if(motionGroups.indexOf('motion-speed')>=0)payload.SPEED=numberValue('ext_motion_speed','SPEED',true);
   if(motionGroups.indexOf('motion-servo')>=0){
    payload.SERVO_CENTER=numberValue('ext_servo_center','SERVO_CENTER',true);
    payload.SERVO_DIRECTION=$('ext_servo_direction').value;
   }
   const result=await window.sendAdvancedSettings(payload,{allowWhileSettingsOpen:true,silent:true});
   if(!result)throw new Error('The server rejected the motion settings. Check the value ranges and active-mode validation.');
   markSaved(motionGroups);
   if(motionGroups.indexOf('motion-speed')>=0&&$('ext_motion_speed_status'))$('ext_motion_speed_status').textContent='Saved. SPEED changes are accepted only in STOP; the new PWM is used after an explicit Resume.';
   if(motionGroups.indexOf('motion-servo')>=0&&$('ext_servo_center_status'))$('ext_servo_center_status').textContent='Servo center and direction saved. Direction changes require STOP; no movement command was issued.';
  }catch(error){failed.push('Motion safety settings: '+error.message);}
 }
 if(typeof window.refreshRobotSettingsDirtyState==='function')window.refreshRobotSettingsDirtyState();
 const remaining=typeof window.getRobotSettingsDirtyGroups==='function'?window.getRobotSettingsDirtyGroups():[];
 if(button){button.disabled=false;button.textContent=button.dataset.originalLabel||'Apply & Save';delete button.dataset.originalLabel;}
 if(failed.length){
  msg(statusId,(saved.length?'Saved '+saved.join(', ')+'. ':'')+'Still unsaved: '+failed.join(' · '),true);
  if(typeof window.showToast==='function')window.showToast(saved.length?'Some settings were saved; others remain unsaved.':'Settings were not saved: '+failed.join(' · '));
  return;
 }
 msg(statusId,remaining.length?'Some changes are still unsaved: '+remaining.join(', '):'All changed Settings center values have been saved.');
 if(typeof window.showToast==='function')window.showToast(remaining.length?'Some settings still need saving.':'All changed settings saved successfully.');
}
window.applyAllRobotSettings=applyAllRobotSettings;

function frameUrl(){
 if(typeof lastFrameImage==='undefined'||!lastFrameImage||!lastFrameImage.complete||!lastFrameImage.naturalWidth)throw new Error('No decoded camera frame is available.');
 const scale=Math.min(1,1280/lastFrameImage.naturalWidth),c=document.createElement('canvas');c.width=Math.max(1,Math.round(lastFrameImage.naturalWidth*scale));c.height=Math.max(1,Math.round(lastFrameImage.naturalHeight*scale));
 c.getContext('2d').drawImage(lastFrameImage,0,0,c.width,c.height);return c.toDataURL('image/jpeg',.84);
}
async function preview(){
 $('wb_preview_btn').disabled=true;msg('wb_preview_status','Analyzing one submitted frame. No motor commands are sent.');
 try{
  const d=await api('/api/vision/preview',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({image:frameUrl(),settings:readVision()})});
  previewImages=d.stages||{};const root=$('wb_stage_gallery');root.replaceChildren();
  const labels={input:'Input frame',bev:'BEV / working frame',weighted_gray:'Weighted grayscale',local_threshold:'Local threshold',binary:'Binary lane mask',left_edges:'Left ROI edge map',right_edges:'Right ROI edge map',candidates:'Hough candidates + top line',angle_filtered_segments:'BLSF angle-filtered segments',selected_lane_fits:'Selected BLSF fits'};
  Object.keys(previewImages).forEach(key=>{const card=document.createElement('div');card.className='wb-stage-card';const title=document.createElement('strong');title.textContent=labels[key]||key.replace(/_/g,' ');card.appendChild(title);const img=document.createElement('img');img.alt=title.textContent;img.loading='lazy';img.src=previewImages[key];card.appendChild(img);const btn=document.createElement('button');btn.type='button';btn.className='ghost';btn.textContent='Open image';btn.onclick=()=>window.open(previewImages[key],'_blank','noopener');card.appendChild(btn);root.appendChild(card);});
  msg('wb_preview_summary',JSON.stringify(d.summary,null,2));msg('wb_preview_status','Preview complete. Diagnostics correspond to this submitted frame, not a nonstop live detector stream.');
 }catch(e){msg('wb_preview_status','Preview failed: '+e.message,true);}
 finally{$('wb_preview_btn').disabled=false;}
}
async function refreshLiveDebug(){
 if(liveRequest||(typeof window.isStreamSettingsCenterOpen==='function'&&window.isStreamSettingsCenterOpen()))return;
 liveRequest=true;
 try{
  const requested=$('wb_live_stage').value||'annotated';
  const d=await api('/api/vision/live?stage='+encodeURIComponent(requested));
  const select=$('wb_live_stage'),available=Array.isArray(d.stages)?d.stages:[];
  if(available.length){
   const current=select.value;select.replaceChildren();
   const labels={annotated:'Rendered runtime geometry',combined:'Detector frame',rl_edges:'Right ROI edges',ll_edges:'Left ROI edges',cw_edges:'Crosswalk edges',binary:'BLSF binary mask',candidates:'Runtime candidates',angle_filtered_segments:'BLSF angle-filtered segments'};
   available.forEach(key=>{const option=document.createElement('option');option.value=key;option.textContent=labels[key]||key.replace(/_/g,' ');select.appendChild(option);});
   select.value=available.includes(current)?current:(available.includes('annotated')?'annotated':available[0]);
  }
  const image=$('wb_live_image');
  const freshness=String(d.summary&&d.summary.freshness||'unknown');
  const age=Number(d.summary&&d.summary.age_ms);
  const ageLabel=Number.isFinite(age)?' · result age '+age.toFixed(0)+' ms':'';
  if(!d.available){
   liveStageImage=null;liveStageName=null;image.hidden=true;image.removeAttribute('src');
   const stateLabel=freshness==='stale'?'STALE runtime result':'Runtime result';
   msg('wb_live_status',stateLabel+ageLabel+' · '+(d.reason||'No image-shaped runtime diagnostics are available yet.'),freshness==='stale');
   msg('wb_live_summary',JSON.stringify(d.summary||{},null,2));return;
  }
  if(d.stage&&select.value!==d.stage)select.value=d.stage;
  liveStageImage=d.stage_image;liveStageName=d.stage;image.src=d.stage_image;image.hidden=false;
  msg('wb_live_status',(freshness==='stale'?'STALE runtime stage: ':'Actual runtime stage: ')+d.stage+ageLabel+(d.requested_stage_available===false?' · requested stage unavailable; showing fallback':''),freshness==='stale');
  msg('wb_live_summary',JSON.stringify(d.summary||{},null,2));
 }catch(error){msg('wb_live_status','Live debug unavailable: '+error.message,true);}
 finally{liveRequest=false;}
}
function updateLiveTimer(){
 if(liveTimer){clearInterval(liveTimer);liveTimer=null;}
 const auto=$('wb_live_auto'),panel=$('ext_vision_lab_panel');
 const settingsOpen=typeof window.isStreamSettingsCenterOpen==='function'&&window.isStreamSettingsCenterOpen();
 if(!settingsOpen&&auto&&auto.checked&&panel&&panel.open){
  liveTimer=setInterval(function(){
   const settingsVisible=typeof window.isStreamSettingsCenterOpen==='function'&&window.isStreamSettingsCenterOpen();
   if(document.visibilityState==='visible'&&!settingsVisible&&$('wb_live_auto').checked&&$('ext_vision_lab_panel').open)refreshLiveDebug();
  },1500);
 }
}
window.setRobotSettingsPanelVisible=function(visible){
 if(visible){if(liveTimer){clearInterval(liveTimer);liveTimer=null;}}
 else updateLiveTimer();
};
async function refreshProfiles(){
 try{
  const d=await api('/api/profiles'),sel=$('wb_profile_select');sel.replaceChildren();
  if(!(d.profiles||[]).length){const o=document.createElement('option');o.value='';o.textContent='No complete profiles';sel.appendChild(o);}
  (d.profiles||[]).forEach(p=>{const o=document.createElement('option');o.value=p.name;o.textContent=p.name+' · '+new Date(p.saved_at*1000).toLocaleString();sel.appendChild(o);});
  if(d.active_profile)sel.value=d.active_profile;msg('wb_profile_status',(d.profiles||[]).length+' profile(s) · active: '+(d.active_profile||'none'));
 }catch(e){msg('wb_profile_status','Profile list failed: '+e.message,true);}
}
const profileName=()=>(String($('wb_profile_name').value||$('wb_profile_select').value||'').trim());
async function saveProfile(){
 if(!writable)throw new Error('Stream is read-only.');const name=profileName();if(!name)throw new Error('Enter a profile name.');
 const workspace=typeof window.collectStreamWorkspace==='function'?window.collectStreamWorkspace():{};
 await api('/api/profiles',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'save',name,workspace})});
 $('wb_profile_name').value=name;await refreshProfiles();msg('wb_profile_status','Saved "'+name+'": mode config + vision tuning + workspace and annotations.');
}
async function loadProfile(){
 if(!writable)throw new Error('Stream is read-only.');const name=$('wb_profile_select').value||$('wb_profile_name').value.trim();if(!name)throw new Error('Choose a profile.');
 if(!await window.StreamUI.confirm({title:'Load profile "'+name+'"?',message:'Settings will be applied to the active mode. Loading a profile does not issue a movement command or resume motion from STOP.',confirmLabel:'Load profile'}))return;
 const d=await api('/api/profiles',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'load',name})});
 if(typeof window.applyStreamWorkspace==='function')window.applyStreamWorkspace(d.workspace||{});
 await refreshVision();await refreshProfiles();
 const restart=Array.isArray(d.restart_required)?d.restart_required:[];
 const notice=restart.length?'Loaded "'+name+'". Restart required for: '+restart.join(', ')+'. A profile load does not resume motion from STOP.':'Loaded "'+name+'". Settings have been applied; a profile load does not resume motion from STOP.';
 msg('wb_profile_status',notice);
 if(typeof window.showToast==='function')window.showToast(notice);
}
async function deleteProfile(){
 if(!writable)throw new Error('Stream is read-only.');const name=$('wb_profile_select').value||$('wb_profile_name').value.trim();if(!name)throw new Error('Choose a profile.');
 if(!await window.StreamUI.confirm({title:'Delete profile "'+name+'"?',message:'This removes the saved profile. The active robot settings are not changed by deleting a profile.',confirmLabel:'Delete profile',tone:'danger'}))return;
 await api('/api/profiles',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'delete',name})});await refreshProfiles();msg('wb_profile_status','Deleted "'+name+'".');
}
async function exportProfile(){
 const name=$('wb_profile_select').value;if(!name)throw new Error('Choose a profile.');const d=await api('/api/profiles?name='+encodeURIComponent(name));
 const blob=new Blob([JSON.stringify(d.profile,null,2)],{type:'application/json'}),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='stream-profile-'+name.replace(/[^A-Za-z0-9_.-]+/g,'_')+'.json';document.body.appendChild(a);a.click();a.remove();URL.revokeObjectURL(url);
}
async function importProfile(file){
 if(!writable)throw new Error('Stream is read-only.');const profile=JSON.parse(await file.text()),suggested=String(profile.name||file.name.replace(/\.json$/i,'')).slice(0,48);
 const name=window.prompt('Name for imported profile:',suggested);if(!name)return;
 await api('/api/profiles',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'import',name,profile})});await refreshProfiles();$('wb_profile_select').value=name;msg('wb_profile_status','Imported "'+name+'". Load is a separate STOP-gated action.');
}
async function diagnostics(){
 const includeFrame=!!$('wb_diagnostics_include_frame').checked;
 const includeStages=!!$('wb_diagnostics_include_stages').checked;
 const contents=['configuration','Vision settings','runtime/health details','Workspace/profile metadata','and recent log text'];
 if(includeFrame)contents.push('the current camera frame');
 if(includeStages)contents.push('up to 12 Vision stage images');
 if(!confirm('Diagnostics ZIP always includes '+contents.join(', ')+'. File paths and robot/environment details may be present. Log secret redaction is best-effort, not anonymization; inspect the archive before sharing. Continue?'))return;
 $('wb_diagnostics_btn').disabled=true;
 const frameOption=$('wb_diagnostics_include_frame'),stagesOption=$('wb_diagnostics_include_stages');
 frameOption.disabled=true;stagesOption.disabled=true;
 msg('wb_diagnostics_status',includeFrame||includeStages?'Collecting selected diagnostic data and text metadata…':'Collecting text/JSON diagnostics only…');
 try{
  let frame=null;
  if(includeFrame){
   try{frame=frameUrl();}catch(error){throw new Error('Could not read the current camera frame: '+(error.message||error));}
   if(!frame)throw new Error('No camera frame is available. Refresh the camera before including it.');
  }
  let stages={};
  if(includeStages){
   const candidates=Object.assign(liveStageImage?{['live_'+String(liveStageName||'stage').replace(/[^a-z0-9_-]/g,'_')]:liveStageImage}:{},previewImages);
   stages=Object.fromEntries(Object.entries(candidates).slice(0,12));
  }
  const r=await nativeFetch('/api/diagnostics/bundle',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({include_frame:includeFrame,include_stages:includeStages,frame,stages})});
  if(!r.ok){const d=await r.json().catch(()=>({}));throw new Error(d.message||('HTTP '+r.status));}
  const blob=await r.blob(),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='stream-diagnostics.zip';document.body.appendChild(a);a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),0);
  msg('wb_diagnostics_status',includeFrame||includeStages?'ZIP exported with selected images. Redaction is best-effort; inspect it before sharing.':'Text-only diagnostics ZIP exported. It still contains configuration and logs; inspect it before sharing.');
 }catch(e){msg('wb_diagnostics_status','Export failed: '+(e.message||e),true);}
 finally{$('wb_diagnostics_btn').disabled=!writable;frameOption.disabled=false;stagesOption.disabled=false;}
}
function cursor(e){
 const c=$('video_canvas'),r=c&&c.getBoundingClientRect();if(!c||!r||!r.width||!r.height)return;
 const x=(e.clientX-r.left)*c.width/r.width,y=(e.clientY-r.top)*c.height/r.height;let b=null;
 try{if(typeof getImgBounds==='function')b=getImgBounds();}catch(_){}
 if(b&&b.iw>0&&b.ih>0){
  const u=(x-b.ix)/b.iw,v=(y-b.iy)/b.ih,w=Number(frameSourceWidth)||Number(lastFrameImage&&lastFrameImage.naturalWidth)||c.width,h=Number(frameSourceHeight)||Number(lastFrameImage&&lastFrameImage.naturalHeight)||c.height;
  const outside=u<0||u>1||v<0||v>1,description=outside?'Extrapolated from frame origin (0,0); pointer outside visible frame.':'Image-relative pixel coordinates.';
  $('cad_cursor_x').textContent='X: '+Math.round(u*w)+' px';$('cad_cursor_y').textContent='Y: '+Math.round(v*h)+' px';
  $('cad_cursor_u').textContent='U: '+(u*100).toFixed(1)+'%';$('cad_cursor_v').textContent='V: '+(v*100).toFixed(1)+'%';
  $('cad_cursor_z').textContent='Z: — (camera depth unavailable)';
  ['cad_cursor_x','cad_cursor_y','cad_cursor_u','cad_cursor_v'].forEach(id=>{if($(id))$(id).title=description;});
 }else{
  $('cad_cursor_x').textContent='X: '+Math.round(x)+' canvas px';$('cad_cursor_y').textContent='Y: '+Math.round(y)+' canvas px';
  $('cad_cursor_u').textContent='U: —';$('cad_cursor_v').textContent='V: —';$('cad_cursor_z').textContent='Z: — (camera depth unavailable)';
 }
}
function bind(id,fn,target){if($(id))$(id).addEventListener('click',()=>Promise.resolve().then(fn).catch(e=>msg(target||'wb_diagnostics_status',e.message,true)));}
document.addEventListener('DOMContentLoaded',function(){
 if($('wb_detector'))$('wb_detector').addEventListener('change',updateDetectorControls);
 if($('runtime_sign_backend'))$('runtime_sign_backend').addEventListener('change',updateRuntimeSignThreadControl);
 updateRuntimeSignThreadControl();
 bind('stream_settings_apply_all',applyAllRobotSettings,'wb_vision_status');bind('wb_preview_btn',preview,'wb_preview_status');
 const runtimeRefresh=$('runtime_refresh_status');if(runtimeRefresh)runtimeRefresh.addEventListener('click',function(){
  refreshRuntimeExecutionSettings({preserveDrafts:true}).then(function(){msg('runtime_execution_restart_status','Worker status refreshed. Saved changes still require a restart.',false);}).catch(function(error){msg('runtime_execution_restart_status','Refresh failed: '+error.message,true);});
 });
 bind('wb_live_refresh',refreshLiveDebug,'wb_live_status');
 if($('wb_live_stage'))$('wb_live_stage').addEventListener('change',refreshLiveDebug);
 if($('wb_live_auto'))$('wb_live_auto').addEventListener('change',function(){updateLiveTimer();if(this.checked)refreshLiveDebug();});
 if($('ext_vision_lab_panel'))$('ext_vision_lab_panel').addEventListener('toggle',function(){updateLiveTimer();if(this.open)refreshLiveDebug();});
 document.addEventListener('visibilitychange',function(){if(document.visibilityState==='visible'&&$('wb_live_auto')&&$('wb_live_auto').checked)refreshLiveDebug();});
 bind('wb_profile_save',saveProfile,'wb_profile_status');bind('wb_profile_load',loadProfile,'wb_profile_status');bind('wb_profile_delete',deleteProfile,'wb_profile_status');bind('wb_profile_export',exportProfile,'wb_profile_status');
 bind('wb_profile_import',()=>$('wb_profile_file').click(),'wb_profile_status');
 if($('wb_profile_file'))$('wb_profile_file').addEventListener('change',function(){const f=this.files&&this.files[0];if(f)importProfile(f).catch(e=>msg('wb_profile_status',e.message,true));this.value='';});
 bind('wb_diagnostics_btn',diagnostics,'wb_diagnostics_status');
 if(!writable)['stream_settings_apply_all','wb_profile_save','wb_profile_load','wb_profile_delete','wb_profile_import'].forEach(id=>{if($(id))$(id).disabled=true;});
 const c=$('video_canvas');if(c){c.addEventListener('pointermove',cursor);c.addEventListener('pointerleave',()=>{[['cad_cursor_x','X: —'],['cad_cursor_y','Y: —'],['cad_cursor_u','U: —'],['cad_cursor_v','V: —'],['cad_cursor_z','Z: —']].forEach(([id,value])=>{if($(id))$(id).textContent=value;});});}
 refreshVision();refreshProfiles();refreshLiveDebug();
});
})();
