async function openPidConfigDialog(){
  try{
    const fresh=await readConfig();currentConfig=jsonClone(fresh);
    const a=fresh.advanced||{};
    [['pid_kp','KP'],['pid_ki','KI'],['pid_kd','KD'],['pid_kt','KT'],['pid_min_dt','PID_MIN_DT'],['pid_max_dt','PID_MAX_DT'],['pid_derivative_filter','PID_DERIVATIVE_FILTER']]
      .forEach(function(pair){if($(pair[0])&&a[pair[1]]!=null)$(pair[0]).value=String(a[pair[1]]);});
    const limits=Array.isArray(a.OUTPUT_LIMITS)?a.OUTPUT_LIMITS:[-80,80];
    $('pid_output_min').value=String(limits[0]);$('pid_output_max').value=String(limits[1]);
    $('pid_use_enabled').checked=!!a.USE_PID;$('pid_auto_update_kp').checked=!!a.AUTO_UPDATE_KP;
    if(typeof window.captureRobotSettingsSavedValues==='function')window.captureRobotSettingsSavedValues('pid',true);
    if(typeof window.refreshRobotSettingsDirtyState==='function')window.refreshRobotSettingsDirtyState();
    setConfigDialogOpen('ext_pid_settings_dialog',true);
    if($('pid_kp')&&!$('pid_kp').disabled)$('pid_kp').focus();
  }catch(error){showToast('Could not load PID settings: '+error.message);}
}
async function savePidConfigDialog(){
  if(!STREAM_CONTROL_ALLOWED)throw new Error('Dashboard is read-only.');
  const fields=[
    ['pid_kp','KP',-100,100],['pid_ki','KI',-100,100],['pid_kd','KD',-100,100],
    ['pid_kt','KT',0,10],['pid_min_dt','PID_MIN_DT',0.0001,1],
    ['pid_max_dt','PID_MAX_DT',0.001,5],['pid_derivative_filter','PID_DERIVATIVE_FILTER',0,1]
  ];
  const values={};
  fields.forEach(function(row){
    const value=Number($(row[0]).value);
    if(!Number.isFinite(value)||value<row[2]||value>row[3])throw new Error(row[1]+' must be between '+row[2]+' and '+row[3]+'.');
    values[row[1]]=value;
  });
  if(values.PID_MAX_DT<values.PID_MIN_DT)throw new Error('PID_MAX_DT must be greater than or equal to PID_MIN_DT.');
  const low=Number($('pid_output_min').value),high=Number($('pid_output_max').value);
  if(!Number.isFinite(low)||!Number.isFinite(high)||low< -255||high>255||low>=high)throw new Error('Output limits must be ordered numbers within -255 to 255.');
  const fresh=await readConfig();currentConfig=jsonClone(fresh);
  const body=jsonClone(fresh);body.advanced=body.advanced||{};
  Object.keys(values).forEach(function(key){body.advanced[key]=values[key];});
  body.advanced.OUTPUT_LIMITS=[low,high];body.advanced.USE_PID=$('pid_use_enabled').checked;
  await applyFullConfig(body,'Updated '+String(window.STREAM_BOOTSTRAP.mode||'mode').toUpperCase()+' PID settings',true,{preserveUnsaved:true,savedGroups:['pid']});
  if(typeof window.markRobotSettingsSaved==='function')window.markRobotSettingsSaved('pid');
  setConfigDialogOpen('ext_pid_settings_dialog',false);
  showToast('PID settings saved to the active mode JSON and applied to the live controller.');
}
