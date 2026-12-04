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
async function refreshVision(){
 try{
  const d=await api('/api/vision/tuning'),s=d.settings||{};fill(hough,s);if(mode==='city')fill(blsf,s);
  const legacyThreshold=$('lane_threshold');
  if(legacyThreshold&&s.LANE_THRESHOLD!=null)legacyThreshold.value=String(s.LANE_THRESHOLD);
  $('wb_lane_method').value=s.OLD_METHOD?'legacy':'sobel';
  $('wb_hough_morph').checked=!!s.HOUGH_MORPH_CLOSE;$('wb_sign_area_enabled').checked=!!s.SIGN_AREA_FILTER_ENABLED;
  $('wb_hall_tracking_enabled').checked=!!s.HALL_LINE_TRACKING_ENABLED;
  $('wb_hall_tracking_max_missed').value=String(s.HALL_LINE_TRACKING_MAX_MISSED||4);
  $('wb_hall_tracking_reacquire_frames').value=String(s.HALL_LINE_TRACKING_REACQUIRE_FRAMES||1);
  $('wb_sign_min_area').value=String(s.SIGN_AREA_MIN_PX2);$('wb_sign_targets').value=(s.SIGN_AREA_FILTER_TARGETS||['STOP']).join(', ');
  $('wb_detector').value=mode==='city'?(s.CITY_LANE_DETECTOR||'default'):(s.USE_ML_LANE_DETECTOR?'ml':'default');
  const blsfOption=$('wb_detector').querySelector('option[value="blsf-beta"]');if(blsfOption)blsfOption.disabled=mode!=='city';
  const mlOption=$('wb_detector').querySelector('option[value="ml"]');if(mlOption)mlOption.disabled=mode==='city';
  updateDetectorControls();
  const laneMethod=s.OLD_METHOD?'Legacy threshold + Canny + Hough':'Sobel gradient + Hough';
  msg('wb_vision_status','Mode '+d.mode+' · '+laneMethod+' · LANE_THRESHOLD='+s.LANE_THRESHOLD+' · RUN_LVL='+d.run_level+(d.controls_enabled?' · controls enabled':' · read-only')+' · Apply requires RUN_LVL=STOP.');
  if(typeof window.captureRobotSettingsSavedValues==='function')window.captureRobotSettingsSavedValues(['perception','tracking','sign-vision'],true);
 }catch(e){msg('wb_vision_status','Vision settings failed: '+e.message,true);}
}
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
  ?'Sobel gradient + Hough is active when Legacy is off. Method and lane threshold changes require RUN_LVL=STOP before applying, then affect subsequent frames after motion resumes; no restart is required.'
  :'This setting is saved but is not used by the currently selected pipeline.';
}
function readVision(){
 const s={};hough.forEach(([k,id])=>s[k]=Number($(id).value));
 s.OLD_METHOD=$('wb_lane_method').value==='legacy';
 s.HOUGH_MORPH_CLOSE=$('wb_hough_morph').checked;s.SIGN_AREA_FILTER_ENABLED=$('wb_sign_area_enabled').checked;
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
 const message=restart.length
  ?'Saved. Restart required for: '+restart.join(', ')+'.'
  :(d.live_hough_settings
    ?'Saved. '+laneMethod+' and Lane threshold '+settings.LANE_THRESHOLD+' are live in the Classical/Hough pipeline. No restart required; apply only with RUN_LVL=STOP, then resume motion.'
    :(d.live_line_tracking_settings
      ?'Saved; Hall association settings are read live by the detector.'
      :'Saved. The selected pipeline does not use the Legacy/Sobel and Hough settings.'));
 if(typeof window.markRobotSettingsSaved==='function'){
  ['perception','tracking','sign-vision'].forEach(function(group){window.markRobotSettingsSaved(group);});
 }
 msg('wb_vision_status',message);if(typeof window.showToast==='function')window.showToast(message);
}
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
 if(!window.confirm('Load "'+name+'"? RUN_LVL must be STOP. Motion will not resume automatically.'))return;
 const d=await api('/api/profiles',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'load',name})});
 if(typeof window.applyStreamWorkspace==='function')window.applyStreamWorkspace(d.workspace||{});
 await refreshVision();await refreshProfiles();
 const restart=Array.isArray(d.restart_required)?d.restart_required:[];
 const notice=restart.length?'Loaded "'+name+'". Restart required for: '+restart.join(', ')+'. Robot motion remains stopped.':'Loaded "'+name+'". Robot motion remains stopped.';
 msg('wb_profile_status',notice);
 if(typeof window.showToast==='function')window.showToast(notice);
}
async function deleteProfile(){
 if(!writable)throw new Error('Stream is read-only.');const name=$('wb_profile_select').value||$('wb_profile_name').value.trim();if(!name)throw new Error('Choose a profile.');
 if(!window.confirm('Delete profile "'+name+'"?'))return;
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
 bind('wb_vision_apply',applyVision,'wb_vision_status');bind('wb_preview_btn',preview,'wb_preview_status');
 bind('wb_live_refresh',refreshLiveDebug,'wb_live_status');
 if($('wb_live_stage'))$('wb_live_stage').addEventListener('change',refreshLiveDebug);
 if($('wb_live_auto'))$('wb_live_auto').addEventListener('change',function(){updateLiveTimer();if(this.checked)refreshLiveDebug();});
 if($('ext_vision_lab_panel'))$('ext_vision_lab_panel').addEventListener('toggle',function(){updateLiveTimer();if(this.open)refreshLiveDebug();});
 document.addEventListener('visibilitychange',function(){if(document.visibilityState==='visible'&&$('wb_live_auto')&&$('wb_live_auto').checked)refreshLiveDebug();});
 bind('wb_profile_save',saveProfile,'wb_profile_status');bind('wb_profile_load',loadProfile,'wb_profile_status');bind('wb_profile_delete',deleteProfile,'wb_profile_status');bind('wb_profile_export',exportProfile,'wb_profile_status');
 bind('wb_profile_import',()=>$('wb_profile_file').click(),'wb_profile_status');
 if($('wb_profile_file'))$('wb_profile_file').addEventListener('change',function(){const f=this.files&&this.files[0];if(f)importProfile(f).catch(e=>msg('wb_profile_status',e.message,true));this.value='';});
 bind('wb_diagnostics_btn',diagnostics,'wb_diagnostics_status');
 if(!writable)['wb_vision_apply','wb_profile_save','wb_profile_load','wb_profile_delete','wb_profile_import'].forEach(id=>{if($(id))$(id).disabled=true;});
 const c=$('video_canvas');if(c){c.addEventListener('pointermove',cursor);c.addEventListener('pointerleave',()=>{[['cad_cursor_x','X: —'],['cad_cursor_y','Y: —'],['cad_cursor_u','U: —'],['cad_cursor_v','V: —'],['cad_cursor_z','Z: —']].forEach(([id,value])=>{if($(id))$(id).textContent=value;});});}
 refreshVision();refreshProfiles();refreshLiveDebug();
});
})();
