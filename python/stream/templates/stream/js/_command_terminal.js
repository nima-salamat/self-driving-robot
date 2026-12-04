// Stream Command Terminal: dispatches registered dashboard actions only.
// Input is never evaluated as JavaScript and is never passed to an OS shell.
const STREAM_TERMINAL_COMMANDS = [
  {name:'help',usage:'help [command]',description:'Show command help'},
  {name:'clear',usage:'clear',description:'Clear terminal output'},
  {name:'history',usage:'history',description:'Show commands entered in this session'},
  {name:'mode.status',usage:'mode.status',description:'Show the active City/Race mode and feature flags'},
  {name:'robot.status',usage:'robot.status',description:'Show robot, safety, health and Arduino status'},
  {name:'robot.stop',usage:'robot.stop',description:'Request the existing software STOP safety action'},
  {name:'robot.resume',usage:'robot.resume',description:'Request confirmation-gated safety resume'},
  {name:'arduino.status',usage:'arduino.status',description:'Show serial connection and automatic-command policy'},
  {name:'arduino.auto',usage:'arduino.auto <on|off|status>',description:'Enable or suppress automatic Python-to-Arduino commands'},
  {name:'arduino.enable',usage:'arduino.enable',description:'Alias for arduino.auto on'},
  {name:'arduino.disable',usage:'arduino.disable',description:'Alias for arduino.auto off'},
  {name:'arduino.send',usage:'arduino.send <serial command>',description:'Send one explicit, safety-checked serial command'},
  {name:'config.list',usage:'config.list [filter]',description:'List active mode settings'},
  {name:'config.get',usage:'config.get <KEY>',description:'Read an active mode setting'},
  {name:'config.set',usage:'config.set <KEY> <VALUE>',description:'Validate and save one active mode setting'},
  {name:'panel',usage:'panel <name>',description:'Open a matching settings panel'},
  {name:'camera.freeze',usage:'camera.freeze',description:'Freeze the displayed camera frame'},
  {name:'camera.live',usage:'camera.live',description:'Return to the live camera frame'}
];
let streamTerminalHistory=[],streamTerminalHistoryIndex=0,streamTerminalDraft='';
let streamTerminalSuggestionsOpen=false,streamTerminalSuggestionIndex=0;
let streamTerminalCompletionCycle=null;
let streamTerminalOpener=null,streamTerminalHasWelcomed=false,streamTerminalConfigCache=null,streamTerminalConfigLoadPromise=null;
let streamTerminalSuggestionRenderToken=0;
let streamTerminalMeasureContext=null;
let streamTerminalMode=String((window.STREAM_BOOTSTRAP&&window.STREAM_BOOTSTRAP.mode)||'city').toLowerCase();

function streamTerminalElement(id){return document.getElementById(id);}
function streamTerminalRenderPrompt(node,mode){
  if(!node)return;
  const parts=[
    ['terminal-prompt-user','robot'],
    ['terminal-prompt-at','@'],
    ['terminal-prompt-host',String(mode||streamTerminalMode).toLowerCase()],
    ['terminal-prompt-path',':~'],
    ['terminal-prompt-symbol','function streamTerminalIsOpen(){const modal=streamTerminalElement('ext_command_terminal');return !!(modal&&modal.classList.contains('is-open'));}
function streamTerminalRequest(url,options){
  const sender=typeof nativeFetch==='function'?nativeFetch:window.fetch.bind(window);
  return sender(url,Object.assign({cache:'no-store'},options||{})).then(async function(response){
    const payload=await response.json().catch(function(){return {};});
    if(!response.ok||payload.success===false)throw new Error(payload.message||payload.reason||('HTTP '+response.status));
    return payload;
  });
}
function streamTerminalInsertOutputNode(output,node){
  const activePrompt=streamTerminalElement('ext_terminal_form');
  if(activePrompt&&activePrompt.parentElement===output)output.insertBefore(node,activePrompt);
  else output.appendChild(node);
}
function streamTerminalClearOutput(){
  const output=streamTerminalElement('ext_terminal_output'),activePrompt=streamTerminalElement('ext_terminal_form');
  const input=streamTerminalElement('ext_terminal_input'),suggestions=streamTerminalElement('ext_terminal_suggestions');
  if(!output)return;
  const selectionStart=input&&typeof input.selectionStart==='number'?input.selectionStart:0;
  const selectionEnd=input&&typeof input.selectionEnd==='number'?input.selectionEnd:selectionStart;
  streamTerminalHideSuggestions();
  output.replaceChildren();
  if(suggestions)output.appendChild(suggestions);
  if(activePrompt)output.appendChild(activePrompt);
  output.scrollTop=output.scrollHeight;
  if(input){
    input.focus({preventScroll:true});
    try{input.setSelectionRange(selectionStart,selectionEnd);}catch(_){}
    streamTerminalSyncInput();
  }
}
function streamTerminalAppendHighlightedCommand(target,line){
  const tokenPattern=/("(?:\\.|[^"])*"|'(?:\\.|[^'])*'|\s+|[^\s]+)/g;
  const knownCommands=STREAM_TERMINAL_COMMANDS.map(function(item){return item.name.toLowerCase();});
  let firstWord=true,match;
  while((match=tokenPattern.exec(String(line||'')))!==null){
    const token=match[0];
    if(/^\s+$/.test(token)){target.appendChild(document.createTextNode(token));continue;}
    const span=document.createElement('span');
    if(firstWord){
      span.className=knownCommands.some(function(name){return name.indexOf(token.toLowerCase())===0;})?'terminal-token-command':'terminal-token-command-unknown';
      firstWord=false;
    }else if(/^["']/.test(token))span.className='terminal-token-string';
    else if(/^--?[a-z0-9_-]+$/i.test(token))span.className='terminal-token-flag';
    else if(/^[A-Z][A-Z0-9_]{2,}$/.test(token))span.className='terminal-token-setting';
    else if(/^(true|false|on|off|status|enable|disable|freeze|live)$/i.test(token))span.className='terminal-token-keyword';
    else if(/^[+-]?\d+(?:\.\d+)?$/.test(token))span.className='terminal-token-number';
    else if(token.indexOf('.')>=0)span.className='terminal-token-path';
    else span.className='terminal-token-argument';
    span.textContent=token;target.appendChild(span);
  }
}
function streamTerminalAppendHighlightedOutput(target,message){
  const lines=String(message==null?'':message).split('\n');
  const tokenPattern=/"(?:\\.|[^"])*"(?=\s*:)|"(?:\\.|[^"])*"|'(?:\\.|[^'])*'|\b(?:true|false|null|undefined|on|off|connected|disconnected|enabled|disabled|stop|race|city|unknown)\b|-?\b\d+(?:\.\d+)?%?/gi;
  lines.forEach(function(line,index){
    if(index)target.appendChild(document.createTextNode('\n'));
    const alertPrefix=line.match(/^(\s*)(\[error\]|error\b)/i);
    if(alertPrefix){
      target.appendChild(document.createTextNode(alertPrefix[1]));
      const alert=document.createElement('span');alert.className='terminal-token-error';alert.textContent=alertPrefix[2];target.appendChild(alert);
      line=line.slice(alertPrefix[0].length);
    }
    const label=line.match(/^(\s*)([A-Za-z][A-Za-z0-9 _./-]{0,40}?\s*:)(\s*)(.*)$/);
    if(label){
      target.appendChild(document.createTextNode(label[1]));
      const key=document.createElement('span');key.className='terminal-token-output-label';key.textContent=label[2];target.appendChild(key);
      target.appendChild(document.createTextNode(label[3]));line=label[4];
    }
    let cursor=0,match;
    tokenPattern.lastIndex=0;
    while((match=tokenPattern.exec(line))!==null){
      if(match.index>cursor)target.appendChild(document.createTextNode(line.slice(cursor,match.index)));
      const token=match[0],span=document.createElement('span');
      if(/^["']/.test(token))span.className=/^["].*["]$/.test(token)&&/\s*:/.test(line.slice(match.index+token.length,match.index+token.length+4))?'terminal-token-json-key':'terminal-token-string';
      else if(/^(true|false|null|undefined)$/i.test(token))span.className='terminal-token-boolean';
      else if(/^(on|off|connected|disconnected|enabled|disabled|stop|race|city|unknown)$/i.test(token))span.className='terminal-token-keyword';
      else span.className='terminal-token-number';
      span.textContent=token;target.appendChild(span);cursor=tokenPattern.lastIndex;
    }
    if(cursor<line.length)target.appendChild(document.createTextNode(line.slice(cursor)));
  });
}
function streamTerminalPrint(message,tone){
  const output=streamTerminalElement('ext_terminal_output');if(!output)return;
  const block=document.createElement('pre');block.className='terminal-output-line terminal-output-rich'+(tone?' is-'+tone:'');
  streamTerminalAppendHighlightedOutput(block,message);streamTerminalInsertOutputNode(output,block);
  const suggestions=streamTerminalElement('ext_terminal_suggestions'),activePrompt=streamTerminalElement('ext_terminal_form');
  while(output.children.length>141){
    const first=output.firstElementChild;
    const oldest=first===suggestions?first.nextElementSibling:first;
    if(!oldest||oldest===activePrompt)break;
    output.removeChild(oldest);
  }
  output.scrollTop=output.scrollHeight;
}
function streamTerminalPrintHelp(entries,query){
  const output=streamTerminalElement('ext_terminal_output');if(!output)return;
  const block=document.createElement('div');block.className='terminal-output-line terminal-output-help';
  if(!entries.length){
    const empty=document.createElement('div');empty.className='terminal-help-empty';
    empty.textContent='No commands match "'+String(query||'')+'".';block.appendChild(empty);
  }else{
    entries.forEach(function(item){
      const row=document.createElement('div');row.className='terminal-help-row';
      const usage=document.createElement('div');usage.className='terminal-help-usage';
      const command=document.createElement('span');command.className='terminal-help-command';command.textContent=item.name;
      const signature=document.createElement('span');signature.className='terminal-help-signature';
      signature.textContent=item.usage.slice(item.name.length);
      usage.append(command,signature);
      const description=document.createElement('div');description.className='terminal-help-description';
      description.textContent=item.description;
      row.append(usage,description);block.appendChild(row);
    });
  }
  streamTerminalInsertOutputNode(output,block);
  const suggestions=streamTerminalElement('ext_terminal_suggestions'),activePrompt=streamTerminalElement('ext_terminal_form');
  while(output.children.length>141){
    const first=output.firstElementChild;
    const oldest=first===suggestions?first.nextElementSibling:first;
    if(!oldest||oldest===activePrompt)break;
    output.removeChild(oldest);
  }
  output.scrollTop=output.scrollHeight;
}
function streamTerminalInterruptInput(){
  const output=streamTerminalElement('ext_terminal_output'),input=streamTerminalElement('ext_terminal_input');
  if(!output||!input)return;
  const row=document.createElement('div');row.className='terminal-command-line is-interrupted';
  const prompt=document.createElement('span');prompt.className='terminal-command-prompt';streamTerminalRenderPrompt(prompt,streamTerminalMode);
  const command=document.createElement('code');command.className='terminal-command-text';
  streamTerminalAppendHighlightedCommand(command,input.value);
  const marker=document.createElement('span');marker.className='terminal-token-interrupt';marker.textContent='^C';
  row.append(prompt,command,document.createTextNode(' '),marker);
  streamTerminalInsertOutputNode(output,row);
  output.scrollTop=output.scrollHeight;
  streamTerminalResetCompletionCycle();streamTerminalHideSuggestions();
  input.value='';streamTerminalHistoryIndex=streamTerminalHistory.length;streamTerminalDraft='';
  streamTerminalSyncInput();input.focus({preventScroll:true});input.setSelectionRange(0,0);
}
function streamTerminalPrompt(line){
  const output=streamTerminalElement('ext_terminal_output');if(!output)return;
  const row=document.createElement('div');row.className='terminal-command-line';
  const prompt=document.createElement('span');prompt.className='terminal-command-prompt';streamTerminalRenderPrompt(prompt,streamTerminalMode);
  const command=document.createElement('code');command.className='terminal-command-text';
  streamTerminalAppendHighlightedCommand(command,line);row.append(prompt,command);
  streamTerminalInsertOutputNode(output,row);output.scrollTop=output.scrollHeight;
}
function streamTerminalSetMode(mode){
  streamTerminalMode=String(mode||'city').toLowerCase();
  const label=streamTerminalElement('ext_terminal_mode');if(label)label.textContent=streamTerminalMode.toUpperCase();
  const prompt=streamTerminalElement('ext_terminal_prompt');streamTerminalRenderPrompt(prompt,streamTerminalMode);
}
function streamTerminalParse(line){
  const tokens=[],pattern=/"((?:\\.|[^"])*)"|'((?:\\.|[^'])*)'|(\S+)/g;let match;
  while((match=pattern.exec(String(line||'')))!==null){
    tokens.push(match[1]!==undefined?match[1].replace(/\\(["\\])/g,'$1'):match[2]!==undefined?match[2].replace(/\\(['\\])/g,'$1'):match[3]);
  }
  return tokens;
}
function streamTerminalJson(value){try{return JSON.stringify(value,null,2);}catch(_){return String(value);}}
function streamTerminalLoadConfig(force){
  if(streamTerminalConfigCache&&!force)return Promise.resolve(streamTerminalConfigCache);
  if(streamTerminalConfigLoadPromise&&!force)return streamTerminalConfigLoadPromise;
  const request=Promise.all([streamTerminalRequest('/get_advanced'),streamTerminalRequest('/get_values')]).then(function(responses){
    streamTerminalConfigCache={advanced:responses[0].advanced||{},values:responses[1].values||{}};
    return streamTerminalConfigCache;
  });
  const bounded=new Promise(function(resolve,reject){
    let settled=false;
    const timeout=window.setTimeout(function(){
      if(settled)return;settled=true;
      reject(new Error('Loading configuration suggestions timed out. Check the Stream connection and press Ctrl+Space to retry.'));
    },1800);
    request.then(function(value){
      if(settled)return;settled=true;window.clearTimeout(timeout);resolve(value);
    },function(error){
      if(settled)return;settled=true;window.clearTimeout(timeout);reject(error);
    });
  });
  const tracked=bounded.finally(function(){
    if(streamTerminalConfigLoadPromise===tracked)streamTerminalConfigLoadPromise=null;
  });
  streamTerminalConfigLoadPromise=tracked;
  return tracked;
}
function streamTerminalAllConfigKeys(cache){return Object.keys(cache.advanced).concat(Object.keys(cache.values)).sort(function(a,b){return a.localeCompare(b);});}
function streamTerminalParseValue(raw,current){
  const value=String(raw);
  if(typeof current==='boolean'){
    if(/^(true|on|yes|1)$/i.test(value))return true;
    if(/^(false|off|no|0)$/i.test(value))return false;
    throw new Error('Expected true/false or on/off for this setting.');
  }
  if(typeof current==='number'){const number=Number(value);if(!Number.isFinite(number))throw new Error('This setting requires a finite number.');return number;}
  if(Array.isArray(current)){
    const parts=value.split(',').map(function(item){return Number(item.trim());});
    if(!parts.length||parts.some(function(item){return !Number.isFinite(item);}))throw new Error('Array values must be comma-separated finite numbers.');
    return parts;
  }
  return value;
}
function streamTerminalFormatArduino(status){
  const policy=typeof status.automatic_commands_enabled==='boolean'?(status.automatic_commands_enabled?'ON · ENABLED':'OFF · SUPPRESSED'):'UNKNOWN';
  const connection=status.without_arduino?'DISABLED (--without-arduino)':String(status.state||'UNKNOWN')+' · '+(status.connected?'connected':'not connected');
  return ['Arduino connection : '+connection,'Hardware available : '+(status.hardware_available?'yes':'no'),
    'Automatic Python commands : '+policy,'Manual serial console : '+(status.connected&&!status.without_arduino?'available when controls are enabled':'unavailable'),status.message||'']
    .filter(Boolean).join('\n');
}
async function streamTerminalSetAutomaticCommands(enabled){
  if(!STREAM_CONTROL_ALLOWED)throw new Error('Dashboard is read-only.');
  const result=await streamTerminalRequest('/set_advanced',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({SEND_AUTOMATIC_ARDUINO_COMMANDS:!!enabled})});
  streamTerminalConfigCache=null;
  const saved=!!(result.advanced&&result.advanced.SEND_AUTOMATIC_ARDUINO_COMMANDS);
  const state=await streamTerminalRequest('/api/arduino-output');
  return (saved?'Automatic Python control/configuration commands are ENABLED.':'Automatic Python control/configuration commands are SUPPRESSED. Manual serial commands remain available when connected.')+
    (state.without_arduino?'\nPreference saved for the next hardware-enabled run; this run uses --without-arduino.':state.hardware_available?'\nPolicy applied to the live ArduinoConnection.':'\nPreference saved, but this mode has no active hardware Arduino connection.')+
    (!enabled?'\nNotice: Suppressing automatic sends does not stop the robot. Use robot.stop first when you need to stop motion.':'');
}
async function streamTerminalRobotStatus(){
  const data=await Promise.all([streamTerminalRequest('/api/mode'),streamTerminalRequest('/api/health'),
    streamTerminalRequest('/api/safety'),streamTerminalRequest('/api/arduino-output')]);
  const mode=data[0],health=data[1],safety=data[2],arduino=data[3],healthState=health.health||{},control=health.control||{};
  const faults=Object.keys(healthState.faults||{}).filter(function(key){return healthState.faults[key];});
  return ['Mode              : '+String(mode.mode||streamTerminalMode).toUpperCase(),
    'Run level         : '+String(safety.run_level||'UNKNOWN').toUpperCase(),
    'Health            : '+String(healthState.state||'UNKNOWN')+' · '+String(healthState.lifecycle||'UNKNOWN'),
    'Arduino link      : '+(arduino.without_arduino?'disabled by launch flag':String(arduino.state||'UNKNOWN')+' · '+(arduino.connected?'connected':'disconnected')),
    'Automatic commands: '+(arduino.automatic_commands_enabled?'ON':'OFF'),
    'Last speed        : '+(control.speed==null?'—':String(control.speed)),
    'Last steering     : '+(control.angle==null?'—':String(control.angle)),
    'Health faults     : '+(faults.length?faults.join(', '):'none reported'),
    'Safety disclaimer : RUN_LVL STOP is a software request, not a hardware emergency stop.'].join('\n');
}
async function streamTerminalExecuteConfigGet(key){
  if(!key)throw new Error('Usage: config.get <KEY>');
  const cache=await streamTerminalLoadConfig(true),wanted=String(key).toUpperCase();
  const group=Object.prototype.hasOwnProperty.call(cache.advanced,wanted)?'advanced':Object.prototype.hasOwnProperty.call(cache.values,wanted)?'values':null;
  if(!group)throw new Error('Unknown setting: '+wanted+'. Use config.list to see valid settings.');
  return wanted+' = '+streamTerminalJson(cache[group][wanted])+'  ['+group+']';
}
async function streamTerminalExecuteConfigSet(key,rawValue){
  if(!key||rawValue===undefined)throw new Error('Usage: config.set <KEY> <VALUE>');
  if(!STREAM_CONTROL_ALLOWED)throw new Error('Dashboard is read-only.');
  const wanted=String(key).toUpperCase();
  if(wanted==='RUN_LVL')throw new Error('Use robot.stop or robot.resume. RUN_LVL cannot be changed through config.set.');
  if(wanted==='SEND_AUTOMATIC_ARDUINO_COMMANDS')throw new Error('Use arduino.auto on/off so the terminal can apply the correct safety confirmation.');
  const cache=await streamTerminalLoadConfig(true);
  const advanced=Object.prototype.hasOwnProperty.call(cache.advanced,wanted),base=Object.prototype.hasOwnProperty.call(cache.values,wanted);
  if(!advanced&&!base)throw new Error('Unknown setting: '+wanted+'. Use config.list to see valid settings.');
  const value=streamTerminalParseValue(rawValue,advanced?cache.advanced[wanted]:cache.values[wanted]),payload={};
  payload[wanted]=value;
  const result=advanced
    ?await streamTerminalRequest('/set_advanced',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})
    :await streamTerminalRequest('/update_conf',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  streamTerminalConfigCache=null;
  return wanted+' updated: '+streamTerminalJson(advanced?(result.advanced||{})[wanted]:(result.values||{})[wanted]);
}
async function streamTerminalExecute(line){
  const tokens=streamTerminalParse(line);if(!tokens.length)return;
  streamTerminalPrompt(line);streamTerminalHistory.push(String(line));
  if(streamTerminalHistory.length>100)streamTerminalHistory.shift();
  streamTerminalHistoryIndex=streamTerminalHistory.length;streamTerminalDraft='';
  const name=tokens.shift().toLowerCase();
  try{
    let output='',helpEntries=null,helpQuery='';
    if(name==='help'){
      helpQuery=String(tokens[0]||'').toLowerCase();
      helpEntries=STREAM_TERMINAL_COMMANDS.filter(function(item){return !helpQuery||item.name.indexOf(helpQuery)>=0;});
    }else if(name==='clear'){
      streamTerminalClearOutput();return;
    }else if(name==='history'){
      output=streamTerminalHistory.slice(-30).map(function(item,index){return String(Math.max(1,streamTerminalHistory.length-30+index)).padStart(3,' ')+'  '+item;}).join('\n')||'No commands in this session.';
    }else if(name==='mode.status'){
      const result=await streamTerminalRequest('/api/mode');
      output='Mode: '+String(result.mode||'unknown').toUpperCase()+'\nFeatures:\n'+streamTerminalJson(result.features||{});
    }else if(name==='robot.status'){
      output=await streamTerminalRobotStatus();
    }else if(name==='robot.stop'||name==='robot.resume'){
      const arduinoState=await streamTerminalRequest('/api/arduino-output');
      if(!arduinoState.automatic_commands_enabled)throw new Error('Automatic Python-to-Arduino commands are suppressed. This dashboard safety action cannot be relied on to transmit the normal controller stop/resume command. Use the physical emergency stop for an immediate hazard, or run arduino.auto on before using robot.stop/robot.resume.');
      if(typeof safetyAction!=='function')throw new Error('The dashboard safety action is unavailable.');
      await safetyAction(name==='robot.stop'?'stop':'resume',{skipConfirm:name==='robot.stop',source:'command-terminal'});
      output='Safety action flow completed or was cancelled. Run robot.status to verify the current state.';
    }else if(name==='arduino.status'){
      output=streamTerminalFormatArduino(await streamTerminalRequest('/api/arduino-output'));
    }else if(name==='arduino.auto'){
      const action=String(tokens[0]||'status').toLowerCase();
      if(action==='status')output=streamTerminalFormatArduino(await streamTerminalRequest('/api/arduino-output'));
      else if(action==='on'||action==='enable')output=await streamTerminalSetAutomaticCommands(true);
      else if(action==='off'||action==='disable'){
        output=await streamTerminalSetAutomaticCommands(false);
      }
      else throw new Error('Usage: arduino.auto <on|off|status>');
    }else if(name==='arduino.enable'){
      output=await streamTerminalSetAutomaticCommands(true);
    }else if(name==='arduino.disable'){
      output=await streamTerminalSetAutomaticCommands(false);
    }else if(name==='arduino.send'){
      const command=tokens.join(' ').trim();if(!command)throw new Error('Usage: arduino.send <serial command>');
      if(!STREAM_CONTROL_ALLOWED)throw new Error('Dashboard is read-only.');
      const result=await streamTerminalRequest('/api/arduino-command',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({command:command})});
      output='Transmitted: '+result.command+'\nDelivery: '+String(result.delivery_status||'unknown')+'\n'+String(result.message||'');
      if(result.execution_confirmed===false)output+='\nNote: firmware receipt and physical execution are not confirmed.';
    }else if(name==='config.list'){
      const cache=await streamTerminalLoadConfig(true),filter=String(tokens.join(' ')||'').toLowerCase();
      const keys=streamTerminalAllConfigKeys(cache).filter(function(key){return !filter||key.toLowerCase().indexOf(filter)>=0;});
      output=keys.length?keys.map(function(key){const group=Object.prototype.hasOwnProperty.call(cache.advanced,key)?cache.advanced:cache.values;return key+' = '+String(group[key]);}).join('\n'):'No settings match the filter.';
    }else if(name==='config.get'){
      output=await streamTerminalExecuteConfigGet(tokens[0]);
    }else if(name==='config.set'){
      output=await streamTerminalExecuteConfigSet(tokens[0],tokens.slice(1).join(' '));
    }else if(name==='panel'){
      const query=tokens.join(' ').trim().toLowerCase();if(!query)throw new Error('Usage: panel <name>');
      const panels=Array.from(document.querySelectorAll('.right-panel details.dock-panel'));
      const match=panels.find(function(panel){const summary=panel.querySelector(':scope > summary');return summary&&summary.textContent.toLowerCase().indexOf(query)>=0;});
      if(!match)throw new Error('No settings panel matches "'+query+'".');
      let current=match;while(current&&current.matches&&current.matches('details.dock-panel')){current.open=true;current=current.parentElement?current.parentElement.closest('details.dock-panel'):null;}
      match.scrollIntoView({behavior:'smooth',block:'center'});
      output='Opened settings panel: '+match.querySelector(':scope > summary').textContent.trim();
    }else if(name==='camera.freeze'||name==='camera.live'){
      const button=streamTerminalElement(name==='camera.freeze'?'freeze_btn':'unfreeze_btn');
      if(!button)throw new Error('Camera display control is unavailable.');
      button.click();output=name==='camera.freeze'?'Camera display frozen.':'Live camera display restored.';
    }else{
      const names=STREAM_TERMINAL_COMMANDS.map(function(item){return item.name;});
      const near=names.filter(function(item){return item.indexOf(name)>=0||name.indexOf(item)>=0;}).slice(0,4);
      throw new Error('Unknown command: '+name+'. Try help or Ctrl+Space.'+(near.length?'\nDid you mean: '+near.join(', ')+'?':''));
    }
    if(helpEntries)streamTerminalPrintHelp(helpEntries,helpQuery);
    else if(output)streamTerminalPrint(output,'success');
  }catch(error){streamTerminalPrint('[error] '+(error&&error.message?error.message:String(error)),'error');}
  streamTerminalSyncInput();
}
function streamTerminalCompletionValues(raw,allowRemote){
  const source=String(raw||''),trimmed=source.trimStart(),hasTrailingSpace=/\s$/.test(source),tokens=streamTerminalParse(source);
  if(!trimmed||tokens.length===0||(tokens.length===1&&!hasTrailingSpace)){
    const prefix=trimmed.toLowerCase();
    return STREAM_TERMINAL_COMMANDS.map(function(item){return item.name;})
      .filter(function(name){return name.toLowerCase().indexOf(prefix)===0;})
      .map(function(name){return {value:name,description:STREAM_TERMINAL_COMMANDS.find(function(item){return item.name===name;}).description};});
  }
  const command=tokens[0].toLowerCase(),partial=hasTrailingSpace?'':String(tokens[tokens.length-1]||'');
  const base=hasTrailingSpace?source:source.slice(0,source.lastIndexOf(partial));
  let options=[];
  if(command==='arduino.auto')options=['on','off','status'];
  else if(command==='config.get'||command==='config.set'||command==='config.list'){
    if(command==='config.list'&&tokens.length>1)return [];
    const makeMatches=function(cache){
      const prefix=partial.toUpperCase();
      return streamTerminalAllConfigKeys(cache).filter(function(key){return key.indexOf(prefix)===0;}).slice(0,40)
        .map(function(key){return {value:base+key,description:'Configuration key'};});
    };
    if(streamTerminalConfigCache)return makeMatches(streamTerminalConfigCache);
    if(!allowRemote)return [];
    return streamTerminalLoadConfig(false).then(makeMatches);
  }else if(command==='panel'){
    options=Array.from(document.querySelectorAll('.right-panel details.dock-panel > summary')).map(function(node){return node.textContent.trim();});
  }else if(command==='camera')options=['freeze','live'];
  else if(command==='arduino.send')options=['status','stop','heartbeat','motor 0','lane manual','lane stop','set left','set right','save','encoder telemetry on','encoder telemetry off','clear leds','all leds on'];
  const prefix=partial.toLowerCase();
  return options.filter(function(value){return !prefix||value.toLowerCase().indexOf(prefix)===0;})
    .map(function(value){return {value:base+value,description:'Suggested argument'};});
}
function streamTerminalCommonPrefix(values){
  if(!values.length)return '';
  let prefix=values[0];
  for(let i=1;i<values.length;i++){
    let j=0;while(j<prefix.length&&j<values[i].length&&prefix[j].toLowerCase()===values[i][j].toLowerCase())j++;
    prefix=prefix.slice(0,j);
  }
  return prefix;
}
function streamTerminalSyncInput(){
  const input=streamTerminalElement('ext_terminal_input'),typed=streamTerminalElement('ext_terminal_ghost_typed');
  const suffix=streamTerminalElement('ext_terminal_ghost_suffix');if(!input||!typed||!suffix)return;
  const query=input.value,ghost=streamTerminalElement('ext_terminal_ghost');
  typed.replaceChildren();streamTerminalAppendHighlightedCommand(typed,query);
  if(ghost){ghost.hidden=!query;ghost.style.transform='translateX(-'+(input.scrollLeft||0)+'px)';}
  if(!query){suffix.textContent='';return;}
  const update=function(values){
    if(input.value!==query)return;
    const matching=values.filter(function(item){return item.value.toLowerCase().indexOf(query.toLowerCase())===0;});
    let completion=matching.length===1?matching[0].value:streamTerminalCommonPrefix(matching.map(function(item){return item.value;}));
    if(completion.length<=query.length)completion='';
    suffix.textContent=completion?completion.slice(query.length):'';
  };
  const maybe=streamTerminalCompletionValues(query,false);
  if(maybe&&typeof maybe.then==='function')maybe.then(update);else update(maybe);
}
function streamTerminalPositionSuggestions(){
  const input=streamTerminalElement('ext_terminal_input');
  const host=streamTerminalElement('ext_terminal_suggestions');
  const output=streamTerminalElement('ext_terminal_output');
  if(!input||!host||!output||host.hidden)return;
  const outputRect=output.getBoundingClientRect(),inputRect=input.getBoundingClientRect();
  if(!outputRect.width||!outputRect.height||!inputRect.width)return;

  const caretIndex=typeof input.selectionStart==='number'?input.selectionStart:input.value.length;
  const prefix=input.value.slice(0,caretIndex);
  let textWidth=prefix.length*7.2;
  try{
    if(!streamTerminalMeasureContext){
      const canvas=document.createElement('canvas');
      streamTerminalMeasureContext=canvas.getContext('2d');
    }
    if(streamTerminalMeasureContext){
      const inputStyle=window.getComputedStyle(input);
      streamTerminalMeasureContext.font=inputStyle.font||'12px monospace';
      textWidth=streamTerminalMeasureContext.measureText(prefix).width;
      const letterSpacing=parseFloat(inputStyle.letterSpacing);
      if(Number.isFinite(letterSpacing))textWidth+=letterSpacing*prefix.length;
    }
  }catch(_){}
  const panelWidth=Math.max(120,Math.min(520,output.clientWidth-24));
  host.style.width=panelWidth+'px';
  host.style.maxHeight=Math.max(100,Math.min(280,Math.round(output.clientHeight*.42)))+'px';

  const scrollLeft=output.scrollLeft||0,scrollTop=output.scrollTop||0;
  const caretX=inputRect.left-outputRect.left+scrollLeft-output.clientLeft+
    Math.max(0,Math.min(inputRect.width,textWidth-(input.scrollLeft||0)));
  const caretTop=inputRect.top-outputRect.top+scrollTop-output.clientTop;
  const caretBottom=caretTop+inputRect.height;
  const visibleLeft=scrollLeft+8,visibleRight=scrollLeft+output.clientWidth-8;
  const visibleTop=scrollTop+8,visibleBottom=scrollTop+output.clientHeight-8;
  const measuredHeight=host.getBoundingClientRect().height;
  let left=caretX;
  if(left+panelWidth>visibleRight)left=caretX-panelWidth;
  left=Math.max(visibleLeft,Math.min(left,visibleRight-panelWidth));
  let top=caretTop-measuredHeight-8;
  if(top<visibleTop)top=caretBottom+8;
  if(top+measuredHeight>visibleBottom)top=Math.max(visibleTop,visibleBottom-measuredHeight);
  host.style.left=left+'px';
  host.style.right='auto';
  host.style.top=top+'px';
  host.style.bottom='auto';
  host.dataset.anchor='caret';
}
function streamTerminalRenderSuggestionMessage(host,message,state){
  host.replaceChildren();
  const row=document.createElement('div');row.className='terminal-suggestion-empty'+(state?' is-'+state:'');
  row.textContent=message;host.appendChild(row);host.dataset.state=state||'empty';host.hidden=false;
  streamTerminalPositionSuggestions();
}
function streamTerminalRenderSuggestionValues(host,input,query,token,values){
  if(token!==streamTerminalSuggestionRenderToken||input.value!==query||!streamTerminalSuggestionsOpen)return;
  host.replaceChildren();host.dataset.state='ready';
  if(!Array.isArray(values)||!values.length){
    streamTerminalRenderSuggestionMessage(host,query.trim()?'No matches for this input. Press Esc to close.':'No suggestions available. Type a command or use help.','empty');
    return;
  }
  streamTerminalSuggestionIndex=0;
  values.slice(0,12).forEach(function(item,index){
    const button=document.createElement('button');button.type='button';
    button.className='terminal-suggestion'+(index===0?' is-selected':'');
    button.setAttribute('role','option');button.setAttribute('aria-selected',String(index===0));
    const value=document.createElement('code');value.textContent=item.value;
    const description=document.createElement('span');description.textContent=item.description||'';
    button.append(value,description);
    button.addEventListener('click',function(){
      streamTerminalResetCompletionCycle();input.value=item.value;streamTerminalHideSuggestions();
      streamTerminalSyncInput();input.focus({preventScroll:true});
      input.setSelectionRange(input.value.length,input.value.length);
    });
    host.appendChild(button);
  });
  host.hidden=false;
  streamTerminalPositionSuggestions();
}
function streamTerminalRenderSuggestions(){
  const input=streamTerminalElement('ext_terminal_input'),host=streamTerminalElement('ext_terminal_suggestions');
  if(!input||!host)return;
  const query=input.value,token=++streamTerminalSuggestionRenderToken;
  streamTerminalRenderSuggestionMessage(host,'Loading suggestions…','loading');
  let values;
  try{values=streamTerminalCompletionValues(query,true);}
  catch(error){
    streamTerminalRenderSuggestionMessage(host,'Could not load suggestions: '+(error&&error.message?error.message:String(error)),'error');
    return;
  }
  if(values&&typeof values.then==='function'){
    let settled=false;
    const timeout=window.setTimeout(function(){
      if(settled||token!==streamTerminalSuggestionRenderToken)return;
      settled=true;
      streamTerminalRenderSuggestionMessage(host,'Suggestions are taking too long. Check the Stream connection and press Ctrl+Space to retry.','error');
    },2000);
    values.then(function(result){
      if(settled)return;settled=true;window.clearTimeout(timeout);
      streamTerminalRenderSuggestionValues(host,input,query,token,result);
    }).catch(function(error){
      if(settled)return;settled=true;window.clearTimeout(timeout);
      if(token!==streamTerminalSuggestionRenderToken||!streamTerminalSuggestionsOpen)return;
      streamTerminalRenderSuggestionMessage(host,'Could not load suggestions: '+(error&&error.message?error.message:'request failed')+'. Press Ctrl+Space to retry.','error');
    });
    return;
  }
  streamTerminalRenderSuggestionValues(host,input,query,token,values);
}
function streamTerminalHideSuggestions(){
  streamTerminalSuggestionRenderToken++;
  const host=streamTerminalElement('ext_terminal_suggestions');
  if(host){host.hidden=true;host.replaceChildren();delete host.dataset.state;}
  streamTerminalSuggestionsOpen=false;streamTerminalSuggestionIndex=0;
}
function streamTerminalResetCompletionCycle(){streamTerminalCompletionCycle=null;}
function streamTerminalChooseSuggestion(){
  const host=streamTerminalElement('ext_terminal_suggestions'),item=host&&host.querySelectorAll('.terminal-suggestion')[streamTerminalSuggestionIndex];
  const input=streamTerminalElement('ext_terminal_input');if(!item||!input)return false;
  const value=item.querySelector('code');if(!value)return false;
  streamTerminalResetCompletionCycle();input.value=value.textContent;
  streamTerminalHideSuggestions();streamTerminalSyncInput();input.focus({preventScroll:true});
  input.setSelectionRange(input.value.length,input.value.length);return true;
}
function streamTerminalApplyCompletion(input,source,candidates,reverse,cycle){
  if(!candidates.length)return false;
  if(!cycle||cycle.applied!==source){
    cycle={source:source,candidates:candidates,index:reverse?candidates.length-1:0,applied:source};
  }else{
    cycle.index=(cycle.index+(reverse?-1:1)+cycle.candidates.length)%cycle.candidates.length;
  }
  cycle.applied=cycle.candidates[cycle.index];
  streamTerminalCompletionCycle=cycle;
  input.value=cycle.applied;
  streamTerminalHideSuggestions();
  streamTerminalSyncInput();
  input.focus({preventScroll:true});
  input.setSelectionRange(input.value.length,input.value.length);
  return true;
}
function streamTerminalCycleCompletion(reverse){
  const input=streamTerminalElement('ext_terminal_input');if(!input)return false;
  if(input.selectionStart!==input.value.length||input.selectionEnd!==input.value.length)return false;
  const source=input.value,cycle=streamTerminalCompletionCycle;
  if(cycle&&cycle.applied===source){
    return streamTerminalApplyCompletion(input,source,cycle.candidates,reverse,cycle);
  }
  const values=streamTerminalCompletionValues(source,true);
  if(values&&typeof values.then==='function'){
    return values.then(function(items){
      if(input.value!==source)return false;
      return streamTerminalApplyCompletion(input,source,items.map(function(item){return item.value;}),reverse,null);
    });
  }
  return streamTerminalApplyCompletion(input,source,values.map(function(item){return item.value;}),reverse,null);
}

function openCommandTerminal(){
  const modal=streamTerminalElement('ext_command_terminal'),input=streamTerminalElement('ext_terminal_input');if(!modal||!input)return;
  if(typeof closeCommandPalette==='function')closeCommandPalette();
  streamTerminalOpener=document.activeElement;modal.hidden=false;modal.classList.add('is-open');modal.setAttribute('aria-hidden','false');
  if(!streamTerminalHasWelcomed){streamTerminalPrint('Stream Command Terminal · '+streamTerminalMode.toUpperCase()+'\nType help to list commands. Press Ctrl+Space for contextual suggestions.','muted');streamTerminalHasWelcomed=true;}
  input.value='';streamTerminalHideSuggestions();streamTerminalSyncInput();window.requestAnimationFrame(function(){input.focus();});
  streamTerminalRequest('/api/mode').then(function(result){streamTerminalSetMode(result.mode);}).catch(function(){});
}
function closeCommandTerminal(){
  const modal=streamTerminalElement('ext_command_terminal');if(!modal)return;
  modal.classList.remove('is-open');modal.setAttribute('aria-hidden','true');modal.hidden=true;streamTerminalHideSuggestions();
  if(streamTerminalOpener&&typeof streamTerminalOpener.focus==='function'&&streamTerminalOpener.isConnected){
    try{streamTerminalOpener.focus({preventScroll:true});}catch(_){streamTerminalOpener.focus();}
  }
}
function toggleCommandTerminal(){if(streamTerminalIsOpen())closeCommandTerminal();else openCommandTerminal();}
function installCommandTerminal(){
  const modal=streamTerminalElement('ext_command_terminal'),close=streamTerminalElement('ext_terminal_close');
  const form=streamTerminalElement('ext_terminal_form'),input=streamTerminalElement('ext_terminal_input');if(!modal||!close||!form||!input)return;
  const card=modal.querySelector('.command-terminal-card');
  if(card)card.addEventListener('click',function(event){
    const target=event.target;
    // Only clicks on genuinely empty terminal surfaces focus the prompt.
    // Clicks on output rows must remain native so users can select and copy text.
    if(target!==card&&target!==streamTerminalElement('ext_terminal_output'))return;
    input.focus({preventScroll:true});
    input.setSelectionRange(input.value.length,input.value.length);
    if(streamTerminalSuggestionsOpen)streamTerminalPositionSuggestions();
  });
  input.addEventListener('click',function(){if(streamTerminalSuggestionsOpen)streamTerminalPositionSuggestions();});
  input.addEventListener('select',function(){if(streamTerminalSuggestionsOpen)streamTerminalPositionSuggestions();});
  input.addEventListener('keyup',function(event){
    if(streamTerminalSuggestionsOpen&&['ArrowLeft','ArrowRight','Home','End'].indexOf(event.key)!==-1)streamTerminalPositionSuggestions();
  });
  window.addEventListener('resize',function(){if(streamTerminalSuggestionsOpen)streamTerminalPositionSuggestions();});
  close.addEventListener('click',closeCommandTerminal);
  modal.addEventListener('click',function(event){if(event.target===modal)closeCommandTerminal();});
  form.addEventListener('submit',function(event){
    event.preventDefault();
    const line=input.value.trim();
    streamTerminalHideSuggestions();
    if(!line){
      streamTerminalPrompt('');
      streamTerminalResetCompletionCycle();
      input.value='';streamTerminalSyncInput();input.focus({preventScroll:true});
      input.setSelectionRange(0,0);
      return;
    }
    input.value='';streamTerminalSyncInput();
    streamTerminalResetCompletionCycle();
    streamTerminalExecute(line);
    input.focus({preventScroll:true});
  });
  input.addEventListener('input',function(){
    streamTerminalResetCompletionCycle();streamTerminalHideSuggestions();
    streamTerminalHistoryIndex=streamTerminalHistory.length;streamTerminalDraft=input.value;streamTerminalSyncInput();
  });
  input.addEventListener('scroll',function(){streamTerminalSyncInput();});
  input.addEventListener('keydown',function(event){
    if(event.ctrlKey&&event.code==='KeyC'){
      const inputSelection=input.selectionStart!==input.selectionEnd;
      const pageSelection=window.getSelection();
      const outputSelection=!!(pageSelection&&!pageSelection.isCollapsed&&String(pageSelection));
      if(inputSelection||outputSelection)return;
      event.preventDefault();streamTerminalInterruptInput();return;
    }
    if((event.ctrlKey||event.metaKey)&&(event.code==='Space'||event.key===' ')){
      event.preventDefault();streamTerminalSuggestionsOpen=true;
      input.focus({preventScroll:true});streamTerminalRenderSuggestions();return;
    }
    if(event.key==='Tab'){
      event.preventDefault();
      if(streamTerminalSuggestionsOpen&&streamTerminalChooseSuggestion())return;
      const cycleResult=streamTerminalCycleCompletion(event.shiftKey);if(cycleResult&&typeof cycleResult.catch==='function')cycleResult.catch(function(){});
      return;
    }
    if(event.key==='ArrowRight'&&input.selectionStart===input.value.length&&input.selectionEnd===input.value.length){
      event.preventDefault();
      if(streamTerminalSuggestionsOpen&&streamTerminalChooseSuggestion())return;
      const cycleResult=streamTerminalCycleCompletion(false);if(cycleResult&&typeof cycleResult.catch==='function')cycleResult.catch(function(){});
      return;
    }
    if(event.key==='Escape'){
      event.preventDefault();
      if(streamTerminalSuggestionsOpen)streamTerminalHideSuggestions();
      input.focus({preventScroll:true});
      return;
    }
    if(streamTerminalSuggestionsOpen&&(event.key==='ArrowDown'||event.key==='ArrowUp')){
      const options=streamTerminalElement('ext_terminal_suggestions').querySelectorAll('.terminal-suggestion');
      if(options.length){
        event.preventDefault();streamTerminalSuggestionIndex=(streamTerminalSuggestionIndex+(event.key==='ArrowDown'?1:-1)+options.length)%options.length;
        options.forEach(function(option,index){option.classList.toggle('is-selected',index===streamTerminalSuggestionIndex);option.setAttribute('aria-selected',String(index===streamTerminalSuggestionIndex));});
        options[streamTerminalSuggestionIndex].scrollIntoView({block:'nearest'});
      }return;
    }
    if(event.key==='Enter'&&streamTerminalSuggestionsOpen){if(streamTerminalChooseSuggestion()){event.preventDefault();return;}}
    if(event.key==='ArrowUp'||event.key==='ArrowDown'){
      if(streamTerminalSuggestionsOpen)return;event.preventDefault();streamTerminalResetCompletionCycle();
      if(event.key==='ArrowUp'){
        if(streamTerminalHistoryIndex===streamTerminalHistory.length)streamTerminalDraft=input.value;
        streamTerminalHistoryIndex=Math.max(0,streamTerminalHistoryIndex-1);input.value=streamTerminalHistory[streamTerminalHistoryIndex]||'';
      }else{
        streamTerminalHistoryIndex=Math.min(streamTerminalHistory.length,streamTerminalHistoryIndex+1);
        input.value=streamTerminalHistoryIndex===streamTerminalHistory.length?streamTerminalDraft:(streamTerminalHistory[streamTerminalHistoryIndex]||'');
      }
      streamTerminalSyncInput();return;
    }
    if(event.ctrlKey&&event.code==='KeyL'){event.preventDefault();streamTerminalClearOutput();}
  });
  window.openStreamCommandTerminal=openCommandTerminal;window.closeStreamCommandTerminal=closeCommandTerminal;window.isStreamCommandTerminalOpen=streamTerminalIsOpen;
}
]
  ];
  node.replaceChildren();
  parts.forEach(function(part){
    const span=document.createElement('span');span.className=part[0];span.textContent=part[1];node.appendChild(span);
  });
}
function streamTerminalIsOpen(){const modal=streamTerminalElement('ext_command_terminal');return !!(modal&&modal.classList.contains('is-open'));}
function streamTerminalRequest(url,options){
  const sender=typeof nativeFetch==='function'?nativeFetch:window.fetch.bind(window);
  return sender(url,Object.assign({cache:'no-store'},options||{})).then(async function(response){
    const payload=await response.json().catch(function(){return {};});
    if(!response.ok||payload.success===false)throw new Error(payload.message||payload.reason||('HTTP '+response.status));
    return payload;
  });
}
function streamTerminalInsertOutputNode(output,node){
  const activePrompt=streamTerminalElement('ext_terminal_form');
  if(activePrompt&&activePrompt.parentElement===output)output.insertBefore(node,activePrompt);
  else output.appendChild(node);
}
function streamTerminalClearOutput(){
  const output=streamTerminalElement('ext_terminal_output'),activePrompt=streamTerminalElement('ext_terminal_form');
  const input=streamTerminalElement('ext_terminal_input'),suggestions=streamTerminalElement('ext_terminal_suggestions');
  if(!output)return;
  const selectionStart=input&&typeof input.selectionStart==='number'?input.selectionStart:0;
  const selectionEnd=input&&typeof input.selectionEnd==='number'?input.selectionEnd:selectionStart;
  streamTerminalHideSuggestions();
  output.replaceChildren();
  if(suggestions)output.appendChild(suggestions);
  if(activePrompt)output.appendChild(activePrompt);
  output.scrollTop=output.scrollHeight;
  if(input){
    input.focus({preventScroll:true});
    try{input.setSelectionRange(selectionStart,selectionEnd);}catch(_){}
    streamTerminalSyncInput();
  }
}
function streamTerminalAppendHighlightedCommand(target,line){
  const tokenPattern=/("(?:\\.|[^"])*"|'(?:\\.|[^'])*'|\s+|[^\s]+)/g;
  const knownCommands=STREAM_TERMINAL_COMMANDS.map(function(item){return item.name.toLowerCase();});
  let firstWord=true,match;
  while((match=tokenPattern.exec(String(line||'')))!==null){
    const token=match[0];
    if(/^\s+$/.test(token)){target.appendChild(document.createTextNode(token));continue;}
    const span=document.createElement('span');
    if(firstWord){
      span.className=knownCommands.some(function(name){return name.indexOf(token.toLowerCase())===0;})?'terminal-token-command':'terminal-token-command-unknown';
      firstWord=false;
    }else if(/^["']/.test(token))span.className='terminal-token-string';
    else if(/^--?[a-z0-9_-]+$/i.test(token))span.className='terminal-token-flag';
    else if(/^[A-Z][A-Z0-9_]{2,}$/.test(token))span.className='terminal-token-setting';
    else if(/^(true|false|on|off|status|enable|disable|freeze|live)$/i.test(token))span.className='terminal-token-keyword';
    else if(/^[+-]?\d+(?:\.\d+)?$/.test(token))span.className='terminal-token-number';
    else if(token.indexOf('.')>=0)span.className='terminal-token-path';
    else span.className='terminal-token-argument';
    span.textContent=token;target.appendChild(span);
  }
}
function streamTerminalAppendHighlightedOutput(target,message){
  const lines=String(message==null?'':message).split('\n');
  const tokenPattern=/"(?:\\.|[^"])*"(?=\s*:)|"(?:\\.|[^"])*"|'(?:\\.|[^'])*'|\b(?:true|false|null|undefined|on|off|connected|disconnected|enabled|disabled|stop|race|city|unknown)\b|-?\b\d+(?:\.\d+)?%?/gi;
  lines.forEach(function(line,index){
    if(index)target.appendChild(document.createTextNode('\n'));
    const alertPrefix=line.match(/^(\s*)(\[error\]|error\b)/i);
    if(alertPrefix){
      target.appendChild(document.createTextNode(alertPrefix[1]));
      const alert=document.createElement('span');alert.className='terminal-token-error';alert.textContent=alertPrefix[2];target.appendChild(alert);
      line=line.slice(alertPrefix[0].length);
    }
    const label=line.match(/^(\s*)([A-Za-z][A-Za-z0-9 _./-]{0,40}?\s*:)(\s*)(.*)$/);
    if(label){
      target.appendChild(document.createTextNode(label[1]));
      const key=document.createElement('span');key.className='terminal-token-output-label';key.textContent=label[2];target.appendChild(key);
      target.appendChild(document.createTextNode(label[3]));line=label[4];
    }
    let cursor=0,match;
    tokenPattern.lastIndex=0;
    while((match=tokenPattern.exec(line))!==null){
      if(match.index>cursor)target.appendChild(document.createTextNode(line.slice(cursor,match.index)));
      const token=match[0],span=document.createElement('span');
      if(/^["']/.test(token))span.className=/^["].*["]$/.test(token)&&/\s*:/.test(line.slice(match.index+token.length,match.index+token.length+4))?'terminal-token-json-key':'terminal-token-string';
      else if(/^(true|false|null|undefined)$/i.test(token))span.className='terminal-token-boolean';
      else if(/^(on|off|connected|disconnected|enabled|disabled|stop|race|city|unknown)$/i.test(token))span.className='terminal-token-keyword';
      else span.className='terminal-token-number';
      span.textContent=token;target.appendChild(span);cursor=tokenPattern.lastIndex;
    }
    if(cursor<line.length)target.appendChild(document.createTextNode(line.slice(cursor)));
  });
}
function streamTerminalPrint(message,tone){
  const output=streamTerminalElement('ext_terminal_output');if(!output)return;
  const block=document.createElement('pre');block.className='terminal-output-line terminal-output-rich'+(tone?' is-'+tone:'');
  streamTerminalAppendHighlightedOutput(block,message);streamTerminalInsertOutputNode(output,block);
  const suggestions=streamTerminalElement('ext_terminal_suggestions'),activePrompt=streamTerminalElement('ext_terminal_form');
  while(output.children.length>141){
    const first=output.firstElementChild;
    const oldest=first===suggestions?first.nextElementSibling:first;
    if(!oldest||oldest===activePrompt)break;
    output.removeChild(oldest);
  }
  output.scrollTop=output.scrollHeight;
}
function streamTerminalInterruptInput(){
  const output=streamTerminalElement('ext_terminal_output'),input=streamTerminalElement('ext_terminal_input');
  if(!output||!input)return;
  const row=document.createElement('div');row.className='terminal-command-line is-interrupted';
  const prompt=document.createElement('span');prompt.className='terminal-command-prompt';prompt.textContent='robot@'+streamTerminalMode+':~$';
  const command=document.createElement('code');command.className='terminal-command-text';
  streamTerminalAppendHighlightedCommand(command,input.value);
  const marker=document.createElement('span');marker.className='terminal-token-interrupt';marker.textContent='^C';
  row.append(prompt,command,document.createTextNode(' '),marker);
  streamTerminalInsertOutputNode(output,row);
  output.scrollTop=output.scrollHeight;
  streamTerminalResetCompletionCycle();streamTerminalHideSuggestions();
  input.value='';streamTerminalHistoryIndex=streamTerminalHistory.length;streamTerminalDraft='';
  streamTerminalSyncInput();input.focus({preventScroll:true});input.setSelectionRange(0,0);
}
function streamTerminalPrompt(line){
  const output=streamTerminalElement('ext_terminal_output');if(!output)return;
  const row=document.createElement('div');row.className='terminal-command-line';
  const prompt=document.createElement('span');prompt.className='terminal-command-prompt';prompt.textContent='robot@'+streamTerminalMode+':~$';
  const command=document.createElement('code');command.className='terminal-command-text';
  streamTerminalAppendHighlightedCommand(command,line);row.append(prompt,command);
  streamTerminalInsertOutputNode(output,row);output.scrollTop=output.scrollHeight;
}
function streamTerminalSetMode(mode){
  streamTerminalMode=String(mode||'city').toLowerCase();
  const label=streamTerminalElement('ext_terminal_mode');if(label)label.textContent=streamTerminalMode.toUpperCase();
  const prompt=streamTerminalElement('ext_terminal_prompt');if(prompt)prompt.textContent='robot@'+streamTerminalMode+':~$';
}
function streamTerminalParse(line){
  const tokens=[],pattern=/"((?:\\.|[^"])*)"|'((?:\\.|[^'])*)'|(\S+)/g;let match;
  while((match=pattern.exec(String(line||'')))!==null){
    tokens.push(match[1]!==undefined?match[1].replace(/\\(["\\])/g,'$1'):match[2]!==undefined?match[2].replace(/\\(['\\])/g,'$1'):match[3]);
  }
  return tokens;
}
function streamTerminalJson(value){try{return JSON.stringify(value,null,2);}catch(_){return String(value);}}
function streamTerminalLoadConfig(force){
  if(streamTerminalConfigCache&&!force)return Promise.resolve(streamTerminalConfigCache);
  if(streamTerminalConfigLoadPromise&&!force)return streamTerminalConfigLoadPromise;
  const request=Promise.all([streamTerminalRequest('/get_advanced'),streamTerminalRequest('/get_values')]).then(function(responses){
    streamTerminalConfigCache={advanced:responses[0].advanced||{},values:responses[1].values||{}};
    return streamTerminalConfigCache;
  });
  const bounded=new Promise(function(resolve,reject){
    let settled=false;
    const timeout=window.setTimeout(function(){
      if(settled)return;settled=true;
      reject(new Error('Loading configuration suggestions timed out. Check the Stream connection and press Ctrl+Space to retry.'));
    },1800);
    request.then(function(value){
      if(settled)return;settled=true;window.clearTimeout(timeout);resolve(value);
    },function(error){
      if(settled)return;settled=true;window.clearTimeout(timeout);reject(error);
    });
  });
  const tracked=bounded.finally(function(){
    if(streamTerminalConfigLoadPromise===tracked)streamTerminalConfigLoadPromise=null;
  });
  streamTerminalConfigLoadPromise=tracked;
  return tracked;
}
function streamTerminalAllConfigKeys(cache){return Object.keys(cache.advanced).concat(Object.keys(cache.values)).sort(function(a,b){return a.localeCompare(b);});}
function streamTerminalParseValue(raw,current){
  const value=String(raw);
  if(typeof current==='boolean'){
    if(/^(true|on|yes|1)$/i.test(value))return true;
    if(/^(false|off|no|0)$/i.test(value))return false;
    throw new Error('Expected true/false or on/off for this setting.');
  }
  if(typeof current==='number'){const number=Number(value);if(!Number.isFinite(number))throw new Error('This setting requires a finite number.');return number;}
  if(Array.isArray(current)){
    const parts=value.split(',').map(function(item){return Number(item.trim());});
    if(!parts.length||parts.some(function(item){return !Number.isFinite(item);}))throw new Error('Array values must be comma-separated finite numbers.');
    return parts;
  }
  return value;
}
function streamTerminalFormatArduino(status){
  const policy=typeof status.automatic_commands_enabled==='boolean'?(status.automatic_commands_enabled?'ON · ENABLED':'OFF · SUPPRESSED'):'UNKNOWN';
  const connection=status.without_arduino?'DISABLED (--without-arduino)':String(status.state||'UNKNOWN')+' · '+(status.connected?'connected':'not connected');
  return ['Arduino connection : '+connection,'Hardware available : '+(status.hardware_available?'yes':'no'),
    'Automatic Python commands : '+policy,'Manual serial console : '+(status.connected&&!status.without_arduino?'available when controls are enabled':'unavailable'),status.message||'']
    .filter(Boolean).join('\n');
}
async function streamTerminalSetAutomaticCommands(enabled){
  if(!STREAM_CONTROL_ALLOWED)throw new Error('Dashboard is read-only.');
  const result=await streamTerminalRequest('/set_advanced',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({SEND_AUTOMATIC_ARDUINO_COMMANDS:!!enabled})});
  streamTerminalConfigCache=null;
  const saved=!!(result.advanced&&result.advanced.SEND_AUTOMATIC_ARDUINO_COMMANDS);
  const state=await streamTerminalRequest('/api/arduino-output');
  return (saved?'Automatic Python control/configuration commands are ENABLED.':'Automatic Python control/configuration commands are SUPPRESSED. Manual serial commands remain available when connected.')+
    (state.without_arduino?'\nPreference saved for the next hardware-enabled run; this run uses --without-arduino.':state.hardware_available?'\nPolicy applied to the live ArduinoConnection.':'\nPreference saved, but this mode has no active hardware Arduino connection.')+
    (!enabled?'\nNotice: Suppressing automatic sends does not stop the robot. Use robot.stop first when you need to stop motion.':'');
}
async function streamTerminalRobotStatus(){
  const data=await Promise.all([streamTerminalRequest('/api/mode'),streamTerminalRequest('/api/health'),
    streamTerminalRequest('/api/safety'),streamTerminalRequest('/api/arduino-output')]);
  const mode=data[0],health=data[1],safety=data[2],arduino=data[3],healthState=health.health||{},control=health.control||{};
  const faults=Object.keys(healthState.faults||{}).filter(function(key){return healthState.faults[key];});
  return ['Mode              : '+String(mode.mode||streamTerminalMode).toUpperCase(),
    'Run level         : '+String(safety.run_level||'UNKNOWN').toUpperCase(),
    'Health            : '+String(healthState.state||'UNKNOWN')+' · '+String(healthState.lifecycle||'UNKNOWN'),
    'Arduino link      : '+(arduino.without_arduino?'disabled by launch flag':String(arduino.state||'UNKNOWN')+' · '+(arduino.connected?'connected':'disconnected')),
    'Automatic commands: '+(arduino.automatic_commands_enabled?'ON':'OFF'),
    'Last speed        : '+(control.speed==null?'—':String(control.speed)),
    'Last steering     : '+(control.angle==null?'—':String(control.angle)),
    'Health faults     : '+(faults.length?faults.join(', '):'none reported'),
    'Safety disclaimer : RUN_LVL STOP is a software request, not a hardware emergency stop.'].join('\n');
}
async function streamTerminalExecuteConfigGet(key){
  if(!key)throw new Error('Usage: config.get <KEY>');
  const cache=await streamTerminalLoadConfig(true),wanted=String(key).toUpperCase();
  const group=Object.prototype.hasOwnProperty.call(cache.advanced,wanted)?'advanced':Object.prototype.hasOwnProperty.call(cache.values,wanted)?'values':null;
  if(!group)throw new Error('Unknown setting: '+wanted+'. Use config.list to see valid settings.');
  return wanted+' = '+streamTerminalJson(cache[group][wanted])+'  ['+group+']';
}
async function streamTerminalExecuteConfigSet(key,rawValue){
  if(!key||rawValue===undefined)throw new Error('Usage: config.set <KEY> <VALUE>');
  if(!STREAM_CONTROL_ALLOWED)throw new Error('Dashboard is read-only.');
  const wanted=String(key).toUpperCase();
  if(wanted==='RUN_LVL')throw new Error('Use robot.stop or robot.resume. RUN_LVL cannot be changed through config.set.');
  if(wanted==='SEND_AUTOMATIC_ARDUINO_COMMANDS')throw new Error('Use arduino.auto on/off so the terminal can apply the correct safety confirmation.');
  const cache=await streamTerminalLoadConfig(true);
  const advanced=Object.prototype.hasOwnProperty.call(cache.advanced,wanted),base=Object.prototype.hasOwnProperty.call(cache.values,wanted);
  if(!advanced&&!base)throw new Error('Unknown setting: '+wanted+'. Use config.list to see valid settings.');
  const value=streamTerminalParseValue(rawValue,advanced?cache.advanced[wanted]:cache.values[wanted]),payload={};
  payload[wanted]=value;
  const result=advanced
    ?await streamTerminalRequest('/set_advanced',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})
    :await streamTerminalRequest('/update_conf',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  streamTerminalConfigCache=null;
  return wanted+' updated: '+streamTerminalJson(advanced?(result.advanced||{})[wanted]:(result.values||{})[wanted]);
}
async function streamTerminalExecute(line){
  const tokens=streamTerminalParse(line);if(!tokens.length)return;
  streamTerminalPrompt(line);streamTerminalHistory.push(String(line));
  if(streamTerminalHistory.length>100)streamTerminalHistory.shift();
  streamTerminalHistoryIndex=streamTerminalHistory.length;streamTerminalDraft='';
  const name=tokens.shift().toLowerCase();
  try{
    let output='';
    if(name==='help'){
      const query=String(tokens[0]||'').toLowerCase();
      const entries=STREAM_TERMINAL_COMMANDS.filter(function(item){return !query||item.name.indexOf(query)>=0;});
      output=entries.length?entries.map(function(item){return item.usage+'\n  '+item.description;}).join('\n\n'):'No commands match "'+query+'".';
    }else if(name==='clear'){
      streamTerminalClearOutput();return;
    }else if(name==='history'){
      output=streamTerminalHistory.slice(-30).map(function(item,index){return String(Math.max(1,streamTerminalHistory.length-30+index)).padStart(3,' ')+'  '+item;}).join('\n')||'No commands in this session.';
    }else if(name==='mode.status'){
      const result=await streamTerminalRequest('/api/mode');
      output='Mode: '+String(result.mode||'unknown').toUpperCase()+'\nFeatures:\n'+streamTerminalJson(result.features||{});
    }else if(name==='robot.status'){
      output=await streamTerminalRobotStatus();
    }else if(name==='robot.stop'||name==='robot.resume'){
      const arduinoState=await streamTerminalRequest('/api/arduino-output');
      if(!arduinoState.automatic_commands_enabled)throw new Error('Automatic Python-to-Arduino commands are suppressed. This dashboard safety action cannot be relied on to transmit the normal controller stop/resume command. Use the physical emergency stop for an immediate hazard, or run arduino.auto on before using robot.stop/robot.resume.');
      if(typeof safetyAction!=='function')throw new Error('The dashboard safety action is unavailable.');
      await safetyAction(name==='robot.stop'?'stop':'resume',{skipConfirm:name==='robot.stop',source:'command-terminal'});
      output='Safety action flow completed or was cancelled. Run robot.status to verify the current state.';
    }else if(name==='arduino.status'){
      output=streamTerminalFormatArduino(await streamTerminalRequest('/api/arduino-output'));
    }else if(name==='arduino.auto'){
      const action=String(tokens[0]||'status').toLowerCase();
      if(action==='status')output=streamTerminalFormatArduino(await streamTerminalRequest('/api/arduino-output'));
      else if(action==='on'||action==='enable')output=await streamTerminalSetAutomaticCommands(true);
      else if(action==='off'||action==='disable'){
        output=await streamTerminalSetAutomaticCommands(false);
      }
      else throw new Error('Usage: arduino.auto <on|off|status>');
    }else if(name==='arduino.enable'){
      output=await streamTerminalSetAutomaticCommands(true);
    }else if(name==='arduino.disable'){
      output=await streamTerminalSetAutomaticCommands(false);
    }else if(name==='arduino.send'){
      const command=tokens.join(' ').trim();if(!command)throw new Error('Usage: arduino.send <serial command>');
      if(!STREAM_CONTROL_ALLOWED)throw new Error('Dashboard is read-only.');
      const result=await streamTerminalRequest('/api/arduino-command',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({command:command})});
      output='Transmitted: '+result.command+'\nDelivery: '+String(result.delivery_status||'unknown')+'\n'+String(result.message||'');
      if(result.execution_confirmed===false)output+='\nNote: firmware receipt and physical execution are not confirmed.';
    }else if(name==='config.list'){
      const cache=await streamTerminalLoadConfig(true),filter=String(tokens.join(' ')||'').toLowerCase();
      const keys=streamTerminalAllConfigKeys(cache).filter(function(key){return !filter||key.toLowerCase().indexOf(filter)>=0;});
      output=keys.length?keys.map(function(key){const group=Object.prototype.hasOwnProperty.call(cache.advanced,key)?cache.advanced:cache.values;return key+' = '+String(group[key]);}).join('\n'):'No settings match the filter.';
    }else if(name==='config.get'){
      output=await streamTerminalExecuteConfigGet(tokens[0]);
    }else if(name==='config.set'){
      output=await streamTerminalExecuteConfigSet(tokens[0],tokens.slice(1).join(' '));
    }else if(name==='panel'){
      const query=tokens.join(' ').trim().toLowerCase();if(!query)throw new Error('Usage: panel <name>');
      const panels=Array.from(document.querySelectorAll('.right-panel details.dock-panel'));
      const match=panels.find(function(panel){const summary=panel.querySelector(':scope > summary');return summary&&summary.textContent.toLowerCase().indexOf(query)>=0;});
      if(!match)throw new Error('No settings panel matches "'+query+'".');
      let current=match;while(current&&current.matches&&current.matches('details.dock-panel')){current.open=true;current=current.parentElement?current.parentElement.closest('details.dock-panel'):null;}
      match.scrollIntoView({behavior:'smooth',block:'center'});
      output='Opened settings panel: '+match.querySelector(':scope > summary').textContent.trim();
    }else if(name==='camera.freeze'||name==='camera.live'){
      const button=streamTerminalElement(name==='camera.freeze'?'freeze_btn':'unfreeze_btn');
      if(!button)throw new Error('Camera display control is unavailable.');
      button.click();output=name==='camera.freeze'?'Camera display frozen.':'Live camera display restored.';
    }else{
      const names=STREAM_TERMINAL_COMMANDS.map(function(item){return item.name;});
      const near=names.filter(function(item){return item.indexOf(name)>=0||name.indexOf(item)>=0;}).slice(0,4);
      throw new Error('Unknown command: '+name+'. Try help or Ctrl+Space.'+(near.length?'\nDid you mean: '+near.join(', ')+'?':''));
    }
    if(output)streamTerminalPrint(output,'success');
  }catch(error){streamTerminalPrint('[error] '+(error&&error.message?error.message:String(error)),'error');}
  streamTerminalSyncInput();
}
function streamTerminalCompletionValues(raw,allowRemote){
  const source=String(raw||''),trimmed=source.trimStart(),hasTrailingSpace=/\s$/.test(source),tokens=streamTerminalParse(source);
  if(!trimmed||tokens.length===0||(tokens.length===1&&!hasTrailingSpace)){
    const prefix=trimmed.toLowerCase();
    return STREAM_TERMINAL_COMMANDS.map(function(item){return item.name;})
      .filter(function(name){return name.toLowerCase().indexOf(prefix)===0;})
      .map(function(name){return {value:name,description:STREAM_TERMINAL_COMMANDS.find(function(item){return item.name===name;}).description};});
  }
  const command=tokens[0].toLowerCase(),partial=hasTrailingSpace?'':String(tokens[tokens.length-1]||'');
  const base=hasTrailingSpace?source:source.slice(0,source.lastIndexOf(partial));
  let options=[];
  if(command==='arduino.auto')options=['on','off','status'];
  else if(command==='config.get'||command==='config.set'||command==='config.list'){
    if(command==='config.list'&&tokens.length>1)return [];
    const makeMatches=function(cache){
      const prefix=partial.toUpperCase();
      return streamTerminalAllConfigKeys(cache).filter(function(key){return key.indexOf(prefix)===0;}).slice(0,40)
        .map(function(key){return {value:base+key,description:'Configuration key'};});
    };
    if(streamTerminalConfigCache)return makeMatches(streamTerminalConfigCache);
    if(!allowRemote)return [];
    return streamTerminalLoadConfig(false).then(makeMatches);
  }else if(command==='panel'){
    options=Array.from(document.querySelectorAll('.right-panel details.dock-panel > summary')).map(function(node){return node.textContent.trim();});
  }else if(command==='camera')options=['freeze','live'];
  else if(command==='arduino.send')options=['status','stop','heartbeat','motor 0','lane manual','lane stop','set left','set right','save','encoder telemetry on','encoder telemetry off','clear leds','all leds on'];
  const prefix=partial.toLowerCase();
  return options.filter(function(value){return !prefix||value.toLowerCase().indexOf(prefix)===0;})
    .map(function(value){return {value:base+value,description:'Suggested argument'};});
}
function streamTerminalCommonPrefix(values){
  if(!values.length)return '';
  let prefix=values[0];
  for(let i=1;i<values.length;i++){
    let j=0;while(j<prefix.length&&j<values[i].length&&prefix[j].toLowerCase()===values[i][j].toLowerCase())j++;
    prefix=prefix.slice(0,j);
  }
  return prefix;
}
function streamTerminalSyncInput(){
  const input=streamTerminalElement('ext_terminal_input'),typed=streamTerminalElement('ext_terminal_ghost_typed');
  const suffix=streamTerminalElement('ext_terminal_ghost_suffix');if(!input||!typed||!suffix)return;
  const query=input.value,ghost=streamTerminalElement('ext_terminal_ghost');
  typed.replaceChildren();streamTerminalAppendHighlightedCommand(typed,query);
  if(ghost){ghost.hidden=!query;ghost.style.transform='translateX(-'+(input.scrollLeft||0)+'px)';}
  if(!query){suffix.textContent='';return;}
  const update=function(values){
    if(input.value!==query)return;
    const matching=values.filter(function(item){return item.value.toLowerCase().indexOf(query.toLowerCase())===0;});
    let completion=matching.length===1?matching[0].value:streamTerminalCommonPrefix(matching.map(function(item){return item.value;}));
    if(completion.length<=query.length)completion='';
    suffix.textContent=completion?completion.slice(query.length):'';
  };
  const maybe=streamTerminalCompletionValues(query,false);
  if(maybe&&typeof maybe.then==='function')maybe.then(update);else update(maybe);
}
function streamTerminalPositionSuggestions(){
  const input=streamTerminalElement('ext_terminal_input');
  const host=streamTerminalElement('ext_terminal_suggestions');
  const output=streamTerminalElement('ext_terminal_output');
  if(!input||!host||!output||host.hidden)return;
  const outputRect=output.getBoundingClientRect(),inputRect=input.getBoundingClientRect();
  if(!outputRect.width||!outputRect.height||!inputRect.width)return;

  const caretIndex=typeof input.selectionStart==='number'?input.selectionStart:input.value.length;
  const prefix=input.value.slice(0,caretIndex);
  let textWidth=prefix.length*7.2;
  try{
    if(!streamTerminalMeasureContext){
      const canvas=document.createElement('canvas');
      streamTerminalMeasureContext=canvas.getContext('2d');
    }
    if(streamTerminalMeasureContext){
      const inputStyle=window.getComputedStyle(input);
      streamTerminalMeasureContext.font=inputStyle.font||'12px monospace';
      textWidth=streamTerminalMeasureContext.measureText(prefix).width;
      const letterSpacing=parseFloat(inputStyle.letterSpacing);
      if(Number.isFinite(letterSpacing))textWidth+=letterSpacing*prefix.length;
    }
  }catch(_){}
  const panelWidth=Math.max(120,Math.min(520,output.clientWidth-24));
  host.style.width=panelWidth+'px';
  host.style.maxHeight=Math.max(100,Math.min(280,Math.round(output.clientHeight*.42)))+'px';

  const scrollLeft=output.scrollLeft||0,scrollTop=output.scrollTop||0;
  const caretX=inputRect.left-outputRect.left+scrollLeft-output.clientLeft+
    Math.max(0,Math.min(inputRect.width,textWidth-(input.scrollLeft||0)));
  const caretTop=inputRect.top-outputRect.top+scrollTop-output.clientTop;
  const caretBottom=caretTop+inputRect.height;
  const visibleLeft=scrollLeft+8,visibleRight=scrollLeft+output.clientWidth-8;
  const visibleTop=scrollTop+8,visibleBottom=scrollTop+output.clientHeight-8;
  const measuredHeight=host.getBoundingClientRect().height;
  let left=caretX;
  if(left+panelWidth>visibleRight)left=caretX-panelWidth;
  left=Math.max(visibleLeft,Math.min(left,visibleRight-panelWidth));
  let top=caretTop-measuredHeight-8;
  if(top<visibleTop)top=caretBottom+8;
  if(top+measuredHeight>visibleBottom)top=Math.max(visibleTop,visibleBottom-measuredHeight);
  host.style.left=left+'px';
  host.style.right='auto';
  host.style.top=top+'px';
  host.style.bottom='auto';
  host.dataset.anchor='caret';
}
function streamTerminalRenderSuggestionMessage(host,message,state){
  host.replaceChildren();
  const row=document.createElement('div');row.className='terminal-suggestion-empty'+(state?' is-'+state:'');
  row.textContent=message;host.appendChild(row);host.dataset.state=state||'empty';host.hidden=false;
  streamTerminalPositionSuggestions();
}
function streamTerminalRenderSuggestionValues(host,input,query,token,values){
  if(token!==streamTerminalSuggestionRenderToken||input.value!==query||!streamTerminalSuggestionsOpen)return;
  host.replaceChildren();host.dataset.state='ready';
  if(!Array.isArray(values)||!values.length){
    streamTerminalRenderSuggestionMessage(host,query.trim()?'No matches for this input. Press Esc to close.':'No suggestions available. Type a command or use help.','empty');
    return;
  }
  streamTerminalSuggestionIndex=0;
  values.slice(0,12).forEach(function(item,index){
    const button=document.createElement('button');button.type='button';
    button.className='terminal-suggestion'+(index===0?' is-selected':'');
    button.setAttribute('role','option');button.setAttribute('aria-selected',String(index===0));
    const value=document.createElement('code');value.textContent=item.value;
    const description=document.createElement('span');description.textContent=item.description||'';
    button.append(value,description);
    button.addEventListener('click',function(){
      streamTerminalResetCompletionCycle();input.value=item.value;streamTerminalHideSuggestions();
      streamTerminalSyncInput();input.focus({preventScroll:true});
      input.setSelectionRange(input.value.length,input.value.length);
    });
    host.appendChild(button);
  });
  host.hidden=false;
  streamTerminalPositionSuggestions();
}
function streamTerminalRenderSuggestions(){
  const input=streamTerminalElement('ext_terminal_input'),host=streamTerminalElement('ext_terminal_suggestions');
  if(!input||!host)return;
  const query=input.value,token=++streamTerminalSuggestionRenderToken;
  streamTerminalRenderSuggestionMessage(host,'Loading suggestions…','loading');
  let values;
  try{values=streamTerminalCompletionValues(query,true);}
  catch(error){
    streamTerminalRenderSuggestionMessage(host,'Could not load suggestions: '+(error&&error.message?error.message:String(error)),'error');
    return;
  }
  if(values&&typeof values.then==='function'){
    let settled=false;
    const timeout=window.setTimeout(function(){
      if(settled||token!==streamTerminalSuggestionRenderToken)return;
      settled=true;
      streamTerminalRenderSuggestionMessage(host,'Suggestions are taking too long. Check the Stream connection and press Ctrl+Space to retry.','error');
    },2000);
    values.then(function(result){
      if(settled)return;settled=true;window.clearTimeout(timeout);
      streamTerminalRenderSuggestionValues(host,input,query,token,result);
    }).catch(function(error){
      if(settled)return;settled=true;window.clearTimeout(timeout);
      if(token!==streamTerminalSuggestionRenderToken||!streamTerminalSuggestionsOpen)return;
      streamTerminalRenderSuggestionMessage(host,'Could not load suggestions: '+(error&&error.message?error.message:'request failed')+'. Press Ctrl+Space to retry.','error');
    });
    return;
  }
  streamTerminalRenderSuggestionValues(host,input,query,token,values);
}
function streamTerminalHideSuggestions(){
  streamTerminalSuggestionRenderToken++;
  const host=streamTerminalElement('ext_terminal_suggestions');
  if(host){host.hidden=true;host.replaceChildren();delete host.dataset.state;}
  streamTerminalSuggestionsOpen=false;streamTerminalSuggestionIndex=0;
}
function streamTerminalResetCompletionCycle(){streamTerminalCompletionCycle=null;}
function streamTerminalChooseSuggestion(){
  const host=streamTerminalElement('ext_terminal_suggestions'),item=host&&host.querySelectorAll('.terminal-suggestion')[streamTerminalSuggestionIndex];
  const input=streamTerminalElement('ext_terminal_input');if(!item||!input)return false;
  const value=item.querySelector('code');if(!value)return false;
  streamTerminalResetCompletionCycle();input.value=value.textContent;
  streamTerminalHideSuggestions();streamTerminalSyncInput();input.focus({preventScroll:true});
  input.setSelectionRange(input.value.length,input.value.length);return true;
}
function streamTerminalApplyCompletion(input,source,candidates,reverse,cycle){
  if(!candidates.length)return false;
  if(!cycle||cycle.applied!==source){
    cycle={source:source,candidates:candidates,index:reverse?candidates.length-1:0,applied:source};
  }else{
    cycle.index=(cycle.index+(reverse?-1:1)+cycle.candidates.length)%cycle.candidates.length;
  }
  cycle.applied=cycle.candidates[cycle.index];
  streamTerminalCompletionCycle=cycle;
  input.value=cycle.applied;
  streamTerminalHideSuggestions();
  streamTerminalSyncInput();
  input.focus({preventScroll:true});
  input.setSelectionRange(input.value.length,input.value.length);
  return true;
}
function streamTerminalCycleCompletion(reverse){
  const input=streamTerminalElement('ext_terminal_input');if(!input)return false;
  if(input.selectionStart!==input.value.length||input.selectionEnd!==input.value.length)return false;
  const source=input.value,cycle=streamTerminalCompletionCycle;
  if(cycle&&cycle.applied===source){
    return streamTerminalApplyCompletion(input,source,cycle.candidates,reverse,cycle);
  }
  const values=streamTerminalCompletionValues(source,true);
  if(values&&typeof values.then==='function'){
    return values.then(function(items){
      if(input.value!==source)return false;
      return streamTerminalApplyCompletion(input,source,items.map(function(item){return item.value;}),reverse,null);
    });
  }
  return streamTerminalApplyCompletion(input,source,values.map(function(item){return item.value;}),reverse,null);
}

function openCommandTerminal(){
  const modal=streamTerminalElement('ext_command_terminal'),input=streamTerminalElement('ext_terminal_input');if(!modal||!input)return;
  if(typeof closeCommandPalette==='function')closeCommandPalette();
  streamTerminalOpener=document.activeElement;modal.hidden=false;modal.classList.add('is-open');modal.setAttribute('aria-hidden','false');
  if(!streamTerminalHasWelcomed){streamTerminalPrint('Stream Command Terminal · '+streamTerminalMode.toUpperCase()+'\nType help to list commands. Press Ctrl+Space for contextual suggestions.','muted');streamTerminalHasWelcomed=true;}
  input.value='';streamTerminalHideSuggestions();streamTerminalSyncInput();window.requestAnimationFrame(function(){input.focus();});
  streamTerminalRequest('/api/mode').then(function(result){streamTerminalSetMode(result.mode);}).catch(function(){});
}
function closeCommandTerminal(){
  const modal=streamTerminalElement('ext_command_terminal');if(!modal)return;
  modal.classList.remove('is-open');modal.setAttribute('aria-hidden','true');modal.hidden=true;streamTerminalHideSuggestions();
  if(streamTerminalOpener&&typeof streamTerminalOpener.focus==='function'&&streamTerminalOpener.isConnected){
    try{streamTerminalOpener.focus({preventScroll:true});}catch(_){streamTerminalOpener.focus();}
  }
}
function toggleCommandTerminal(){if(streamTerminalIsOpen())closeCommandTerminal();else openCommandTerminal();}
function installCommandTerminal(){
  const modal=streamTerminalElement('ext_command_terminal'),close=streamTerminalElement('ext_terminal_close');
  const form=streamTerminalElement('ext_terminal_form'),input=streamTerminalElement('ext_terminal_input');if(!modal||!close||!form||!input)return;
  const card=modal.querySelector('.command-terminal-card');
  if(card)card.addEventListener('click',function(event){
    const target=event.target;
    if(target&&target.closest&&target.closest('button,input,textarea,select,a,[contenteditable="true"]'))return;
    input.focus({preventScroll:true});
    input.setSelectionRange(input.value.length,input.value.length);
    if(streamTerminalSuggestionsOpen)streamTerminalPositionSuggestions();
  });
  input.addEventListener('click',function(){if(streamTerminalSuggestionsOpen)streamTerminalPositionSuggestions();});
  input.addEventListener('select',function(){if(streamTerminalSuggestionsOpen)streamTerminalPositionSuggestions();});
  input.addEventListener('keyup',function(event){
    if(streamTerminalSuggestionsOpen&&['ArrowLeft','ArrowRight','Home','End'].indexOf(event.key)!==-1)streamTerminalPositionSuggestions();
  });
  window.addEventListener('resize',function(){if(streamTerminalSuggestionsOpen)streamTerminalPositionSuggestions();});
  close.addEventListener('click',closeCommandTerminal);
  modal.addEventListener('click',function(event){if(event.target===modal)closeCommandTerminal();});
  form.addEventListener('submit',function(event){
    event.preventDefault();
    const line=input.value.trim();
    streamTerminalHideSuggestions();
    if(!line){
      streamTerminalPrompt('');
      streamTerminalResetCompletionCycle();
      input.value='';streamTerminalSyncInput();input.focus({preventScroll:true});
      input.setSelectionRange(0,0);
      return;
    }
    input.value='';streamTerminalSyncInput();
    streamTerminalResetCompletionCycle();
    streamTerminalExecute(line);
    input.focus({preventScroll:true});
  });
  input.addEventListener('input',function(){
    streamTerminalResetCompletionCycle();streamTerminalHideSuggestions();
    streamTerminalHistoryIndex=streamTerminalHistory.length;streamTerminalDraft=input.value;streamTerminalSyncInput();
  });
  input.addEventListener('scroll',function(){streamTerminalSyncInput();});
  input.addEventListener('keydown',function(event){
    if(event.ctrlKey&&event.code==='KeyC'){
      event.preventDefault();streamTerminalInterruptInput();return;
    }
    if((event.ctrlKey||event.metaKey)&&(event.code==='Space'||event.key===' ')){
      event.preventDefault();streamTerminalSuggestionsOpen=true;
      input.focus({preventScroll:true});streamTerminalRenderSuggestions();return;
    }
    if(event.key==='Tab'){
      event.preventDefault();
      if(streamTerminalSuggestionsOpen&&streamTerminalChooseSuggestion())return;
      const cycleResult=streamTerminalCycleCompletion(event.shiftKey);if(cycleResult&&typeof cycleResult.catch==='function')cycleResult.catch(function(){});
      return;
    }
    if(event.key==='ArrowRight'&&input.selectionStart===input.value.length&&input.selectionEnd===input.value.length){
      event.preventDefault();
      if(streamTerminalSuggestionsOpen&&streamTerminalChooseSuggestion())return;
      const cycleResult=streamTerminalCycleCompletion(false);if(cycleResult&&typeof cycleResult.catch==='function')cycleResult.catch(function(){});
      return;
    }
    if(event.key==='Escape'){
      event.preventDefault();
      if(streamTerminalSuggestionsOpen)streamTerminalHideSuggestions();
      input.focus({preventScroll:true});
      return;
    }
    if(streamTerminalSuggestionsOpen&&(event.key==='ArrowDown'||event.key==='ArrowUp')){
      const options=streamTerminalElement('ext_terminal_suggestions').querySelectorAll('.terminal-suggestion');
      if(options.length){
        event.preventDefault();streamTerminalSuggestionIndex=(streamTerminalSuggestionIndex+(event.key==='ArrowDown'?1:-1)+options.length)%options.length;
        options.forEach(function(option,index){option.classList.toggle('is-selected',index===streamTerminalSuggestionIndex);option.setAttribute('aria-selected',String(index===streamTerminalSuggestionIndex));});
        options[streamTerminalSuggestionIndex].scrollIntoView({block:'nearest'});
      }return;
    }
    if(event.key==='Enter'&&streamTerminalSuggestionsOpen){if(streamTerminalChooseSuggestion()){event.preventDefault();return;}}
    if(event.key==='ArrowUp'||event.key==='ArrowDown'){
      if(streamTerminalSuggestionsOpen)return;event.preventDefault();streamTerminalResetCompletionCycle();
      if(event.key==='ArrowUp'){
        if(streamTerminalHistoryIndex===streamTerminalHistory.length)streamTerminalDraft=input.value;
        streamTerminalHistoryIndex=Math.max(0,streamTerminalHistoryIndex-1);input.value=streamTerminalHistory[streamTerminalHistoryIndex]||'';
      }else{
        streamTerminalHistoryIndex=Math.min(streamTerminalHistory.length,streamTerminalHistoryIndex+1);
        input.value=streamTerminalHistoryIndex===streamTerminalHistory.length?streamTerminalDraft:(streamTerminalHistory[streamTerminalHistoryIndex]||'');
      }
      streamTerminalSyncInput();return;
    }
    if(event.ctrlKey&&event.code==='KeyL'){event.preventDefault();streamTerminalClearOutput();}
  });
  window.openStreamCommandTerminal=openCommandTerminal;window.closeStreamCommandTerminal=closeCommandTerminal;window.isStreamCommandTerminalOpen=streamTerminalIsOpen;
}
