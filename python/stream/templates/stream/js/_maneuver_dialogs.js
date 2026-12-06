const CROSSWALK_CHAIN_LIMIT=16;
const CROSSWALK_CHAIN_MAX_CHARS=63;
const CROSSWALK_CHAIN_ROUTES=String(window.STREAM_BOOTSTRAP.mode||'city').toLowerCase()==='race'
  ? {
      left:{key:'OBSTACLE_LANE_LEFT_SEQUENCE',label:'OBSTACLE LEFT',textarea:'maneuver_obstacle_left'},
      right:{key:'OBSTACLE_LANE_RIGHT_SEQUENCE',label:'OBSTACLE RIGHT',textarea:'maneuver_obstacle_right'}
    }
  : {
      left:{key:'CITY_CROSSWALK_TURN_LEFT_SEQUENCE',label:'LEFT',textarea:'maneuver_city_left'},
      straight:{key:'CITY_CROSSWALK_STRAIGHT_SEQUENCE',label:'STRAIGHT',textarea:'maneuver_city_straight'},
      right:{key:'CITY_CROSSWALK_TURN_RIGHT_SEQUENCE',label:'RIGHT',textarea:'maneuver_city_right'}
    };
let maneuverCrosswalkChains={left:[],straight:[],right:[]};
let maneuverActiveChainRoute='left';
let maneuverEncoderPulseCm=0.4;
let maneuverServoCenter=95;
let maneuverHardcodeSpeed=220;

function crosswalkChainDefaultStep(isNew){
  const step={direction:'f',distanceM:0.20,pwm:maneuverHardcodeSpeed,servo:maneuverServoCenter};
  step.__robotSettingsSavedValues=isNew?null:{direction:step.direction,distanceM:step.distanceM,pwm:step.pwm,servo:step.servo};
  step.__robotSettingsIsNew=!!isNew;
  return step;
}
function crosswalkChainPulseCount(distanceM){
  if(!Number.isFinite(maneuverEncoderPulseCm)||maneuverEncoderPulseCm<=0)throw new Error('ENCODER_PULSE_DISTANCE_CM must be a positive calibrated value.');
  const count=Math.round(Number(distanceM)*100/maneuverEncoderPulseCm);
  if(!Number.isFinite(count)||count<1||count>10000)throw new Error('This distance converts to an invalid pulse count (allowed: 1–10000).');
  return count;
}
function parseCrosswalkChain(sequence){
  const raw=String(sequence||'').trim();
  if(!raw)return [crosswalkChainDefaultStep()];
  const tokens=raw.split(/\s+/);
  if(tokens.length%4!==0||tokens.length>64)throw new Error('Existing chain must contain up to 16 groups of four tokens.');
  const steps=[];
  for(let i=0;i<tokens.length;i+=4){
    const direction=tokens[i].toLowerCase();
    const pwm=Number(tokens[i+1]),pulses=Number(tokens[i+2]),servo=Number(tokens[i+3]);
    if(!['f','b'].includes(direction)||![pwm,pulses,servo].every(Number.isInteger)||pwm<0||pwm>255||pulses<1||pulses>10000||servo<0||servo>180){
      throw new Error('Invalid existing Arduino command group: '+tokens.slice(i,i+4).join(' '));
    }
    const distanceM=(pulses*maneuverEncoderPulseCm)/100;
    steps.push({direction:direction,distanceM:distanceM,pwm:pwm,servo:servo,__robotSettingsSavedValues:{direction:direction,distanceM:Number(distanceM.toFixed(2)),pwm:pwm,servo:servo},__robotSettingsIsNew:false});
  }
  return steps;
}
function serializeCrosswalkChain(route){
  const steps=maneuverCrosswalkChains[route]||[];
  if(!steps.length)throw new Error(CROSSWALK_CHAIN_ROUTES[route].label+' route needs at least one command step.');
  if(steps.length>CROSSWALK_CHAIN_LIMIT)throw new Error('Firmware allows at most '+CROSSWALK_CHAIN_LIMIT+' command groups in one route.');
  const builder=$('crosswalk_chain_builder');
  const servoMin=Number(builder&&builder.dataset.servoMin)||0;
  const servoMax=Number(builder&&builder.dataset.servoMax)||180;
  const groups=steps.map(function(step,index){
    const distance=Number(step.distanceM),pwm=Number(step.pwm),servo=Number(step.servo);
    if(!['f','b'].includes(step.direction))throw new Error('Step '+(index+1)+': choose forward or reverse.');
    if(!Number.isFinite(distance)||distance<0.05||distance>40)throw new Error('Step '+(index+1)+': distance must be between 0.05 and 40 metres.');
    if(!Number.isInteger(pwm)||pwm<0||pwm>255)throw new Error('Step '+(index+1)+': PWM must be an integer from 0 to 255.');
    if(!Number.isInteger(servo)||servo<servoMin||servo>servoMax)throw new Error('Step '+(index+1)+': servo command must be between '+servoMin+'° and '+servoMax+'° for this robot.');
    const pulses=crosswalkChainPulseCount(distance);
    return step.direction+' '+pwm+' '+pulses+' '+servo;
  });
  const sequence=groups.join(' ');
  if(sequence.length>CROSSWALK_CHAIN_MAX_CHARS)throw new Error(CROSSWALK_CHAIN_ROUTES[route].label+' route exceeds the Arduino EEPROM limit of '+CROSSWALK_CHAIN_MAX_CHARS+' ASCII characters.');
  return sequence;
}
function updateCrosswalkChainPreview(){
  const route=maneuverActiveChainRoute;
  const steps=maneuverCrosswalkChains[route]||[];
  const count=$('crosswalk_chain_count');
  const heading=$('crosswalk_chain_heading');
  const preview=$('crosswalk_chain_preview');
  const estimate=$('crosswalk_chain_estimate');
  const add=$('crosswalk_chain_add');
  if(count)count.textContent=steps.length+' / '+CROSSWALK_CHAIN_LIMIT+' steps · '+CROSSWALK_CHAIN_MAX_CHARS+' chars max';
  if(heading)heading.textContent=CROSSWALK_CHAIN_ROUTES[route].label+' route · command chain';
  if(add)add.disabled=!STREAM_CONTROL_ALLOWED||steps.length>=CROSSWALK_CHAIN_LIMIT;
  if(preview){
    try{preview.textContent=serializeCrosswalkChain(route);}
    catch(error){preview.textContent='Configure a valid step to preview the Arduino command.';}
  }
  if(estimate){
    try{
      const pulseCounts=steps.map(function(step){return crosswalkChainPulseCount(Number(step.distanceM));});
      const total=pulseCounts.reduce(function(sum,value){return sum+value;},0);
      estimate.textContent=steps.length+' step(s) · '+total+' estimated encoder pulses at '+maneuverEncoderPulseCm.toFixed(4)+' cm/pulse. Actual travel depends on measured calibration, wheel slip and drivetrain response.';
    }catch(error){estimate.textContent=error.message;}
  }
}
function renderCrosswalkChainEditor(){
  const host=$('crosswalk_chain_steps');
  if(!host)return;
  const builder=$('crosswalk_chain_builder');
  const servoMin=Number(builder&&builder.dataset.servoMin)||0;
  const servoMax=Number(builder&&builder.dataset.servoMax)||180;
  host.replaceChildren();
  Object.keys(CROSSWALK_CHAIN_ROUTES).forEach(function(route){
    const tab=builder&&builder.querySelector('[data-chain-route="'+route+'"]');
    if(tab){const active=route===maneuverActiveChainRoute;tab.classList.toggle('is-active',active);tab.setAttribute('aria-selected',active?'true':'false');tab.disabled=!STREAM_CONTROL_ALLOWED;}
  });
  (maneuverCrosswalkChains[maneuverActiveChainRoute]||[]).forEach(function(step,index){
    const row=document.createElement('div');row.className='crosswalk-step-row';
    const number=document.createElement('div');number.className='crosswalk-step-number';number.textContent='STEP '+(index+1);row.appendChild(number);
    function addField(title,control){
      const label=document.createElement('label');label.classList.add('settings-field-trackable');label.appendChild(document.createTextNode(title));label.appendChild(control);
      const bindStepSnapshot=function(fieldControl){
        const field=fieldControl.dataset.chainField;if(!field)return;
        fieldControl.__robotSettingsBaselineReady=!!step.__robotSettingsSavedValues;
        fieldControl.__robotSettingsSavedValue=step.__robotSettingsSavedValues?step.__robotSettingsSavedValues[field]:undefined;
        fieldControl.__robotSettingsForceModified=!!step.__robotSettingsIsNew;
      };
      if(control.matches&&control.matches('input,select,textarea'))bindStepSnapshot(control);
      if(control.querySelectorAll)control.querySelectorAll('input,select,textarea').forEach(bindStepSnapshot);
      row.appendChild(label);
    }
    const direction=document.createElement('select');direction.dataset.chainField='direction';
    [['f','Forward'],['b','Reverse']].forEach(function(option){const node=document.createElement('option');node.value=option[0];node.textContent=option[1];direction.appendChild(node);});
    direction.value=step.direction;direction.disabled=!STREAM_CONTROL_ALLOWED;
    direction.addEventListener('change',function(){step.direction=direction.value;updateCrosswalkChainPreview();});
    addField('Direction',direction);

    const distance=document.createElement('input');distance.dataset.chainField='distance';distance.type='number';distance.min='0.05';distance.max='40';distance.step='0.05';distance.value=Number(step.distanceM).toFixed(2);distance.disabled=!STREAM_CONTROL_ALLOWED;
    const pulseHint=document.createElement('span');pulseHint.className='crosswalk-step-pulses';
    function refreshPulseHint(){try{pulseHint.textContent='≈ '+crosswalkChainPulseCount(Number(distance.value))+' pulses';}catch(error){pulseHint.textContent='Pulse estimate unavailable';}}
    distance.addEventListener('input',function(){step.distanceM=Number(distance.value);refreshPulseHint();updateCrosswalkChainPreview();});
    refreshPulseHint();
    const distanceWrap=document.createElement('div');distanceWrap.appendChild(distance);distanceWrap.appendChild(pulseHint);
    addField('Distance (metres)',distanceWrap);

    const speed=document.createElement('input');speed.dataset.chainField='speed';speed.type='number';speed.min='0';speed.max='255';speed.step='1';speed.value=String(step.pwm);speed.disabled=!STREAM_CONTROL_ALLOWED;
    speed.addEventListener('input',function(){step.pwm=Number(speed.value);updateCrosswalkChainPreview();});
    addField('Speed · PWM',speed);

    const angle=document.createElement('input');angle.dataset.chainField='servo';angle.type='number';angle.min=String(servoMin);angle.max=String(servoMax);angle.step='1';angle.value=String(step.servo);angle.disabled=!STREAM_CONTROL_ALLOWED;
    angle.addEventListener('input',function(){step.servo=Number(angle.value);updateCrosswalkChainPreview();});
    addField('Servo angle · °',angle);

    const remove=document.createElement('button');remove.type='button';remove.className='ghost crosswalk-step-remove';remove.textContent='Remove';remove.disabled=!STREAM_CONTROL_ALLOWED;
    remove.addEventListener('click',function(){maneuverCrosswalkChains[maneuverActiveChainRoute].splice(index,1);renderCrosswalkChainEditor();});
    row.appendChild(remove);
    host.appendChild(row);
  });
  if(!(maneuverCrosswalkChains[maneuverActiveChainRoute]||[]).length){
    const empty=document.createElement('p');empty.className='small-muted';empty.textContent='No steps yet. Add a command to build this route.';host.appendChild(empty);
  }
  updateCrosswalkChainPreview();
  if(typeof window.refreshRobotSettingsDirtyState==='function')window.refreshRobotSettingsDirtyState();
}
function initializeCrosswalkChains(advanced){
  const builder=$('crosswalk_chain_builder');
  if(!builder)return;
  const calibration=Number(advanced.ENCODER_PULSE_DISTANCE_CM!=null?advanced.ENCODER_PULSE_DISTANCE_CM:builder.dataset.encoderPulseCm);
  if(!Number.isFinite(calibration)||calibration<=0)throw new Error('A valid ENCODER_PULSE_DISTANCE_CM calibration is required before building metre-based routes.');
  maneuverEncoderPulseCm=calibration;
  maneuverServoCenter=Number(advanced.SERVO_CENTER==null?95:advanced.SERVO_CENTER);
  maneuverHardcodeSpeed=Number(advanced.HARDCODE_SPEED==null?220:advanced.HARDCODE_SPEED);
  const hardcodeInput=$('maneuver_hardcode_speed');
  if(hardcodeInput)hardcodeInput.value=String(maneuverHardcodeSpeed);
  const calibrationLabel=$('crosswalk_encoder_calibration');
  if(calibrationLabel)calibrationLabel.textContent=maneuverEncoderPulseCm.toFixed(4)+' cm / pulse';
  const metreCount=$('crosswalk_chain_builder').querySelector('.crosswalk-pulse-calibration .small-muted:last-child');
  if(metreCount)metreCount.textContent='1 metre ≈ '+Math.round(100/maneuverEncoderPulseCm)+' pulses';
  Object.keys(CROSSWALK_CHAIN_ROUTES).forEach(function(route){
    const key=CROSSWALK_CHAIN_ROUTES[route].key;
    const textarea=$(CROSSWALK_CHAIN_ROUTES[route].textarea);
    const sequence=advanced[key]||(textarea?textarea.value:'');
    maneuverCrosswalkChains[route]=parseCrosswalkChain(sequence);
  });
  maneuverActiveChainRoute='left';
  renderCrosswalkChainEditor();
}
function syncCrosswalkChainsToTextareas(body){
  Object.keys(CROSSWALK_CHAIN_ROUTES).forEach(function(route){
    const sequence=serializeCrosswalkChain(route);
    const key=CROSSWALK_CHAIN_ROUTES[route].key;
    const textarea=$(CROSSWALK_CHAIN_ROUTES[route].textarea);
    if(textarea)textarea.value=sequence;
    body.advanced[key]=sequence;
  });
}

async function openManeuverConfigDialog(){
  try{
    const fresh=await readConfig();currentConfig=jsonClone(fresh);
    const a=fresh.advanced||{};
    [
      ['maneuver_obstacle_left','OBSTACLE_LANE_LEFT_SEQUENCE'],
      ['maneuver_obstacle_right','OBSTACLE_LANE_RIGHT_SEQUENCE'],
      ['maneuver_crosswalk_vertical_min','CROSSWALK_VERTICAL_MIN_LINES'],
      ['maneuver_crosswalk_horizontal_min','CROSSWALK_HORIZONTAL_MIN_LINES']
    ].forEach(function(pair){const input=$(pair[0]);if(input&&a[pair[1]]!=null)input.value=String(a[pair[1]]);});
    initializeCrosswalkChains(a);
    if(typeof window.captureRobotSettingsSavedValues==='function')window.captureRobotSettingsSavedValues(['maneuver','motion-hardcode'],true);
    if(typeof window.refreshRobotSettingsDirtyState==='function')window.refreshRobotSettingsDirtyState();
    setConfigDialogOpen('ext_maneuver_settings_dialog',true);
    const first=$('maneuver_obstacle_left');if(first&&!first.disabled)first.focus();
  }catch(error){showToast('Could not load maneuver configuration: '+error.message);}
}
async function saveManeuverConfigDialog(){
  if(!STREAM_CONTROL_ALLOWED)throw new Error('Dashboard is read-only.');
  const fresh=await readConfig();currentConfig=jsonClone(fresh);
  const body=jsonClone(fresh);body.advanced=body.advanced||{};
  const isCity=String(window.STREAM_BOOTSTRAP.mode||'').toLowerCase()==='city';
  const hardcodeSpeed=Number($('maneuver_hardcode_speed').value);
  if(!Number.isInteger(hardcodeSpeed)||hardcodeSpeed<0||hardcodeSpeed>255)throw new Error('HARDCODE_SPEED must be an integer from 0 to 255.');
  maneuverHardcodeSpeed=hardcodeSpeed;
  body.advanced.HARDCODE_SPEED=hardcodeSpeed;
  syncCrosswalkChainsToTextareas(body);
  const required=[
    ['maneuver_obstacle_left','OBSTACLE_LANE_LEFT_SEQUENCE'],
    ['maneuver_obstacle_right','OBSTACLE_LANE_RIGHT_SEQUENCE']
  ];
  if(isCity){
    body.advanced.ENCODER_PULSE_DISTANCE_CM=maneuverEncoderPulseCm;
    [['maneuver_crosswalk_vertical_min','CROSSWALK_VERTICAL_MIN_LINES'],['maneuver_crosswalk_horizontal_min','CROSSWALK_HORIZONTAL_MIN_LINES']].forEach(function(pair){
      const raw=$(pair[0]).value.trim();
      if(!raw)throw new Error(pair[1]+' is required.');
      const value=Number(raw);
      if(!Number.isInteger(value)||value<0||value>1000)throw new Error(pair[1]+' must be an integer from 0 to 1000.');
      body.advanced[pair[1]]=value;
    });
  }
  required.forEach(function(pair){
    const input=$(pair[0]);if(!input)return;
    if(!input.value.trim())throw new Error(pair[1]+' cannot be empty.');
    body.advanced[pair[1]]=input.value.trim();
  });
  await applyFullConfig(body,isCity?'Updated City crosswalk hardcode chains and thresholds':'Updated Race obstacle sequences',true,{preserveUnsaved:true,savedGroups:['maneuver','motion-hardcode']});
  if(isCity&&typeof window.syncRobotSettingsSavedControl==='function'){
    window.syncRobotSettingsSavedControl('crosswalk_vertical_min_lines',body.advanced.CROSSWALK_VERTICAL_MIN_LINES);
    window.syncRobotSettingsSavedControl('crosswalk_horizontal_min_lines',body.advanced.CROSSWALK_HORIZONTAL_MIN_LINES);
  }
  Object.keys(maneuverCrosswalkChains).forEach(function(route){
    (maneuverCrosswalkChains[route]||[]).forEach(function(step){
      step.__robotSettingsSavedValues={direction:step.direction,distanceM:step.distanceM,pwm:step.pwm,servo:step.servo};
      step.__robotSettingsIsNew=false;
    });
  });
  if(typeof window.markRobotSettingsSaved==='function'){
    window.markRobotSettingsSaved('maneuver');
    window.markRobotSettingsSaved('motion-hardcode');
  }
  setConfigDialogOpen('ext_maneuver_settings_dialog',false);
  showToast(isCity?'Saved and applied to future City crosswalk detections. The robot never moves just because settings were saved.':'Saved to race.json. Arduino startup lane sequences are configured by the next robot initialization.');
}
async function applyServoCenter(){
  if(!STREAM_CONTROL_ALLOWED)throw new Error('Dashboard is read-only.');
  const input=$('ext_servo_center'),status=$('ext_servo_center_status');
  if(!input)throw new Error('Servo center control is unavailable.');
  const center=Number(input.value),minimum=Number(input.min),maximum=Number(input.max);
  if(!Number.isInteger(center)||!Number.isFinite(center)||center<=minimum||center>=maximum){
    throw new Error('SERVO_CENTER must be an integer strictly between '+minimum+' and '+maximum+'.');
  }
  const fresh=await readConfig();
  const body=jsonClone(fresh);
  body.advanced=body.advanced||{};
  body.advanced.SERVO_CENTER=center;
  await applyFullConfig(body,'Updated '+String(window.STREAM_BOOTSTRAP.mode||'mode').toUpperCase()+' servo center',true,{preserveUnsaved:true,savedGroups:['motion-servo']});
  if(typeof window.markRobotSettingsSaved==='function')window.markRobotSettingsSaved('motion-servo');
  input.value=String(center);
  const mode=String(window.STREAM_BOOTSTRAP.mode||'city').toLowerCase()==='race'?'race':'city';
  if(status)status.textContent='Saved to '+mode+'.json and applied to the active steering calibration. No servo command was sent.';
  showToast('SERVO_CENTER saved for '+mode+'.json: '+center+'°');
}

async function applyMotionSpeedSettings(){
  if(!STREAM_CONTROL_ALLOWED)throw new Error('Dashboard is read-only.');
  const input=$('ext_motion_speed');
  if(!input)throw new Error('SPEED control is unavailable.');
  const speed=Number(input.value);
  if(!Number.isInteger(speed)||speed< -255||speed>255)throw new Error('SPEED must be an integer from -255 to 255.');
  const fresh=await readConfig();
  const body=jsonClone(fresh);body.advanced=body.advanced||{};body.advanced.SPEED=speed;
  await applyFullConfig(body,'Updated lane-following motor speed',true,{preserveUnsaved:true,savedGroups:['motion-speed']});
  if(typeof window.markRobotSettingsSaved==='function')window.markRobotSettingsSaved('motion-speed');
  const status=$('ext_motion_speed_status');
  if(status)status.textContent='Saved to '+String(window.STREAM_BOOTSTRAP.mode||'mode')+'.json · '+speed+' PWM';
  showToast('SPEED saved. The active City/Race control loop will use it after motion is resumed.');
}

async function applyMotionHardcodeSpeedSettings(inputId,statusId){
  if(!STREAM_CONTROL_ALLOWED)throw new Error('Dashboard is read-only.');
  const input=$(inputId||'ext_motion_hardcode_speed');
  if(!input)throw new Error('HARDCODE_SPEED control is unavailable.');
  const speed=Number(input.value);
  if(!Number.isInteger(speed)||speed<0||speed>255)throw new Error('HARDCODE_SPEED must be an integer from 0 to 255.');
  const fresh=await readConfig();
  const current=Number((fresh.advanced||{}).HARDCODE_SPEED==null?220:fresh.advanced.HARDCODE_SPEED);
  if(speed!==current){
    const body=jsonClone(fresh);body.advanced=body.advanced||{};body.advanced.HARDCODE_SPEED=speed;
    await applyFullConfig(body,'Updated hardcode maneuver default speed',true,{preserveUnsaved:true,savedGroups:['motion-hardcode']});
  }
  maneuverHardcodeSpeed=speed;
  ['ext_motion_hardcode_speed','ext_motion_hardcode_speed_legacy','maneuver_hardcode_speed'].forEach(function(id){const mirror=$(id);if(mirror)mirror.value=String(speed);});
  if(typeof window.markRobotSettingsSaved==='function')window.markRobotSettingsSaved('motion-hardcode');
  const status=$(statusId||'ext_motion_hardcode_speed_status');
  if(status)status.textContent='Saved to '+String(window.STREAM_BOOTSTRAP.mode||'mode')+'.json · '+speed+' PWM · new steps only';
  showToast('HARDCODE_SPEED saved. It is the default for newly added hardcode steps; existing steps keep their own PWM.');
}

async function applyMotionServoDirectionSettings(inputId,statusId){
  if(!STREAM_CONTROL_ALLOWED)throw new Error('Dashboard is read-only.');
  const input=$(inputId||'ext_servo_direction_legacy');
  if(!input)throw new Error('SERVO_DIRECTION control is unavailable.');
  const direction=String(input.value||'').trim().toLowerCase();
  if(!['ltr','rtl'].includes(direction))throw new Error('SERVO_DIRECTION must be ltr or rtl.');
  const fresh=await readConfig();
  const current=String((fresh.advanced||{}).SERVO_DIRECTION||'ltr').trim().toLowerCase();
  const mode=String(window.STREAM_BOOTSTRAP.mode||'city').toLowerCase()==='race'?'race':'city';
  const label=direction==='ltr'?'Left-to-right (LTR)':'Right-to-left (RTL)';
  if(direction!==current){
    const body=jsonClone(fresh);
    body.advanced=body.advanced||{};
    body.advanced.SERVO_DIRECTION=direction;
    await applyFullConfig(body,'Updated '+mode.toUpperCase()+' servo steering direction',true,{preserveUnsaved:true});
  }
  const status=$(statusId||'ext_servo_direction_legacy_status');
  if(status)status.textContent=(direction===current?'Already active':'Saved to '+mode+'.json')+' · '+label+' · active steering logic synchronized';
  showToast(direction===current?'SERVO_DIRECTION is already active: '+label:'SERVO_DIRECTION saved for '+mode+'.json: '+label);
}

(function installLegacyServoDirectionControl(){
  function bind(){
    const button=$('ext_apply_servo_direction_legacy');
    if(!button||button.dataset.servoDirectionBound==='true')return;
    button.dataset.servoDirectionBound='true';
    button.addEventListener('click',function(){
      button.disabled=true;
      applyMotionServoDirectionSettings('ext_servo_direction_legacy','ext_servo_direction_legacy_status')
        .catch(function(error){
          showToast('Could not apply SERVO_DIRECTION: '+error.message);
          const status=$('ext_servo_direction_legacy_status');
          if(status)status.textContent=error.message;
        })
        .finally(function(){button.disabled=!STREAM_CONTROL_ALLOWED;});
    });
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',bind,{once:true});
  else bind();
})();
